"""Una OC consumida por completo (o cerrada en SAP) está cerrada: no reclama meses sin validar ni avisa que vence."""
from gestor import db, negocio, util
from tests import ayudas


def _oc(numero, centralizada=0):
    return {"numero": numero, "efector": "HBI", "sap": "96398", "razon_social": "LIDERES CONSULTORES", "tipo": "SERVICIO",
            "vig_desde": "2026-01-01", "vig_hasta": "2026-12-31", "objeto": "servicio de seguridad", "objeto_articulo": "al",
            "centralizada": centralizada,
            "renglones": [{"pos": 1, "descripcion": "VIGILANCIA", "cantidad": "3", "unidad": "MES", "precio_centavos": 1}]}


class PruebaOcCerrada(ayudas.CasoConServidor):

    def setUp(self):
        super().setUp()
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)

    def _consumir(self, numero, periodo, cantidad, tipo="COMUN"):
        exp = negocio.crear_expediente(self.con, {"tipo": tipo, "oc": numero, "efector": "HBI", "periodo": periodo})
        remitos = [{"numero": "R-%s" % periodo, "fecha": periodo + "-20", "fecha_firma": None, "es_equipo_comodato": False,
                    "aclara_periodo": False, "items": [{"pos": 1, "cantidad": cantidad, "codigo": ""}]}]
        negocio.actualizar_expediente(self.con, exp["id"], exp["version"], {"datos": {"remitos": remitos}})

    def test_consumida_no_reclama_meses(self):
        negocio.crear_oc_manual(self.con, _oc("4500570508"))
        hoy = util.fecha_desde_texto("2026-11-30")
        reclamos = [a for a in negocio.alertas(self.con, hoy=hoy) if a["oc"] == "4500570508" and a["tipo"] == "periodo_atrasado"]
        self.assertTrue(reclamos)  # con saldo, reclama los meses sin validar
        for periodo in ("2026-01", "2026-02", "2026-03"):
            self._consumir("4500570508", periodo, "1")
        alertas = [a for a in negocio.alertas(self.con, hoy=hoy) if a["oc"] == "4500570508"]
        self.assertEqual(alertas, [])
        fila = next(f for f in negocio.calendario(self.con, 2026, hoy="2026-11-30")["filas"] if f["oc"] == "4500570508")
        self.assertTrue(fila["cerrada"])
        self.assertNotIn("atrasado", {c["estado"] for c in fila["celdas"]})
        oc = next(o for o in negocio.listar_oc(self.con) if o["numero"] == "4500570508")
        self.assertTrue(oc["cerrada"])
        self.assertTrue(negocio.ficha_oc(self.con, "4500570508")["oc"]["cerrada"])

    def test_centralizada_consumida_en_el_tablero(self):
        negocio.crear_oc_manual(self.con, _oc("4500570509", centralizada=1))
        for periodo in ("2026-01", "2026-02", "2026-03"):
            self._consumir("4500570509", periodo, "1", tipo="CENTRALIZADA")
        tablero = negocio.tablero_centralizadas(self.con, 2026, "HBI", hoy=util.fecha_desde_texto("2026-11-30"))
        fila = next(f for f in tablero["filas"] if f["oc"] == "4500570509")
        self.assertTrue(fila["cerrada"])
        self.assertNotIn("atrasado", {c["estado"] for c in fila["celdas"]})
