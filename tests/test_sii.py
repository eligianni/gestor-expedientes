"""Parser de las páginas del SII (gestor.sii). HTML sintético: ningún dato real del portal."""
import unittest

from gestor import sii

# Listado mínimo con las 14 columnas reales y tres estados distintos.
LISTADO = """
<table><thead id="HeadListado"><tr><td class="HeaderTD">Cod. Tramite</td></tr></thead>
<tbody id="BodyListado">
  <tr>
    <td>ABC1</td><td>30-11111111-7</td><td>12345</td><td>PROVEEDOR UNO S.A.</td>
    <td>202609</td><td>0014</td><td>00026587</td><td>NIVEL CENTRAL</td>
    <td>10/09/2026</td><td>710400.50</td><td>PROVEEDORES VARIOS</td><td>REGISTRADA EN SAP</td>
    <td><a><img src="accept.png" alt="Contabilizada"></a></td>
    <td><a href="http://sii.pami.ar/pami_nc/ACE/detalleFacturas.php?id_tramite=3"><img src="zoom.png"></a></td>
  </tr>
  <tr class="odd">
    <td>DEF2</td><td>30-22222222-3</td><td>67890</td><td>PROVEEDOR DOS S.R.L.</td>
    <td>202610</td><td>0002</td><td>00000123</td><td>NIVEL CENTRAL</td>
    <td>04/10/2026</td><td>15000.00</td><td>Todos los tipos de servicio</td><td>APROBADA</td>
    <td></td>
    <td><a href="detalleFacturas.php?id_tramite=18"><img src="zoom.png"></a></td>
  </tr>
  <tr>
    <td>GHI3</td><td>30-33333333-9</td><td>55555</td><td>PROVEEDOR TRES</td>
    <td>202610</td><td>0003</td><td>00000777</td><td>NIVEL CENTRAL</td>
    <td>05/10/2026</td><td>2500.75</td><td>PROVEEDORES VARIOS</td><td>RECHAZADO</td>
    <td></td>
    <td><a href="detalleFacturas.php?id_tramite=99"><img src="zoom.png"></a></td>
  </tr>
</tbody></table>
"""

DETALLE = """
<div id="titulo-pag">Datos de la Factura Electronica CAE 86372402074701</div>
<table>
  <tr><td colspan="2" class="HeaderTD"><b>Datos de la Factura</b></td></tr>
  <tr><th class="FormLabelTD">Tipo de Comprobante:</th><td class="FormInputTD">FACTURA B</td></tr>
  <tr><th class="FormLabelTD">Nro. de Comprobante:</th><td class="FormInputTD">0014 - 00026587</td></tr>
  <tr><th class="FormLabelTD">Monto Facturado:</th><td class="FormInputTD">$ 710400</td></tr>
  <tr><th class="FormLabelTD">Fecha de Emision:</th><td class="FormInputTD">10/09/2026</td></tr>
  <tr><th class="FormLabelTD">Razon Social:</th><td class="FormInputTD">PROVEEDOR UNO S.A.</td></tr>
  <tr><th class="FormLabelTD">CUIT:</th><td class="FormInputTD">30-11111111-7</td></tr>
  <tr><th class="FormLabelTD">Visualizar Factura:</th><td class="FormInputTD"><a href="http://sii.pami.ar/pami_nc/ACE/files/x.pdf" target="_blank">x.pdf</a></td></tr>
  <tr><th class="FormLabelTD">UGL:</th><td class="FormInputTD">00 - NIVEL CENTRAL</td></tr>
  <tr><th class="FormLabelTD">Area Receptora:</th><td class="FormInputTD">GESP - MESA DE ENTRADAS Y SALIDAS - HOSPITAL DEL BICENTENARIO ITUZAINGO</td></tr>
  <tr><th class="FormLabelTD">Tipo de Servicio:</th><td class="FormInputTD">PROVEEDORES VARIOS</td></tr>
  <tr><th class="FormLabelTD">Orden de Compra:</th><td class="FormInputTD">4500595491</td></tr>
  <tr><th class="FormLabelTD">Fecha de Ingreso al SII:</th><td class="FormInputTD">14/10/2026</td></tr>
  <tr><th class="FormLabelTD">SAP Proveedor:</th><td class="FormInputTD">78807</td></tr>
  <tr><th class="FormLabelTD">Periodo Facturado:</th><td class="FormInputTD">2026-09</td></tr>
  <tr><th class="FormLabelTD">Estado:</th><td class="FormInputTD">APROBADA</td></tr>
</table>
"""


class PruebaListado(unittest.TestCase):
    def setUp(self):
        self.facturas = sii.leer_listado(LISTADO)

    def test_lee_las_tres_filas(self):
        self.assertEqual(len(self.facturas), 3)

    def test_campos_de_la_primera(self):
        f = self.facturas[0]
        self.assertEqual(f["cod_tramite"], "ABC1")
        self.assertEqual(f["cuit"], "30111111117")
        self.assertEqual(f["sap"], "12345")
        self.assertEqual(f["razon_social"], "PROVEEDOR UNO S.A.")
        self.assertEqual(f["periodo"], "2026-09")
        self.assertEqual(f["punto_venta"], "0014")
        self.assertEqual(f["nro_comprobante"], "00026587")
        self.assertEqual(f["fecha_emision"], "2026-09-10")
        self.assertEqual(f["tipo_servicio"], "PROVEEDORES VARIOS")
        self.assertEqual(f["id_tramite"], 3)

    def test_monto_en_centavos_sin_float(self):
        self.assertEqual(self.facturas[0]["monto_centavos"], 71040050)
        self.assertEqual(self.facturas[1]["monto_centavos"], 1500000)
        self.assertEqual(self.facturas[2]["monto_centavos"], 250075)

    def test_estados_normalizados(self):
        self.assertEqual(self.facturas[0]["estado"], "registrada_sap")
        self.assertEqual(self.facturas[1]["estado"], "aprobada")
        self.assertEqual(self.facturas[2]["estado"], "rechazada")

    def test_contabilizada_por_la_imagen(self):
        self.assertTrue(self.facturas[0]["contabilizada"])
        self.assertFalse(self.facturas[1]["contabilizada"])

    def test_link_relativo_tambien_da_id(self):
        self.assertEqual(self.facturas[1]["id_tramite"], 18)


class PruebaDetalle(unittest.TestCase):
    def setUp(self):
        self.d = sii.leer_detalle(DETALLE)

    def test_cae_del_titulo(self):
        self.assertEqual(self.d["cae"], "86372402074701")

    def test_campos_principales(self):
        self.assertEqual(self.d["tipo_comprobante"], "FACTURA B")
        self.assertEqual(self.d["nro_comprobante"], "0014 - 00026587")
        self.assertEqual(self.d["monto_centavos"], 71040000)
        self.assertEqual(self.d["fecha_emision"], "2026-09-10")
        self.assertEqual(self.d["cuit"], "30111111117")
        self.assertEqual(self.d["orden_compra"], "4500595491")
        self.assertEqual(self.d["fecha_ingreso_sii"], "2026-10-14")
        self.assertEqual(self.d["sap"], "78807")
        self.assertEqual(self.d["periodo"], "2026-09")
        self.assertEqual(self.d["estado"], "aprobada")

    def test_area_y_pdf(self):
        self.assertIn("ITUZAINGO", self.d["area_receptora"])
        self.assertTrue(self.d["factura_pdf_url"].endswith("x.pdf"))


class PruebaTolerancia(unittest.TestCase):
    def test_html_vacio(self):
        self.assertEqual(sii.leer_listado(""), [])
        self.assertEqual(sii.leer_listado(None), [])

    def test_detalle_vacio_no_rompe(self):
        d = sii.leer_detalle("")
        self.assertEqual(d["cae"], "")
        self.assertIsNone(d["monto_centavos"])
        self.assertIsNone(d["fecha_ingreso_sii"])


if __name__ == "__main__":
    unittest.main()
