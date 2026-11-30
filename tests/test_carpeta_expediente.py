"""Carpeta de la documentación de cada expediente: se guarda la ruta y un botón la abre en el explorador de esta PC."""
import tempfile
from pathlib import Path
from unittest import mock

from gestor import db, server
from tests import ayudas, datos_prueba


class PruebaCarpetaExpediente(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        con = db.conectar(self.entorno.ruta_base)
        try:
            self.exp = datos_prueba.armar_expediente_efia(con)
        finally:
            con.close()
        self.carpeta = tempfile.mkdtemp()

    def _guardar(self, ruta):
        return self.servidor.put("/api/expedientes/%d/carpeta" % self.exp["id"], {"version": self.exp["version"], "carpeta": ruta})

    def test_guardar_y_abrir(self):
        resp = self._guardar('  "%s"  ' % self.carpeta)  # al copiar la ruta en Windows suele venir entre comillas
        self.assertEqual(resp.estado, 200, resp.texto())
        self.assertEqual(resp.json()["datos"]["datos"]["carpeta"], self.carpeta)
        with mock.patch.object(server, "abrir_en_explorador") as abrir:
            resp = self.servidor.post("/api/expedientes/%d/carpeta/abrir" % self.exp["id"], {})
        self.assertEqual(resp.estado, 200, resp.texto())
        abrir.assert_called_once_with(self.carpeta)

    def test_carpeta_que_no_existe(self):
        self._guardar(self.carpeta + "-no-existe")
        with mock.patch.object(server, "abrir_en_explorador") as abrir:
            resp = self.servidor.post("/api/expedientes/%d/carpeta/abrir" % self.exp["id"], {})
        self.assertEqual(resp.estado, 422)
        self.assertIn("no existe", resp.json()["error"]["mensaje"])
        abrir.assert_not_called()

    def test_sin_carpeta(self):
        resp = self.servidor.post("/api/expedientes/%d/carpeta/abrir" % self.exp["id"], {})
        self.assertEqual(resp.estado, 422)


class PruebaPdfDeLaCarpeta(ayudas.CasoConServidor):
    """El paso 3 lista los PDF de la carpeta del expediente y lee el elegido sin subirlo."""

    def setUp(self):
        super().setUp()
        con = db.conectar(self.entorno.ruta_base)
        try:
            self.exp = datos_prueba.armar_expediente_efia(con)
        finally:
            con.close()
        self.carpeta = tempfile.mkdtemp()
        origen = Path(__file__).parent / "pdf_cifrados" / "original.pdf"
        (Path(self.carpeta) / "Factura EFIA.pdf").write_bytes(origen.read_bytes())
        (Path(self.carpeta) / "notas.txt").write_text("x")
        self.servidor.put("/api/expedientes/%d/carpeta" % self.exp["id"], {"version": self.exp["version"], "carpeta": self.carpeta})

    def _leer(self, archivo):
        limite = "limiteprueba"
        cuerpo = "".join("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (limite, k, v)
                         for k, v in (("expediente", str(self.exp["id"])), ("archivo_carpeta", archivo))) + "--%s--\r\n" % limite
        return self.servidor.pedir("POST", "/api/comprobantes/factura-pdf", cuerpo.encode("utf-8"),
                                   {"Content-Type": "multipart/form-data; boundary=%s" % limite})

    def test_lista_y_lee_el_pdf(self):
        resp = self.servidor.get("/api/expedientes/%d/carpeta/pdfs" % self.exp["id"])
        self.assertEqual(resp.json()["datos"]["archivos"], ["Factura EFIA.pdf"])
        resp = self._leer("Factura EFIA.pdf")
        self.assertEqual(resp.estado, 200, resp.texto())
        self.assertIn("0003", resp.json()["datos"]["leido"]["numero"])

    def test_no_lee_fuera_de_la_carpeta(self):
        self.assertEqual(self._leer("../otro.pdf").estado, 422)
