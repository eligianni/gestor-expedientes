"""NOTIFICACION OC por Gmail (IMAP simulado) y área a cargo de la OC según el contacto de entrega."""
import email
import email.policy
import uuid
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from gestor import correo, db, negocio, oc_pdf, util
from tests import ayudas, datos_prueba, pdf_prueba

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "expedientes"
MACATEX = "EX-2026-99349179_MACATEX"
EFIA = "EX-2026-89654857_EFIA"


def texto_oc(carpeta):
    return next((FIXTURES / carpeta).glob("0005_*.txt")).read_text(encoding="utf-8")


def pdf_oc(carpeta):
    return pdf_prueba.pdf_desde_texto(texto_oc(carpeta), fuente="cid", envolver=True)


def mail(uid, asunto, adjuntos=(), message_id=None):
    m = EmailMessage()
    m["Subject"] = asunto
    m["From"] = "Compras <compras@pami.org.ar>"
    m["Date"] = "Tue, 01 Dec 2026 10:00:00 -0300"
    m["Message-ID"] = message_id or "<mail-%s@pami.org.ar>" % uid
    m.set_content("Se adjunta la orden de compra.")
    for nombre, contenido in adjuntos:
        m.add_attachment(contenido, maintype="application", subtype="pdf", filename=nombre)
    return m.as_bytes()


class ImapFalso:
    """Lo mínimo de imaplib.IMAP4_SSL; registra si alguien intenta escribir en el buzón."""

    def __init__(self, mensajes, clave="abcdabcdabcdabcd"):
        self.mensajes = mensajes  # {uid: bytes}
        self.clave = clave
        self.comandos = []
        self.solo_lectura = None

    def login(self, usuario, clave):
        if clave != self.clave:
            import imaplib
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"ok"]

    def select(self, carpeta, readonly=False):
        self.solo_lectura = readonly
        return "OK", [str(len(self.mensajes)).encode()]

    def uid(self, comando, *args):
        self.comandos.append((comando,) + args)
        if comando == "SEARCH":
            if "SUBJECT" not in args:
                return "OK", [" ".join(self.mensajes).encode()]
            # Como Gmail: busca en el asunto sin distinguir mayúsculas ni tildes.
            buscado = util.normalizar_texto(args[-1].strip('"'))
            uids = [u for u, b in self.mensajes.items()
                    if buscado in util.normalizar_texto(email.message_from_bytes(b, policy=email.policy.default)["Subject"])]
            return "OK", [" ".join(uids).encode()]
        if comando == "FETCH":
            assert "PEEK" in args[1], "solo se lee con BODY.PEEK (no marca como leído)"
            datos = []
            for u in args[0].split(","):
                datos.append((("%s (UID %s BODY[] {%d}" % (u, u, len(self.mensajes[u]))).encode(), self.mensajes[u]))
                datos.append(b")")
            return "OK", datos
        raise AssertionError("comando inesperado: %s" % comando)

    def logout(self):
        return "BYE", [b""]


def multipart(campos):
    limite = "----gestor" + uuid.uuid4().hex
    partes = [("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (limite, k, v)).encode("utf-8")
              for k, v in campos.items()]
    partes.append(("--%s--\r\n" % limite).encode("utf-8"))
    return b"".join(partes), {"Content-Type": "multipart/form-data; boundary=%s" % limite}


class PruebaContactosEntrega(ayudas.CasoConEntorno):

    def test_contactos_de_las_oc_reales(self):
        self.assertEqual(oc_pdf.leer_oc(texto_oc(EFIA))["contactos_entrega"], [
            {"nombre": "NATALIA FERNÁNDEZ", "correo": "nafernandez@proyectos.pami.org.ar"},
            {"nombre": "LUCAS PEREZ", "correo": "luoperez@proyectos.pami.org.ar"}])
        # El correo del párrafo («con la Sra. … correo electrónico: …») no duplica el contacto rotulado.
        self.assertEqual(oc_pdf.contactos_entrega(texto_oc("EX-2026-94963848_BIOFAB")),
                         [{"nombre": "María Cecilia Burtin", "correo": "mburtin@proyectos.pami.org.ar"}])

    def test_area_por_correo_y_por_nombre(self):
        parametros = {"areas_responsables": negocio.AREAS_RESPONSABLES}
        self.assertEqual(negocio.area_de_contactos(parametros, [{"nombre": "", "correo": "JOLARA@proyectos.pami.org.ar"}]),
                         "Mantenimiento")
        self.assertEqual(negocio.area_de_contactos(parametros, [{"nombre": "FEDERICO MANZAN", "correo": "otro@x.com"}]),
                         "Mantenimiento")
        self.assertEqual(negocio.area_de_contactos(parametros, [{"nombre": "Nicolás García López", "correo": ""}]),
                         "Mantenimiento")
        self.assertEqual(negocio.area_de_contactos(parametros, [{"nombre": "Jorge Favio Martinez",
                                                                  "correo": "jfmartinez@proyectos.pami.org.ar"}]), "")
        # Solo el apellido no alcanza.
        self.assertEqual(negocio.area_de_contactos(parametros, [{"nombre": "Pablo García", "correo": ""}]), "")


class PruebaAreaDeLaOc(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)

    def _subir_pdf(self, ruta, carpeta):
        archivo = Path(self.entorno.dir) / ("%s.pdf" % carpeta)
        archivo.write_bytes(pdf_oc(carpeta))
        resp = self.servidor.subir(ruta, archivo)
        self.assertEqual(resp.estado, 200, resp.texto())
        return resp.json()["datos"]

    def test_aplicar_el_pdf_asigna_el_area_y_se_puede_cambiar_a_mano(self):
        datos_prueba.cargar_efia(self.con)
        numero = "4500555861"
        self.assertEqual(negocio.ficha_oc(self.con, numero)["area"]["area"], "")
        comparacion = self._subir_pdf("/api/oc/%s/pdf" % numero, EFIA)
        resp = self.servidor.post("/api/oc/%s/pdf/aplicar" % numero, {
            "version": comparacion["oc"]["version"], "archivo": "oc.pdf", "leido": comparacion["leido"], "oc": {},
            "renglones": []})
        self.assertEqual(resp.estado, 200, resp.texto())
        ficha = resp.json()["datos"]
        self.assertEqual(ficha["area"]["area"], "Mantenimiento")
        self.assertEqual(ficha["areas_disponibles"], ["Mantenimiento"])
        self.assertEqual(len(ficha["area"]["contactos"]), 2)

        lista = self.servidor.get("/api/oc?area=Mantenimiento").json()["datos"]
        self.assertEqual([o["numero"] for o in lista], [numero])
        self.assertNotIn(numero, [o["numero"] for o in self.servidor.get("/api/oc?area=Sin%20%C3%A1rea").json()["datos"]])

        resp = self.servidor.put("/api/oc/%s/area" % numero, {"version": ficha["area"]["version"], "area": "Sin área"})
        self.assertEqual(resp.estado, 200, resp.texto())
        ficha = resp.json()["datos"]
        self.assertEqual((ficha["area"]["area"], ficha["area"]["automatica"]), ("", "Mantenimiento"))
        self.assertEqual(self.servidor.put("/api/oc/%s/area" % numero, {"version": ficha["area"]["version"],
                                                                         "area": "Compras"}).estado, 400)
        # Volver a la automática.
        resp = self.servidor.put("/api/oc/%s/area" % numero, {"version": ficha["area"]["version"], "area": ""})
        self.assertEqual(resp.json()["datos"]["area"]["area"], "Mantenimiento")

    def test_los_responsables_se_editan_en_parametros(self):
        datos_prueba.cargar_efia(self.con)
        with db.transaccion(self.con):
            negocio._guardar_contactos_oc(self.con, "4500555861", [{"nombre": "Lucas Perez", "correo": "luoperez@x.org"}])
        self.assertEqual(negocio.area_de_oc(self.con, "4500555861")["area"], "")
        version = db.versiones_parametros(self.con)["areas_responsables"]
        nuevos = dict(negocio.AREAS_RESPONSABLES, Farmacia=[{"nombre": "Lucas Pérez", "correo": ""}])
        with db.transaccion(self.con):
            db.guardar_parametro(self.con, "areas_responsables", nuevos, version)
        self.assertEqual(negocio.area_de_oc(self.con, "4500555861")["area"], "Farmacia")


class PruebaCorreoOc(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.cfg = dict(self.servidor.httpd.cfg, correo={"usuario": "contable@gmail.com",
                                                          "clave_aplicacion": "abcd abcd abcd abcd"})
        self.imap = ImapFalso({
            "7": mail(7, "NOTIFICACION OC 4500594643", [("OC 4500594643.pdf", pdf_oc(MACATEX))]),
            "8": mail(8, "Notificación OC sin adjunto"),
            "9": mail(9, "Re: otra cosa"),
            "10": mail(10, "NOTIFICACION OC (reenvío)", [("copia.pdf", pdf_oc(MACATEX))]),
        })

    def _revisar(self, imap=None):
        return correo.revisar(self.cfg, lambda: db.conectar(self.entorno.ruta_base), hoy=date(2026, 12, 3),
                              fabrica=lambda servidor: imap or self.imap)

    def test_baja_los_pdf_una_sola_vez_y_sin_tocar_el_buzon(self):
        resultado = self._revisar()
        self.assertEqual(resultado["nuevos"], 1)
        self.assertTrue(self.imap.solo_lectura)
        busqueda = [c for c in self.imap.comandos if c[0] == "SEARCH"][0]
        # Gmail no encuentra «NOTIFICACIÓN DE OC N°…» buscando «NOTIFICACION OC»: se piden los mails de los últimos días.
        self.assertEqual(busqueda[1:], (None, "SINCE", "03-Nov-2026"))

        bandeja = negocio.listar_correo_oc(self.con)
        # El mail sin PDF queda registrado (así no se vuelve a bajar); el reenvío del mismo PDF no se duplica.
        self.assertEqual(sorted((x["estado"], x["numero_oc"]) for x in bandeja), [("ILEGIBLE", ""), ("NUEVO", "4500594643")])
        nuevo = [x for x in bandeja if x["estado"] == "NUEVO"][0]
        self.assertFalse(nuevo["oc_existe"])
        self.assertTrue(correo.ruta_adjunto(self.cfg, nuevo).is_file())
        self.assertIn("OC recibida por mail", " ".join(a["mensaje"] for a in negocio.alertas(self.con)))

        # Segunda vuelta: no baja nada de nuevo.
        self.imap.comandos.clear()
        self.assertEqual(self._revisar()["nuevos"], 0)
        self.assertEqual([c for c in self.imap.comandos if c[0] == "FETCH" and "BODY.PEEK[]" in c[2]], [])

    def test_asuntos_reales_de_compras(self):
        coincide = correo._asunto_coincide
        for asunto in ("NOTIFICACIÓN DE OC N° 4500605585 – Adquisición de insumos para", "NOTIFICACION OC 4500594643",
                       "Notificacion de O.C. 4500605579", "RV: NOTIFICACIÓN DE OC N° 4500605585", "RE: FW: notificación oc"):
            self.assertTrue(coincide(asunto, "NOTIFICACION OC"), asunto)
        for asunto in ("CORRECCIÓN DE CARGA EN SII Y SOLICITUD DE REMITO - OC 4500605585", "Preparación del stock",
                       "RV: cliente 502586 - OC - PROPATO", "Re: otra cosa", "Notificación de pago OC 4500"):
            self.assertFalse(coincide(asunto, "NOTIFICACION OC"), asunto)

    def test_el_pdf_que_no_es_la_oc_queda_descartado(self):
        imap = ImapFalso({
            "20": mail(20, "NOTIFICACIÓN DE OC N° 4500594643 – Adquisición de telas",
                       [("DI-2026-115453.pdf", pdf_prueba.pdf_desde_texto("DISPOSICION DI-2026-115453 Apruébase", fuente="cid")),
                        ("OC - MACATEX.pdf", pdf_oc(MACATEX))]),
            "21": mail(21, "CORRECCIÓN DE CARGA EN SII - OC 4500594643", [("otro.pdf", pdf_oc(EFIA))]),
        })
        self.assertEqual(self._revisar(imap)["nuevos"], 1)
        bandeja = negocio.listar_correo_oc(self.con, "todos")
        self.assertEqual(sorted((x["archivo"], x["estado"]) for x in bandeja),
                         [("DI-2026-115453.pdf", "DESCARTADO"), ("OC - MACATEX.pdf", "NUEVO")])

    def test_clave_rechazada(self):
        with self.assertRaises(correo.ErrorCorreo) as error:
            self._revisar(ImapFalso({}, clave="otra"))
        self.assertIn("rechazó", str(error.exception))
        self.assertIn("rechazó", correo.ultimo_estado()["error"])

    def test_crear_la_oc_desde_el_mail_la_marca_procesada(self):
        self._revisar()
        adjunto = [x for x in negocio.listar_correo_oc(self.con) if x["estado"] == "NUEVO"][0]
        self.assertEqual(self.servidor.get("/api/correo/adjuntos/%d/pdf" % adjunto["id"]).cabeceras["Content-Type"],
                         "application/pdf")
        cuerpo, cabeceras = multipart({"correo_adjunto": adjunto["id"]})
        leida = self.servidor.pedir("POST", "/api/oc/pdf", cuerpo, cabeceras)
        self.assertEqual(leida.estado, 200, leida.texto())
        leido = leida.json()["datos"]["leido"]
        self.assertEqual(leida.json()["datos"]["archivo"], "OC 4500594643.pdf")
        renglones = [{"pos": r["pos"], "descripcion": r["descripcion"], "cantidad": r["cantidad"], "unidad": r["unidad"],
                      "precio_centavos": r["precio_centavos"]} for r in leido["renglones"]]
        oc = {"numero": leido["numero"], "efector": "HBI", "sap": leido["sap"], "razon_social": leido["razon_social"],
              "tipo": "BIEN", "objeto": leido["objeto"], "objeto_articulo": leido["objeto_articulo"], "renglones": renglones}
        creada = self.servidor.post("/api/oc/desde-pdf", {"oc": oc, "archivo": "OC 4500594643.pdf", "leido": leido,
                                                          "correo_adjunto": adjunto["id"]})
        self.assertEqual(creada.estado, 200, creada.texto())
        self.assertEqual(negocio.listar_correo_oc(self.con), [x for x in negocio.listar_correo_oc(self.con)
                                                              if x["estado"] == "ILEGIBLE"])
        procesado = negocio.leer_adjunto_correo(self.con, adjunto["id"])
        self.assertEqual(procesado["estado"], "PROCESADO")

    def test_descartar_y_configurar(self):
        self._revisar()
        adjunto = [x for x in negocio.listar_correo_oc(self.con) if x["estado"] == "NUEVO"][0]
        resp = self.servidor.post("/api/correo/adjuntos/%d/estado" % adjunto["id"],
                                  {"version": adjunto["version"], "estado": "DESCARTADO"})
        self.assertEqual(resp.json()["datos"]["estado"], "DESCARTADO")
        self.assertEqual(negocio.cantidad_correo_oc(self.con), 0)

        self.assertEqual(self.servidor.put("/api/correo/config", {"usuario": "contable@gmail.com",
                                                                   "clave_aplicacion": "corta"}).estado, 400)
        resp = self.servidor.put("/api/correo/config", {"usuario": "contable@gmail.com",
                                                        "clave_aplicacion": "abcd efgh ijkl mnop", "minutos": 10})
        self.assertEqual(resp.estado, 200, resp.texto())
        estado = resp.json()["datos"]
        self.assertTrue(estado["configurado"])
        self.assertNotIn("clave", " ".join(k for k in estado if k != "configurado"))
        self.assertNotIn("abcdefghijklmnop", resp.texto())
        # La clave vacía conserva la guardada.
        resp = self.servidor.put("/api/correo/config", {"usuario": "contable@gmail.com", "minutos": 20})
        self.assertTrue(resp.json()["datos"]["configurado"])
        self.assertEqual(self.servidor.get("/api/correo/estado").json()["datos"]["minutos"], 20)
        # La clave queda en correo.json (fuera de git), no en config.json.
        self.assertNotIn("abcdefghijklmnop", self.entorno.ruta_config.read_text(encoding="utf-8"))
        self.assertIn("abcdefghijklmnop", (self.entorno.dir / "correo.json").read_text(encoding="utf-8"))
