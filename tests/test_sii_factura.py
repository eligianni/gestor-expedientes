"""Tabla sii_factura y su registro/lectura/vínculo (negocio). Datos sintéticos, sin portal."""
from gestor import db, negocio
from tests import ayudas


def _factura(cod="ABC1", estado="aprobada", **extra):
    base = {
        "cod_tramite": cod, "cuit": "30111111117", "sap": "12345", "razon_social": "PROVEEDOR UNO S.A.",
        "periodo": "2026-09", "punto_venta": "0014", "nro_comprobante": "00026587", "ugl": "NIVEL CENTRAL",
        "fecha_emision": "2026-09-10", "monto_centavos": 71040050, "tipo_servicio": "PROVEEDORES VARIOS",
        "estado": estado, "estado_texto": estado.upper(), "contabilizada": estado == "registrada_sap",
        "id_tramite": 3,
    }
    base.update(extra)
    return base


class PruebaRegistro(ayudas.CasoConEntorno):

    def setUp(self):
        super().setUp()
        self.ruta = self.entorno.ruta_base
        db.inicializar(self.ruta, self.entorno.config["parametros_iniciales"])
        self.con = db.conectar(self.ruta)
        self.addCleanup(self.con.close)

    def test_tabla_en_el_esquema(self):
        self.assertIn("sii_factura", db.TABLAS_SEGUIMIENTO)
        self.assertIn("sii_factura", db.COLUMNAS)
        self.assertIn("cod_tramite", db.COLUMNAS["sii_factura"])

    def test_alta_y_listado(self):
        resumen = negocio.registrar_facturas_sii(self.con, [_factura("ABC1"), _factura("DEF2", estado="registrada_sap")])
        self.assertEqual(resumen, {"nuevas": 2, "actualizadas": 0})
        facturas = negocio.listar_sii_facturas(self.con)
        self.assertEqual(len(facturas), 2)
        self.assertEqual({f["cod_tramite"] for f in facturas}, {"ABC1", "DEF2"})

    def test_monto_entero_sin_float(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1")])
        fila = negocio.listar_sii_facturas(self.con)[0]
        self.assertEqual(fila["monto_centavos"], 71040050)
        self.assertIsInstance(fila["monto_centavos"], int)

    def test_contabilizada_como_entero(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1", estado="registrada_sap")])
        self.assertEqual(negocio.listar_sii_facturas(self.con)[0]["contabilizada"], 1)

    def test_reregistrar_actualiza_sin_duplicar(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1", estado="pendiente_validacion")])
        resumen = negocio.registrar_facturas_sii(self.con, [_factura("ABC1", estado="aprobada")])
        self.assertEqual(resumen, {"nuevas": 0, "actualizadas": 1})
        facturas = negocio.listar_sii_facturas(self.con)
        self.assertEqual(len(facturas), 1)
        self.assertEqual(facturas[0]["estado"], "aprobada")
        self.assertEqual(facturas[0]["version"], 2)

    def test_detalle_enriquece_sin_pisar(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1")])
        # El detalle trae campos que el listado no tiene; no manda periodo ni monto.
        negocio.registrar_facturas_sii(self.con, [{
            "cod_tramite": "ABC1", "orden_compra": "4500595491", "cae": "86372402074701",
            "fecha_ingreso_sii": "2026-10-14", "area_receptora": "HOSPITAL DEL BICENTENARIO ITUZAINGO",
        }])
        fila = negocio.listar_sii_facturas(self.con)[0]
        self.assertEqual(fila["orden_compra"], "4500595491")
        self.assertEqual(fila["cae"], "86372402074701")
        self.assertEqual(fila["fecha_ingreso_sii"], "2026-10-14")
        self.assertEqual(fila["periodo"], "2026-09")       # lo del listado se conserva
        self.assertEqual(fila["monto_centavos"], 71040050)

    def test_registro_deja_evento(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1")])
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1", estado="rechazada")])
        acciones = [f[0] for f in self.con.execute(
            "SELECT accion FROM evento WHERE tabla = 'sii_factura' ORDER BY id")]
        self.assertEqual(acciones, ["ALTA", "IMPORTACION"])

    def test_filtro_por_estado(self):
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1", estado="aprobada"),
                                                  _factura("DEF2", estado="rechazada")])
        rechazadas = negocio.listar_sii_facturas(self.con, estado="rechazada")
        self.assertEqual([f["cod_tramite"] for f in rechazadas], ["DEF2"])


class PruebaVinculo(ayudas.CasoConEntorno):

    def setUp(self):
        super().setUp()
        self.ruta = self.entorno.ruta_base
        db.inicializar(self.ruta, self.entorno.config["parametros_iniciales"])
        self.con = db.conectar(self.ruta)
        self.addCleanup(self.con.close)
        negocio.registrar_facturas_sii(self.con, [_factura("ABC1")])

    def test_encuentra_por_cuit_y_factura(self):
        fila = negocio.buscar_sii_factura(self.con, "30-11111111-7", "0014-00026587")
        self.assertIsNotNone(fila)
        self.assertEqual(fila["cod_tramite"], "ABC1")

    def test_mismo_numero_distinto_formato(self):
        self.assertIsNotNone(negocio.buscar_sii_factura(self.con, "30111111117", "0014 - 00026587"))

    def test_no_coincide_otro_numero(self):
        self.assertIsNone(negocio.buscar_sii_factura(self.con, "30111111117", "0014-00099999"))

    def test_no_coincide_otro_cuit(self):
        self.assertIsNone(negocio.buscar_sii_factura(self.con, "30999999993", "0014-00026587"))

    def test_sin_datos_devuelve_none(self):
        self.assertIsNone(negocio.buscar_sii_factura(self.con, "", "0014-00026587"))
        self.assertIsNone(negocio.buscar_sii_factura(self.con, "30111111117", ""))


if __name__ == "__main__":
    import unittest
    unittest.main()
