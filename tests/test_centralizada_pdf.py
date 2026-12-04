"""El PDF de la OC con la UOC del hospital no le saca la marca a una OC centralizada (org. 0100/0110, como INHAR Pyxis)."""
import json
import tempfile
from pathlib import Path

from gestor import db, negocio
from tests import ayudas, datos_prueba, pdf_prueba

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "expedientes"
CARPETA = "EX-2026-99349179_MACATEX"


class PruebaCentralizadaPdf(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.pdf = Path(carpeta.name) / "oc.pdf"
        texto = next((FIXTURES / CARPETA).glob("0005_*.txt")).read_text(encoding="utf-8")
        self.pdf.write_bytes(pdf_prueba.pdf_desde_texto(texto, fuente="cid", envolver=True))
        datos_prueba.preparar_macatex(self.con)
        self.numero = datos_prueba.OC_MACATEX
        self._marcar(1)

    def _oc(self):
        return db.leer_fila(self.con, "oc", {"numero": self.numero})

    def _marcar(self, valor, del_pdf=False):
        with db.transaccion(self.con):
            oc = self._oc()
            db.actualizar_con_version(self.con, "oc", {"numero": self.numero}, oc["version"],
                                      {"centralizada": valor, "campos_manuales": ["centralizada"] if del_pdf else []})
            if del_pdf:
                db.registrar_evento(self.con, "IMPORTACION", "oc", {"numero": self.numero}, None,
                                    {"fuente": negocio.FUENTE_PDF, "archivo": "oc.pdf", "leido": {}})

    def test_el_pdf_no_propone_ni_aplica_sacar_la_marca(self):
        resp = self.servidor.subir("/api/oc/%s/pdf" % self.numero, self.pdf)
        self.assertEqual(resp.estado, 200, resp.texto())
        comparacion = resp.json()["datos"]
        self.assertEqual(comparacion["leido"]["centralizada"], 0)
        self.assertNotIn("centralizada", [c["campo"] for c in comparacion["campos_oc"]])
        oc = comparacion["oc"]
        resp = self.servidor.post("/api/oc/%s/pdf/aplicar" % self.numero, {
            "version": oc["version"], "archivo": "oc.pdf", "leido": comparacion["leido"],
            "oc": {"centralizada": 0, "objeto": "adquisición de telas e hilos"}, "renglones": []})
        self.assertEqual(resp.estado, 200, resp.texto())
        self.assertEqual(self._oc()["centralizada"], 1)
        # Y el alta desde la ficha crea la validación, no un expediente común.
        exp = negocio.crear_expediente(self.con, {"tipo": "COMUN", "oc": self.numero})
        self.assertEqual(exp["tipo"], "CENTRALIZADA")

    def test_restaura_la_marca_que_saco_el_pdf(self):
        self._marcar(0, del_pdf=True)
        self.assertEqual(negocio.restaurar_centralizadas_del_pdf(self.con), [self.numero])
        oc = self._oc()
        self.assertEqual(oc["centralizada"], 1)
        self.assertNotIn("centralizada", json.loads(oc["campos_manuales"]))
        self.assertEqual(negocio.restaurar_centralizadas_del_pdf(self.con), [])

    def test_no_restaura_lo_cambiado_a_mano(self):
        self._marcar(0)  # sin PDF: la usuaria la desmarcó
        self.assertEqual(negocio.restaurar_centralizadas_del_pdf(self.con), [])
        self.assertEqual(self._oc()["centralizada"], 0)

    def test_no_restaura_si_despues_la_desmarcaron_de_nuevo(self):
        self._marcar(0, del_pdf=True)
        self._marcar(1)
        self._marcar(0)
        self.assertEqual(negocio.restaurar_centralizadas_del_pdf(self.con), [])
        self.assertEqual(self._oc()["centralizada"], 0)
