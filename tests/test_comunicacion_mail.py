"""Mails de Gmail vinculados a comunicaciones (IMAP simulado, solo lectura) y la marca «urgente»."""
import imaplib
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from gestor import correo, db, negocio
from tests import ayudas, datos_prueba

CUENTA = "contable@gmail.com"


def mail(asunto, de, para, cuerpo, message_id, fecha="Tue, 01 Dec 2026 10:00:00 -0300", adjunto=None):
    m = EmailMessage()
    m["Subject"] = asunto
    m["From"] = de
    m["To"] = para
    m["Date"] = fecha
    m["Message-ID"] = message_id
    m.set_content(cuerpo)
    if adjunto:
        m.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename=adjunto)
    return m.as_bytes()


class ImapGmailFalso:
    """Lo mínimo de imaplib.IMAP4_SSL para buscar con X-GM-RAW en «Todos»; falla si algo intenta escribir."""

    def __init__(self, mensajes):
        self.mensajes = mensajes  # {uid: bytes}
        self.comandos = []
        self.carpeta = None
        self.solo_lectura = None
        self.literal = None
        self.busquedas = []

    def login(self, usuario, clave):
        if clave != "abcdabcdabcdabcd":
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"ok"]

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\All) "/" "[Gmail]/Todos"',
                      b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Enviados"']

    def select(self, carpeta, readonly=False):
        self.carpeta, self.solo_lectura = carpeta, readonly
        return "OK", [str(len(self.mensajes)).encode()]

    def uid(self, comando, *args):
        self.comandos.append((comando,) + args)
        if comando == "SEARCH":
            assert args == ("CHARSET", "UTF-8", "X-GM-RAW"), args
            consulta = self.literal.decode("utf-8")
            self.literal = None
            self.busquedas.append(consulta)
            palabras = [p.split(":")[-1] for p in consulta.strip("{}").split()]
            uids = [u for u, b in self.mensajes.items()
                    if any(p.lower() in b.decode("utf-8", "replace").lower() for p in palabras)]
            return "OK", [" ".join(uids).encode()]
        if comando == "FETCH":
            assert "PEEK" in args[1], "solo se lee con BODY.PEEK (no marca como leído)"
            datos = []
            for u in args[0].split(","):
                if u not in self.mensajes:
                    continue
                contenido = self.mensajes[u]
                if "HEADER.FIELDS" in args[1]:
                    contenido = contenido.split(b"\n\n", 1)[0] + b"\n\n"
                datos.append((("%s (UID %s BODY[] {%d}" % (u, u, len(contenido))).encode(), contenido))
                datos.append(b")")
            return "OK", datos
        raise AssertionError("comando inesperado: %s" % comando)

    def logout(self):
        return "BYE", [b""]


class PruebaMailsEnComunicaciones(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)
        self.sap = self.exp["sap"]
        with db.transaccion(self.con):
            db.insertar(self.con, "contacto", {"sap": self.sap, "nombre": "Laura", "email": "laura@efia.com.ar"})
        self.servidor.httpd.cfg["correo"] = {"usuario": CUENTA, "clave_aplicacion": "abcd abcd abcd abcd"}
        self.imap = ImapGmailFalso({
            "41": mail("Consulta FC 759", "Laura <laura@efia.com.ar>", CUENTA,
                       "Hola, ¿cuándo se paga la FC 759?\n\nSaludos.\n\nEl lun, 30 nov escribió:\n> mail anterior",
                       "<a1@efia.com.ar>", adjunto="FC 759.pdf"),
            "42": mail("RE: Consulta FC 759", "Contable <%s>" % CUENTA, "laura@efia.com.ar",
                       "Sale en la entrega de esta semana.", "<b2@gmail.com>", fecha="Wed, 02 Dec 2026 09:00:00 -0300"),
            "43": mail("Otro tema", "otro@x.com", CUENTA, "Nada que ver.", "<c3@x.com>"),
        })
        parche = mock.patch.object(correo, "_fabrica_por_defecto", lambda servidor: self.imap)
        parche.start()
        self.addCleanup(parche.stop)

    def _ok(self, resp):
        self.assertEqual(resp.estado, 200, resp.texto())
        return resp.json()["datos"]

    def test_buscar_sugiere_los_mails_del_proveedor_y_no_toca_el_buzon(self):
        datos = self._ok(self.servidor.get("/api/correo/mails?sap=%s" % self.sap))
        self.assertEqual(datos["consulta"], "{from:laura@efia.com.ar to:laura@efia.com.ar}")
        # Los más nuevos primero, en «Todos» (enviados y recibidos), en solo lectura.
        self.assertEqual([m["uid"] for m in datos["mails"]], ["42", "41"])
        self.assertEqual((self.imap.carpeta, self.imap.solo_lectura), ('"[Gmail]/Todos"', True))
        self.assertTrue(datos["mails"][1]["enlace"].endswith("#search/rfc822msgid%3Aa1@efia.com.ar"))
        # Con texto propio (con tildes) busca eso.
        datos = self._ok(self.servidor.get("/api/correo/mails?texto=%s&sap=%s" % ("Otro%20tema%20%C3%A1", self.sap)))
        self.assertEqual(self.imap.busquedas[-1], "Otro tema á")
        self.assertEqual(self.servidor.get("/api/correo/mails?texto=").json()["datos"]["mails"], [])

    def test_crear_desde_un_mail_y_sumar_la_respuesta_al_hilo(self):
        vista = self._ok(self.servidor.get("/api/correo/mails/41?message_id=%3Ca1@efia.com.ar%3E"))
        self.assertEqual(vista["texto"], "Hola, ¿cuándo se paga la FC 759?\n\nSaludos.")  # sin lo citado
        self.assertEqual((vista["sentido"], vista["adjuntos"]), ("RECIBIDA", ["FC 759.pdf"]))

        com = self._ok(self.servidor.post("/api/comunicaciones", {
            "expediente_id": self.exp["id"], "fecha": "2026-12-01", "via": "Mail", "sentido": "RECIBIDA",
            "con_quien": "Laura", "asunto": "Consulta FC 759", "requiere_respuesta": True, "urgente": True,
            "mail": {"uid": "41", "message_id": "<a1@efia.com.ar>"}}))
        self.assertEqual((com["estado"], com["urgente"]), ("PENDIENTE", 1))
        # Vincular el mismo mail dos veces no se puede.
        resp = self.servidor.post("/api/comunicaciones/%d/mails" % com["id"], {
            "version": com["version"], "mail": {"uid": "41", "message_id": "<a1@efia.com.ar>"}})
        self.assertEqual(resp.estado, 422, resp.texto())
        # Un mail que cambió desde la búsqueda no se vincula.
        resp = self.servidor.post("/api/comunicaciones/%d/mails" % com["id"], {
            "version": com["version"], "mail": {"uid": "42", "message_id": "<otro@x>"}})
        self.assertEqual(resp.estado, 422, resp.texto())

        com = self._ok(self.servidor.post("/api/comunicaciones/%d/mails" % com["id"], {
            "version": com["version"], "mail": {"uid": "42", "message_id": "<b2@gmail.com>"}, "estado": "RESUELTA"}))
        self.assertEqual(com["estado"], "RESUELTA")
        lista = self._ok(self.servidor.get("/api/comunicaciones?expediente=%d" % self.exp["id"]))
        c = lista[0]
        self.assertEqual([m["message_id"] for m in c["mails"]], ["<a1@efia.com.ar>", "<b2@gmail.com>"])
        self.assertEqual(c["mails"][0]["adjuntos"], ["FC 759.pdf"])
        respuesta = c["actualizaciones"][0]
        self.assertEqual((respuesta["sentido"], respuesta["via"], respuesta["fecha"], respuesta["con_quien"]),
                         ("ENVIADA", "Mail", "2026-12-02", "laura@efia.com.ar"))
        self.assertEqual(respuesta["texto"], "Sale en la entrega de esta semana.")  # «RE:» del mismo asunto no se repite
        self.assertEqual(respuesta["mail"]["message_id"], "<b2@gmail.com>")

        # Anular la actualización saca también su mail; el de la creación se desvincula aparte.
        self._ok(self.servidor.post("/api/comunicaciones/actualizaciones/%d/anular" % respuesta["id"], {
            "version": respuesta["version"], "motivo": "No era de esta consulta"}))
        primero = self._ok(self.servidor.get("/api/comunicaciones?expediente=%d" % self.exp["id"]))[0]["mails"][0]
        self.assertEqual(len(self._ok(self.servidor.get("/api/comunicaciones?expediente=%d" % self.exp["id"]))[0]["mails"]), 1)
        self._ok(self.servidor.post("/api/comunicaciones/mails/%d/desvincular" % primero["id"], {"version": primero["version"]}))
        self.assertEqual(self._ok(self.servidor.get("/api/comunicaciones?expediente=%d" % self.exp["id"]))[0]["mails"], [])
        acciones = [f[0] for f in self.con.execute("SELECT accion FROM evento WHERE tabla = 'comunicacion_mail' ORDER BY id")]
        self.assertEqual(acciones, ["ALTA", "ALTA", "ANULACION", "ANULACION"])

    def test_sin_correo_configurado_avisa(self):
        self.servidor.httpd.cfg["correo"] = {}
        resp = self.servidor.get("/api/correo/mails?texto=hola")
        self.assertEqual(resp.estado, 422)
        self.assertIn("Configuración", resp.json()["error"]["mensaje"])

    def test_texto_de_un_mail_en_html(self):
        m = EmailMessage()
        m["Subject"] = "x"
        m.set_content("<p>Hola &amp; chau</p><div>Segunda</div><blockquote>-----Mensaje original-----</blockquote>",
                      subtype="html")
        self.assertEqual(correo.texto_del_mail(m), "Hola & chau\nSegunda")


class PruebaUrgente(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)

    def _nueva(self, asunto, **cambios):
        datos = {"expediente_id": self.exp["id"], "fecha": "2026-12-10", "via": "Teléfono", "sentido": "ENVIADA",
                 "con_quien": "Depósito", "asunto": asunto, "requiere_respuesta": True, "plazo_dias": 5}
        datos.update(cambios)
        return negocio.crear_comunicacion(self.con, datos)

    def test_urgente_va_primero_y_avisa_desde_el_primer_dia(self):
        comun = self._nueva("Común", fecha="2026-12-11")
        urgente = self._nueva("Urgente", urgente=True)
        hoy = date(2026, 12, 11)
        self.assertEqual([c["asunto"] for c in negocio.listar_comunicaciones(self.con, hoy=hoy)], ["Urgente", "Común"])
        alertas = [a for a in negocio.alertas(self.con, hoy=hoy) if a.get("comunicacion_id")]
        self.assertEqual([(a["tipo"], a["urgencia"], a["comunicacion_id"]) for a in alertas],
                         [("comunicacion_urgente", 1, urgente["id"])])
        self.assertIn("Urgente sin responder (hace 1 día)", alertas[0]["mensaje"])

        # Se saca la marca editando; una resuelta urgente ya no va primero.
        sin = negocio.editar_comunicacion(self.con, urgente["id"], urgente["version"], {"urgente": False})
        self.assertEqual(sin["urgente"], 0)
        self.assertEqual([a for a in negocio.alertas(self.con, hoy=hoy) if a.get("comunicacion_id")], [])
        otra = negocio.editar_comunicacion(self.con, comun["id"], comun["version"], {"urgente": True})
        negocio.resolver_comunicacion(self.con, otra["id"], otra["version"])
        self.assertEqual([c["asunto"] for c in negocio.listar_comunicaciones(self.con, hoy=hoy)], ["Común", "Urgente"])

    def test_una_base_vieja_suma_la_columna(self):
        vieja = Path(self.entorno.dir) / "vieja.db"
        con = db.conectar(vieja)
        self.addCleanup(con.close)
        sin_urgente = db.ESQUEMA_SEGUIMIENTO.replace(
            "  version INTEGER NOT NULL DEFAULT 1,\n  urgente INTEGER NOT NULL DEFAULT 0 CHECK (urgente IN (0, 1))\n",
            "  version INTEGER NOT NULL DEFAULT 1\n")
        self.assertNotEqual(sin_urgente, db.ESQUEMA_SEGUIMIENTO)
        con.executescript(db.ESQUEMA)
        con.executescript(sin_urgente)
        con.execute("INSERT INTO comunicacion (fecha, via, sentido, estado, creado) "
                    "VALUES ('2026-01-02', 'Mail', 'ENVIADA', 'REGISTRADA', '2026-01-02T00:00:00Z')")
        db.inicializar(vieja, {})
        db.inicializar(vieja, {})  # dos veces no falla
        columnas = [f["name"] for f in con.execute("PRAGMA table_info(comunicacion)")]
        self.assertEqual(columnas.count("urgente"), 1)
        self.assertEqual(con.execute("SELECT urgente FROM comunicacion").fetchone()[0], 0)
