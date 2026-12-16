"""Modo servidor: usuarios, sesiones, permisos, CSRF, redes permitidas, carpetas y HTTPS."""
import http.client
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from gestor import auth, config, db, negocio, server
from tests import datos_prueba
from tests.ayudas import CasoConEntorno


class Cliente:
    """Cliente HTTP mínimo que guarda la cookie de sesión y manda Origin como un navegador."""

    def __init__(self, puerto, contexto=None):
        self.puerto = puerto
        self.contexto = contexto
        self.cookie = None
        self.origen = "%s://127.0.0.1:%d" % ("https" if contexto else "http", puerto)

    def pedir(self, metodo, ruta, datos=None, origen=True, cabeceras=None):
        if self.contexto is not None:
            con = http.client.HTTPSConnection("127.0.0.1", self.puerto, timeout=30, context=self.contexto)
        else:
            con = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=30)
        enviar = dict(cabeceras or {})
        cuerpo = None
        if datos is not None:
            cuerpo = json.dumps(datos).encode("utf-8")
            enviar["Content-Type"] = "application/json"
        if origen and metodo in ("POST", "PUT"):
            enviar["Origin"] = self.origen
        if self.cookie:
            enviar["Cookie"] = self.cookie
        try:
            con.request(metodo, ruta, body=cuerpo, headers=enviar)
            resp = con.getresponse()
            contenido = resp.read()
            for clave, valor in resp.getheaders():
                if clave.lower() == "set-cookie":
                    par = valor.split(";")[0]
                    self.cookie = None if par.endswith("=") else par
            self.ultimas_cabeceras = dict(resp.getheaders())
            try:
                return resp.status, json.loads(contenido.decode("utf-8"))
            except ValueError:
                return resp.status, contenido
        finally:
            con.close()


class CasoServidor(CasoConEntorno):
    TLS = None

    def setUp(self):
        super().setUp()
        anterior = auth.ITERACIONES
        auth.ITERACIONES = 1000  # rápido en las pruebas; en uso real son 600.000
        self.addCleanup(setattr, auth, "ITERACIONES", anterior)
        auth.SESIONES = auth.Sesiones()
        self.cfg = config.cargar_config()
        self.carpeta_docs = Path(tempfile.mkdtemp(prefix="gestor-docs-"))
        self.addCleanup(shutil.rmtree, self.carpeta_docs, True)
        self.conf = dict(config.SERVIDOR_POR_DEFECTO, modo="servidor", host="127.0.0.1",
                         carpetas_permitidas=[str(self.carpeta_docs)],
                         carpeta_registros=str(self.entorno.dir / "registros"))
        self.httpd = server.crear_servidor(0, self.cfg, servidor=self.conf, tls=self.TLS)
        hilo = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        hilo.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.puerto = self.httpd.server_address[1]
        self.con = db.conectar(config.ruta(self.cfg, "base_datos"))
        self.addCleanup(self.con.close)
        auth.crear_usuario(self.con, "admin", "Ana Admin", "ADMIN", "pase-de-ana-1234", debe_cambiar=False)
        auth.crear_usuario(self.con, "conta", "Carla Contable", "CONTABLE", "pase-de-carla-456", debe_cambiar=False)
        auth.crear_usuario(self.con, "mira", "Mora Consulta", "CONSULTA", "pase-de-mora-789", debe_cambiar=False)

    def cliente(self):
        return Cliente(self.puerto)

    def ingresar(self, usuario, clave):
        cliente = self.cliente()
        estado, datos = cliente.pedir("POST", "/api/sesion/ingresar", {"usuario": usuario, "clave": clave})
        self.assertEqual(estado, 200, datos)
        return cliente


class PruebaSesiones(CasoServidor):

    def test_sin_sesion_solo_salud_sesion_y_pantalla(self):
        cliente = self.cliente()
        estado, datos = cliente.pedir("GET", "/api/salud")
        self.assertEqual((estado, datos["modo"]), (200, "servidor"))
        self.assertNotIn("usuario", datos)
        estado, datos = cliente.pedir("GET", "/api/sesion")
        self.assertEqual((estado, datos["datos"]["usuario"]), (200, None))
        self.assertEqual(cliente.pedir("GET", "/")[0], 200)
        for metodo, ruta in (("GET", "/api/expedientes"), ("GET", "/api/oc"), ("GET", "/api/parametros"),
                             ("GET", "/api/exportes/calendario.xlsx"), ("POST", "/api/base/backup")):
            estado, datos = cliente.pedir(metodo, ruta, {} if metodo == "POST" else None)
            self.assertEqual(estado, 401, ruta)
            self.assertEqual(datos["error"]["codigo"], "sin_sesion")

    def test_ingreso_cookie_segura_y_salida(self):
        cliente = self.ingresar("admin", "pase-de-ana-1234")
        self.assertTrue(cliente.cookie.startswith(auth.NOMBRE_COOKIE + "="))
        cookie = cliente.ultimas_cabeceras["Set-Cookie"]
        for atributo in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(atributo, cookie)
        estado, datos = cliente.pedir("GET", "/api/sesion")
        self.assertEqual(datos["datos"]["usuario"]["nombre_usuario"], "admin")
        self.assertNotIn("clave_hash", datos["datos"]["usuario"])
        self.assertEqual(cliente.pedir("GET", "/api/expedientes")[0], 200)
        guardada = cliente.cookie
        self.assertEqual(cliente.pedir("POST", "/api/sesion/salir", {})[0], 200)
        cliente.cookie = guardada  # el token viejo ya no sirve aunque alguien lo haya copiado
        self.assertEqual(cliente.pedir("GET", "/api/expedientes")[0], 401)
        resultados = [f["resultado"] for f in auth.accesos_recientes(self.con)]
        self.assertEqual(resultados[:2], ["SALIDA", "INGRESO"])

    def test_clave_incorrecta_mensaje_generico_y_bloqueo(self):
        cliente = self.cliente()
        estado, datos = cliente.pedir("POST", "/api/sesion/ingresar", {"usuario": "nadie", "clave": "x"})
        self.assertEqual((estado, datos["error"]["mensaje"]), (401, auth.MENSAJE_INCORRECTO))
        estado, datos = cliente.pedir("POST", "/api/sesion/ingresar", {"usuario": "conta", "clave": "mal"})
        self.assertEqual((estado, datos["error"]["mensaje"]), (401, auth.MENSAJE_INCORRECTO))
        for _ in range(auth.MAX_FALLIDOS_USUARIO - 1):
            cliente.pedir("POST", "/api/sesion/ingresar", {"usuario": "conta", "clave": "mal"})
        # Bloqueado: ni con la contraseña correcta.
        estado, datos = cliente.pedir("POST", "/api/sesion/ingresar", {"usuario": "conta", "clave": "pase-de-carla-456"})
        self.assertEqual(estado, 401)
        self.assertIn("bloqueado", datos["error"]["mensaje"])
        # La administradora lo desbloquea.
        admin = self.ingresar("admin", "pase-de-ana-1234")
        id_conta = next(u["id"] for u in auth.listar_usuarios(self.con) if u["nombre_usuario"] == "conta")
        lista = admin.pedir("GET", "/api/usuarios")[1]["datos"]["usuarios"]
        self.assertTrue(next(u for u in lista if u["nombre_usuario"] == "conta")["bloqueado"])
        self.assertEqual(admin.pedir("POST", "/api/usuarios/%d/desbloquear" % id_conta, {})[0], 200)
        self.ingresar("conta", "pase-de-carla-456")

    def test_usuario_dado_de_baja_pierde_la_sesion(self):
        conta = self.ingresar("conta", "pase-de-carla-456")
        admin = self.ingresar("admin", "pase-de-ana-1234")
        usuario = next(u for u in auth.listar_usuarios(self.con) if u["nombre_usuario"] == "conta")
        estado, datos = admin.pedir("PUT", "/api/usuarios/%d" % usuario["id"], {"version": usuario["version"], "activo": False})
        self.assertEqual(estado, 200, datos)
        self.assertEqual(conta.pedir("GET", "/api/expedientes")[0], 401)
        estado, _ = self.cliente().pedir("POST", "/api/sesion/ingresar", {"usuario": "conta", "clave": "pase-de-carla-456"})
        self.assertEqual(estado, 401)

    def test_alta_con_clave_provisoria_obliga_a_cambiarla(self):
        admin = self.ingresar("admin", "pase-de-ana-1234")
        estado, datos = admin.pedir("POST", "/api/usuarios", {"nombre_usuario": "Nueva.Persona", "nombre": "Nueva Persona",
                                                              "rol": "CONTABLE"})
        self.assertEqual(estado, 200, datos)
        self.assertEqual(datos["datos"]["nombre_usuario"], "nueva.persona")
        provisoria = datos["datos"]["clave_temporal"]
        nueva = self.ingresar("nueva.persona", provisoria)
        estado, datos = nueva.pedir("GET", "/api/expedientes")
        self.assertEqual((estado, datos["error"]["codigo"]), (403, "cambiar_clave"))
        estado, datos = nueva.pedir("POST", "/api/sesion/clave", {"actual": provisoria, "nueva": "corta"})
        self.assertEqual(estado, 422)
        estado, datos = nueva.pedir("POST", "/api/sesion/clave", {"actual": provisoria, "nueva": "una-clave-larga-y-mia"})
        self.assertEqual(estado, 200, datos)
        self.assertEqual(nueva.pedir("GET", "/api/expedientes")[0], 200)
        fila = self.con.execute("SELECT clave_hash FROM usuario WHERE nombre_usuario = 'nueva.persona'").fetchone()
        self.assertTrue(fila["clave_hash"].startswith("pbkdf2_sha256$"))
        self.assertNotIn("una-clave-larga-y-mia", fila["clave_hash"])

    def test_no_queda_sin_administradora(self):
        admin = self.ingresar("admin", "pase-de-ana-1234")
        yo = next(u for u in auth.listar_usuarios(self.con) if u["nombre_usuario"] == "admin")
        estado, datos = admin.pedir("PUT", "/api/usuarios/%d" % yo["id"], {"version": yo["version"], "rol": "CONTABLE"})
        self.assertEqual(estado, 422)


class PruebaPermisos(CasoServidor):

    def test_consulta_solo_lee(self):
        mira = self.ingresar("mira", "pase-de-mora-789")
        self.assertEqual(mira.pedir("GET", "/api/expedientes")[0], 200)
        self.assertEqual(mira.pedir("GET", "/api/oc")[0], 200)
        estado, datos = mira.pedir("POST", "/api/expedientes", {"oc": "4500000001"})
        self.assertEqual((estado, datos["error"]["codigo"]), (403, "sin_permiso"))
        self.assertEqual(mira.pedir("POST", "/api/base/backup", {})[0], 403)
        self.assertEqual(mira.pedir("GET", "/api/usuarios")[0], 403)
        # Tampoco busca ni lee los mails de la cuenta de Gmail conectada.
        self.assertEqual(mira.pedir("GET", "/api/correo/mails?texto=factura")[0], 403)
        self.assertEqual(mira.pedir("GET", "/api/correo/mails/41")[0], 403)
        # Su propia contraseña sí la puede cambiar.
        estado, datos = mira.pedir("POST", "/api/sesion/clave", {"actual": "pase-de-mora-789", "nueva": "otra-frase-de-mora"})
        self.assertEqual(estado, 200, datos)

    def test_contable_trabaja_pero_no_administra(self):
        conta = self.ingresar("conta", "pase-de-carla-456")
        self.assertEqual(conta.pedir("POST", "/api/base/backup", {})[0], 200)
        for metodo, ruta in (("GET", "/api/usuarios"), ("POST", "/api/base/restaurar"), ("GET", "/api/config-local"),
                             ("PUT", "/api/parametros"), ("GET", "/api/accesos")):
            self.assertEqual(conta.pedir(metodo, ruta, {} if metodo != "GET" else None)[0], 403, ruta)

    def test_cosas_que_no_se_hacen_en_el_servidor(self):
        admin = self.ingresar("admin", "pase-de-ana-1234")
        self.assertEqual(admin.pedir("POST", "/api/apagar", {})[0], 403)
        self.assertEqual(admin.pedir("PUT", "/api/config-local", {"base_datos": "x.db"})[0], 403)
        self.assertEqual(admin.pedir("POST", "/api/expedientes/1/carpeta/abrir", {})[0], 422)

    def test_los_cambios_quedan_a_nombre_de_quien_inicio_sesion(self):
        with db.transaccion(self.con):
            db.insertar(self.con, "proveedor", {"sap": "77170", "razon_social": "GRUPO EFIA S.R.L."})
        conta = self.ingresar("conta", "pase-de-carla-456")
        estado, datos = conta.pedir("POST", "/api/comunicaciones", {
            "sap": "77170", "fecha": "2026-12-01", "via": "Mail", "sentido": "ENVIADA", "asunto": "Prueba"})
        self.assertEqual(estado, 200, datos)
        self.assertEqual(datos["datos"]["usuario"], "conta")
        fila = self.con.execute("SELECT usuario, pc FROM evento ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((fila["usuario"], fila["pc"]), ("conta", "127.0.0.1"))
        self.assertIsNone(getattr(db._PEDIDO, "usuario", None))  # este hilo (el de la prueba) no quedó marcado


class PruebaProtecciones(CasoServidor):

    def test_post_sin_origen_o_de_otro_sitio_se_rechaza(self):
        cliente = self.ingresar("admin", "pase-de-ana-1234")
        estado, datos = cliente.pedir("POST", "/api/base/backup", {}, origen=False)
        self.assertEqual((estado, datos["error"]["codigo"]), (403, "origen"))
        estado, _ = cliente.pedir("POST", "/api/base/backup", {}, origen=False,
                                  cabeceras={"Origin": "http://sitio-malo.example"})
        self.assertEqual(estado, 403)
        estado, _ = self.cliente().pedir("POST", "/api/sesion/ingresar", {"usuario": "admin", "clave": "pase-de-ana-1234"},
                                         origen=False)
        self.assertEqual(estado, 403)

    def test_cabeceras_de_seguridad(self):
        cliente = self.cliente()
        cliente.pedir("GET", "/")
        cab = cliente.ultimas_cabeceras
        self.assertEqual(cab["X-Frame-Options"], "DENY")
        self.assertEqual(cab["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'self'", cab["Content-Security-Policy"])
        self.assertEqual(cab["Cache-Control"], "no-store")

    def test_redes_permitidas(self):
        self.assertTrue(self.httpd.verify_request(None, ("192.168.1.20", 5000)))
        self.assertTrue(self.httpd.verify_request(None, ("10.4.0.7", 5000)))
        self.assertFalse(self.httpd.verify_request(None, ("8.8.8.8", 5000)))
        self.assertFalse(self.httpd.verify_request(None, ("no-es-ip", 5000)))

    def test_carpetas_fuera_de_las_permitidas_no_se_leen(self):
        self.assertTrue(negocio.dentro_de_permitidas(str(self.carpeta_docs / "OC 1"), [str(self.carpeta_docs)]))
        self.assertFalse(negocio.dentro_de_permitidas(str(self.carpeta_docs / ".." / "otra"), [str(self.carpeta_docs)]))
        self.assertFalse(negocio.dentro_de_permitidas("C:/Windows", []))

    def test_registro_de_pedidos(self):
        cliente = self.ingresar("admin", "pase-de-ana-1234")
        cliente.pedir("GET", "/api/expedientes")
        for manejador in self.httpd.registro.handlers:
            manejador.flush()
        texto = (self.entorno.dir / "registros" / "pedidos.log").read_text(encoding="utf-8")
        self.assertIn("127.0.0.1 admin \"GET /api/expedientes", texto)
        self.assertNotIn("pase-de-ana-1234", texto)
        for manejador in list(self.httpd.registro.handlers):
            manejador.close()
            self.httpd.registro.removeHandler(manejador)


class PruebaContrasenas(unittest.TestCase):

    def test_hash_y_verificacion(self):
        guardado = auth.hash_clave("una clave cualquiera", iteraciones=1000)
        self.assertTrue(auth.verificar_clave("una clave cualquiera", guardado))
        self.assertFalse(auth.verificar_clave("una clave cualquierA", guardado))
        self.assertNotEqual(guardado, auth.hash_clave("una clave cualquiera", iteraciones=1000))  # sal distinta
        self.assertFalse(auth.verificar_clave("x", "basura"))

    def test_politica(self):
        for mala in ("corta", "aaaaaaaaaaaaaa", "conta-123456789"):
            with self.assertRaises(auth.ErrorUsuario):
                auth.validar_clave_nueva(mala, "conta")
        auth.validar_clave_nueva("una-clave-larga-y-mia", "conta")
        self.assertEqual(len(auth.clave_temporal()), 19)

    def test_por_defecto_muchas_iteraciones(self):
        self.assertGreaterEqual(auth.ITERACIONES, 600_000)


def _certificado_de_prueba(carpeta):
    openssl = shutil.which("openssl")
    if openssl is None:
        return None
    cert, clave = carpeta / "c.crt", carpeta / "c.key"
    resultado = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", str(clave),
                                "-out", str(cert), "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                               capture_output=True)
    return (cert, clave) if resultado.returncode == 0 else None


@unittest.skipUnless(shutil.which("openssl"), "sin openssl para crear un certificado de prueba")
class PruebaHttps(CasoServidor):

    def setUp(self):
        self._dir_cert = Path(tempfile.mkdtemp(prefix="gestor-cert-"))
        self.par = _certificado_de_prueba(self._dir_cert)
        if self.par is None:
            self.skipTest("no se pudo crear el certificado de prueba")
        self.TLS = server.contexto_tls(*self.par)
        super().setUp()
        self.addCleanup(shutil.rmtree, self._dir_cert, True)

    def cliente(self):
        contexto = ssl.create_default_context(cafile=str(self.par[0]))
        return Cliente(self.puerto, contexto)

    def test_https_con_hsts_y_sesion(self):
        cliente = self.ingresar("admin", "pase-de-ana-1234")
        self.assertEqual(cliente.pedir("GET", "/api/expedientes")[0], 200)
        self.assertIn("max-age", cliente.ultimas_cabeceras["Strict-Transport-Security"])

    def test_solo_tls_1_2_o_mas_nuevo(self):
        self.assertGreaterEqual(self.TLS.minimum_version, ssl.TLSVersion.TLSv1_2)


class PruebaModoLocal(CasoConEntorno):
    """El programa en una PC sigue igual: sin usuarios, pero rechaza pedidos que vienen de otro sitio."""

    def setUp(self):
        super().setUp()
        self.httpd = server.crear_servidor(0, config.cargar_config())
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.cliente = Cliente(self.httpd.server_address[1])

    def test_sin_usuarios(self):
        self.assertEqual(self.cliente.pedir("GET", "/api/expedientes")[0], 200)
        self.assertEqual(self.cliente.pedir("GET", "/api/sesion")[1]["datos"]["modo"], "local")
        self.assertEqual(self.cliente.pedir("GET", "/api/usuarios")[0], 422)

    def test_post_desde_otro_sitio(self):
        estado, _ = self.cliente.pedir("POST", "/api/base/backup", {}, origen=False,
                                       cabeceras={"Origin": "https://sitio-malo.example"})
        self.assertEqual(estado, 403)
        self.assertEqual(self.cliente.pedir("POST", "/api/base/backup", {})[0], 200)
        self.assertEqual(self.cliente.pedir("POST", "/api/base/backup", {}, origen=False)[0], 200)


if __name__ == "__main__":
    unittest.main()


class PruebaDeshacerEnvioServidor(CasoServidor):

    def test_solo_la_administradora_con_su_contrasena(self):
        _, entrega = datos_prueba.entrega_enviada(self.con)
        ruta = "/api/entregas/%d/deshacer-envio" % entrega["id"]
        cuerpo = {"version": entrega["version"], "motivo": "Error", "clave": "pase-de-carla-456"}
        conta = self.ingresar("conta", "pase-de-carla-456")
        self.assertEqual(conta.pedir("POST", ruta, cuerpo)[0], 403)
        admin = self.ingresar("admin", "pase-de-ana-1234")
        self.assertEqual(admin.pedir("PUT", "/api/clave-especial", {"nueva": "clave-especial-de-eli"})[0], 403)
        self.assertEqual(admin.pedir("POST", ruta, dict(cuerpo, clave="no-es-la-de-ana"))[0], 403)
        estado, datos = admin.pedir("POST", ruta, dict(cuerpo, clave="pase-de-ana-1234"))
        self.assertEqual(estado, 200, datos)
        self.assertEqual(datos["datos"]["estado"], "ABIERTA")
