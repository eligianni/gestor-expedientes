"""Un remito no puede pasarse del saldo del renglón de la OC: se avisa y no se guarda."""
from decimal import Decimal

from gestor import db, negocio
from tests import ayudas, datos_prueba


class PruebaRemitoExcedido(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        self.exp = datos_prueba.armar_expediente_efia(self.con)

    def _remito(self, cantidad, numero="00001-00030000"):
        return {"version": self.exp["version"], "remitos": [
            {"numero": numero, "fecha": "2026-08-31", "items": [{"pos": 1, "cantidad": cantidad}]}]}

    def test_disponible_en_el_expediente(self):
        consumo = {f["pos"]: f for f in negocio.consumo_oc(self.con, self.exp["oc"])["renglones"]}
        # Lo disponible para este expediente = saldo del renglón + lo que ya consume el propio expediente (1).
        self.assertEqual(Decimal(self.exp["disponible_por_renglon"]["1"]), Decimal(consumo[1]["saldo"]) + 1)

    def test_no_deja_pasarse_del_saldo(self):
        disponible = Decimal(self.exp["disponible_por_renglon"]["1"])
        ruta = "/api/expedientes/%d/remitos/pegar" % self.exp["id"]
        resp = self.servidor.post(ruta, self._remito(str(disponible)))  # con el 1 que ya tiene, se pasa por 1
        self.assertEqual(resp.estado, 422)
        mensaje = resp.json()["error"]["mensaje"]
        self.assertIn("renglón 1", mensaje)
        self.assertIn("quedan %s" % negocio._cantidad_texto(disponible), mensaje)
        self.assertEqual(len(negocio.obtener_expediente(self.con, self.exp["id"])["datos"]["remitos"]), 1)
        resp = self.servidor.post(ruta, self._remito(str(disponible - 1)))  # justo lo que queda
        self.assertEqual(resp.estado, 200, resp.texto())

    def test_editar_remitos_tambien_controla(self):
        remitos = self.exp["datos"]["remitos"]
        remitos[0]["items"] = [{"pos": 1, "cantidad": str(Decimal(self.exp["disponible_por_renglon"]["1"]) + 1), "codigo": ""}]
        resp = self.servidor.put("/api/expedientes/%d" % self.exp["id"],
                                 {"version": self.exp["version"], "cambios": {"datos": {"remitos": remitos}}})
        self.assertEqual(resp.estado, 422)

    def test_bajar_una_cantidad_siempre_se_puede(self):
        # Aunque otro expediente haya dejado el renglón excedido, corregir hacia abajo no se bloquea.
        otro = negocio.crear_expediente(self.con, {"tipo": "COMUN", "oc": self.exp["oc"], "periodo": "2026-09"})
        self.con.execute("UPDATE renglon SET cantidad = '1' WHERE oc = ? AND pos = 1", (self.exp["oc"],))
        remitos = self.exp["datos"]["remitos"]
        remitos[0]["items"] = [{"pos": 1, "cantidad": "0.5", "codigo": ""}]
        exp = negocio.actualizar_expediente(self.con, self.exp["id"], self.exp["version"], {"datos": {"remitos": remitos}})
        self.assertEqual(exp["datos"]["remitos"][0]["items"][0]["cantidad"], "0.5")
        self.assertTrue(otro["id"])
