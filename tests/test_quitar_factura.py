"""Quitar la factura cargada por error (con confirmación en pantalla): no se borra el expediente ni su historial."""
from gestor import db, negocio
from tests import ayudas, datos_prueba

EX = "EX-2026-11112222- -INSSJP-GESP#INSSJP"


class PruebaQuitarFactura(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)

    def _quitar(self, **valores):
        return self.servidor.post("/api/expedientes/%d/factura/quitar" % self.exp["id"], dict({"version": self.exp["version"]}, **valores))

    def test_quita_la_factura_y_deja_el_sii(self):
        sii = self.exp["datos"]["sii"]
        resp = self._quitar()
        self.assertEqual(resp.estado, 200, resp.texto())
        exp = resp.json()["datos"]
        self.assertEqual((exp["factura"], exp["datos"]["factura"]), ("", {}))
        self.assertEqual(exp["datos"]["sii"], sii)
        self.assertEqual(exp["datos"]["historial"][-1]["accion"], "QUITAR_FACTURA")
        self.assertEqual(self._quitar(version=exp["version"]).estado, 422)  # ya no tiene factura

    def test_quitar_tambien_el_sii(self):
        exp = self._quitar(con_sii=True).json()["datos"]
        self.assertEqual(exp["datos"]["sii"], {})

    def test_controlado_vuelve_a_borrador(self):
        self.exp = negocio.tramitar(self.con, self.exp["id"], self.exp["version"], "caratular", {"expediente": EX})
        self.assertEqual(self.exp["estado"], "CONTROLADO")
        exp = self._quitar().json()["datos"]
        self.assertEqual((exp["estado"], exp["datos"]["gde"]["expediente"]), ("BORRADOR", EX))

    def test_no_se_quita_si_ya_esta_en_sap(self):
        self.exp = negocio.tramitar(self.con, self.exp["id"], self.exp["version"], "factura_doc", {"documento": "5105600123"})
        resp = self._quitar()
        self.assertEqual(resp.estado, 422)
        self.assertIn("SAP", resp.json()["error"]["mensaje"])

    def test_no_se_quita_en_firma(self):
        self.exp = negocio.tramitar(self.con, self.exp["id"], self.exp["version"], "caratular", {"expediente": EX})
        self.exp = negocio.tramitar(self.con, self.exp["id"], self.exp["version"], "autorizacion_en_firma", {})
        self.assertEqual(self.exp["estado"], "EN_FIRMA")
        resp = self._quitar()
        self.assertEqual(resp.estado, 422)
        self.assertIn("en firma", resp.json()["error"]["mensaje"])
