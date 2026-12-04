"""Centralizadas con períodos desde el día de inicio (TECME: del 21 al 20, nombrado por el mes en que termina)."""
from gestor import db, negocio
from tests import ayudas

OC = "4500566745"


class PruebaPeriodoCentralizada(ayudas.CasoConEntorno):

    def setUp(self):
        super().setUp()
        db.inicializar(self.entorno.ruta_base, dict(negocio.PARAMETROS_POR_DEFECTO, **self.entorno.config["parametros_iniciales"]))
        self.con = db.conectar(self.entorno.ruta_base)
        self.addCleanup(self.con.close)
        negocio.crear_oc_manual(self.con, {
            "numero": OC, "efector": "HBI", "sap": "73019", "razon_social": "TECME S.A.",
            "fecha_oc": "2025-11-01", "vig_desde": "2025-11-21", "vig_hasta": "2026-11-20", "ca": "1-2025",
            "objeto": "servicio de mantenimiento de respiradores", "objeto_articulo": "al", "tipo": "SERVICIO",
            "concepto_corto": "MANT. RESPIRADORES", "centralizada": 1, "dia_inicio_periodo": 21,
            "renglones": [{"pos": 1, "descripcion": "SERVICIO MENSUAL", "cantidad": "12", "unidad": "MES",
                           "precio_centavos": 100, "importe_centavos": 1200}],
        })

    def _oc(self):
        return db.leer_fila(self.con, "oc", {"numero": OC})

    def _tildar(self, valor=True):
        negocio.actualizar_oc(self.con, OC, self._oc()["version"], {"extras_cv": {"periodo_dia_inicio": valor}})

    def test_por_defecto_mes_calendario(self):
        oc = self._oc()
        self.assertEqual(negocio.periodos_centralizada(oc)[0], "2025-11")
        desde, hasta = negocio.limites_centralizada(oc, "2026-11")
        self.assertEqual((desde.isoformat(), hasta.isoformat()), ("2026-11-01", "2026-11-20"))

    def test_desde_el_dia_de_inicio(self):
        self._tildar()
        oc = self._oc()
        periodos = negocio.periodos_centralizada(oc)
        self.assertEqual((periodos[0], periodos[-1], len(periodos)), ("2025-12", "2026-11", 12))
        desde, hasta = negocio.limites_centralizada(oc, "2026-11")
        self.assertEqual((desde.isoformat(), hasta.isoformat()), ("2026-10-21", "2026-11-20"))
        exp = negocio.crear_expediente(self.con, {"tipo": "CENTRALIZADA", "oc": OC, "periodo": "2025-12"})
        self.assertEqual((exp["periodo_desde"], exp["periodo_hasta"]), ("2025-11-21", "2025-12-20"))
        with self.assertRaises(negocio.ErrorNegocio):
            negocio.crear_expediente(self.con, {"tipo": "CENTRALIZADA", "oc": OC, "periodo": "2025-11"})

    def test_tildarlo_corrige_las_validaciones_cargadas(self):
        exp = negocio.crear_expediente(self.con, {"tipo": "CENTRALIZADA", "oc": OC, "periodo": "2026-11"})
        self.assertEqual((exp["periodo_desde"], exp["periodo_hasta"]), ("2026-11-01", "2026-11-20"))
        fuera = negocio.crear_expediente(self.con, {"tipo": "CENTRALIZADA", "oc": OC, "periodo": "2025-11"})
        self._tildar()
        exp = negocio.obtener_expediente(self.con, exp["id"])
        self.assertEqual((exp["periodo_desde"], exp["periodo_hasta"]), ("2026-10-21", "2026-11-20"))
        # La que queda fuera de la vigencia no se toca (se anula a mano).
        fuera = negocio.obtener_expediente(self.con, fuera["id"])
        self.assertEqual((fuera["periodo_desde"], fuera["periodo_hasta"]), ("2025-11-21", "2025-11-30"))
        # Destildar vuelve al mes calendario.
        self._tildar(False)
        exp = negocio.obtener_expediente(self.con, exp["id"])
        self.assertEqual(exp["periodo_desde"], "2026-11-01")

    def test_praxair_del_29_al_28(self):
        negocio.crear_oc_manual(self.con, {
            "numero": "4500568482", "efector": "HBI", "sap": "31946", "razon_social": "PRAXAIR ARGENTINA S.R.L.",
            "fecha_oc": "2025-11-01", "vig_desde": "2025-11-29", "vig_hasta": "2026-11-28", "ca": "2-2025",
            "objeto": "provisión de gases medicinales", "objeto_articulo": "a la", "tipo": "SERVICIO",
            "concepto_corto": "GASES", "centralizada": 1, "extras_cv": {"periodo_dia_inicio": True},
            "renglones": [{"pos": 1, "descripcion": "OXIGENO", "cantidad": "12", "unidad": "MES",
                           "precio_centavos": 100, "importe_centavos": 1200}],
        })
        oc = db.leer_fila(self.con, "oc", {"numero": "4500568482"})
        self.assertEqual(oc["dia_inicio_periodo"], 1)  # la columna admite hasta 28
        self.assertEqual(negocio.dia_inicio_centralizada(oc), 29)
        periodos = negocio.periodos_centralizada(oc)
        self.assertEqual((periodos[0], periodos[-1], len(periodos)), ("2025-12", "2026-11", 12))
        limites = {p: tuple(d.isoformat() for d in negocio.limites_centralizada(oc, p)) for p in ("2025-12", "2026-02", "2026-03")}
        self.assertEqual(limites, {"2025-12": ("2025-11-29", "2025-12-28"), "2026-02": ("2026-01-29", "2026-02-28"),
                                   "2026-03": ("2026-03-01", "2026-03-28")})
