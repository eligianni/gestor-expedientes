"""Deshacer el envío de una entrega: contraseña especial (modo local) o la propia de la administradora (servidor)."""
import json

from gestor import auth, db, negocio
from tests import ayudas, datos_prueba

CLAVE = "clave-especial-de-eli"


class PruebaDeshacerEnvioLocal(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        anterior = auth.ITERACIONES
        auth.ITERACIONES = 1000
        self.addCleanup(setattr, auth, "ITERACIONES", anterior)
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)

    def _deshacer(self, entrega, clave, motivo="Se mandó sin la FC firmada"):
        return self.servidor.post("/api/entregas/%d/deshacer-envio" % entrega["id"],
                                  {"version": entrega["version"], "motivo": motivo, "clave": clave})

    def test_sin_clave_definida_no_se_puede(self):
        _, entrega = datos_prueba.entrega_enviada(self.con)
        self.assertFalse(self.servidor.get("/api/clave-especial").json()["datos"]["configurada"])
        resp = self._deshacer(entrega, "cualquiera-123456")
        self.assertEqual(resp.estado, 403)
        self.assertIn("Configuración", resp.json()["error"]["mensaje"])

    def test_deshace_con_la_clave_y_quita_el_pase_del_envio(self):
        exp, entrega = datos_prueba.entrega_enviada(self.con)
        self.assertEqual((exp["estado"], exp["datos"]["tramite"]["pase"]), ("ENVIADO", "2026-10-05"))
        self.assertEqual(self.servidor.put("/api/clave-especial", {"nueva": CLAVE}).estado, 200)
        # Clave equivocada: no cambia nada y queda en el registro de accesos.
        mal = self._deshacer(entrega, "otra-clave-cualquiera")
        self.assertEqual(mal.estado, 403)
        self.assertEqual(negocio.obtener_entrega(self.con, entrega["id"])["estado"], "ENVIADA")
        # Sin motivo: 400.
        self.assertEqual(self._deshacer(entrega, CLAVE, motivo=" ").estado, 400)
        ok = self._deshacer(entrega, CLAVE)
        self.assertEqual(ok.estado, 200, ok.texto())
        datos = ok.json()["datos"]
        self.assertEqual((datos["estado"], datos["fecha_envio"]), ("ABIERTA", None))
        exp = negocio.obtener_expediente(self.con, exp["id"])
        self.assertEqual(exp["estado"], "FIRMADO")
        self.assertIsNone(exp["datos"]["tramite"]["pase"])
        ultimo = exp["datos"]["historial"][-1]
        self.assertEqual((ultimo["accion"], ultimo["desde"], ultimo["motivo"]),
                         ("DESHACER_ENVIO", "ENVIADO", "Se mandó sin la FC firmada"))
        # Se puede volver a enviar.
        otra = negocio.enviar_entrega(self.con, entrega["id"], datos["version"], "2026-10-07")
        self.assertEqual(otra["estado"], "ENVIADA")

    def test_el_pase_dado_antes_se_conserva(self):
        exp, entrega = datos_prueba.entrega_enviada(self.con, pase_antes=True)
        pase = exp["datos"]["tramite"]["pase"]
        auth.guardar_clave_especial(self.con, CLAVE)
        self.assertEqual(self._deshacer(entrega, CLAVE).estado, 200)
        exp = negocio.obtener_expediente(self.con, exp["id"])
        self.assertEqual((exp["estado"], exp["datos"]["tramite"]["pase"]), ("COMPLETO", pase))

    def test_cambiar_la_clave_pide_la_actual_y_no_queda_en_el_historial(self):
        self.assertEqual(self.servidor.put("/api/clave-especial", {"nueva": "corta"}).estado, 400)
        self.assertEqual(self.servidor.put("/api/clave-especial", {"nueva": CLAVE}).estado, 200)
        self.assertEqual(self.servidor.put("/api/clave-especial", {"nueva": "una-nueva-clave-9", "actual": "mal-mal-mal-1"}).estado, 403)
        self.assertEqual(self.servidor.put("/api/clave-especial", {"nueva": "una-nueva-clave-9", "actual": CLAVE}).estado, 200)
        for fila in self.con.execute("SELECT antes, despues FROM evento WHERE tabla = 'clave_especial'"):
            for valor in (fila["antes"], fila["despues"]):
                if valor:
                    self.assertEqual(json.loads(valor)["clave_hash"], "(oculta)")

    def test_cinco_fallidos_bloquean(self):
        _, entrega = datos_prueba.entrega_enviada(self.con)
        auth.guardar_clave_especial(self.con, CLAVE)
        for _ in range(auth.MAX_FALLIDOS_USUARIO):
            self.assertEqual(self._deshacer(entrega, "no-es-la-clave-1").estado, 403)
        resp = self._deshacer(entrega, CLAVE)
        self.assertEqual(resp.estado, 403)
        self.assertIn("Esperá", resp.json()["error"]["mensaje"])

    def test_una_entrega_abierta_no_se_deshace(self):
        auth.guardar_clave_especial(self.con, CLAVE)
        entrega = negocio.crear_entrega(self.con, "HBI")
        self.assertEqual(self._deshacer(entrega, CLAVE).estado, 422)

