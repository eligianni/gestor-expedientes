"""Escritor .xlsx mínimo (zipfile + XML a mano): una o más hojas, título, encabezados en negrita y montos con formato."""
import io
import re
import zipfile
from datetime import date
from xml.sax.saxutils import escape

TIPO_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
%s<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

_WORKBOOK = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets>%s</sheets>
</workbook>"""

_WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
%s<Relationship Id="rIdEstilos" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

# Estilos (los índices 0, 1 y 2 no cambian: los usan otros módulos y las pruebas):
# 0 normal · 1 encabezado (negrita blanca sobre azul, con borde) · 2 monto #,##0.00 · 3 título · 4 dato con borde ·
# 5 monto sin separador de miles (0.00, como se tipea en SAP) · 6 rótulo TOTAL · 7 total #,##0.00 · 8 total 0.00.
_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>
<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font>\
<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>\
<font><b/><sz val="14"/><color rgb="FF1F4E8C"/><name val="Calibri"/></font></fonts>
<fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E8C"/><bgColor indexed="64"/></patternFill></fill>\
<fill><patternFill patternType="solid"><fgColor rgb="FFEBF2FB"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>\
<border><left style="thin"><color rgb="FFB9CDE8"/></left><right style="thin"><color rgb="FFB9CDE8"/></right>\
<top style="thin"><color rgb="FFB9CDE8"/></top><bottom style="thin"><color rgb="FFB9CDE8"/></bottom><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="9">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">\
<alignment horizontal="center" vertical="center" wrapText="1"/></xf>
<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">\
<alignment vertical="center"/></xf>
<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
<xf numFmtId="2" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1">\
<alignment vertical="center"/></xf>
<xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>
<xf numFmtId="164" fontId="1" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"/>
<xf numFmtId="2" fontId="1" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"/>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""
ENCABEZADO, MONTO, TITULO, DATO, MONTO_SAP, TOTAL_ROTULO, TOTAL_MONTO, TOTAL_MONTO_SAP = 1, 2, 3, 4, 5, 6, 7, 8

_RE_NOMBRE_HOJA = re.compile(r"[\[\]:*?/\\]")
# Caracteres de control que XML 1.0 no admite.
_RE_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def letra_columna(numero):
    """1 → "A", 28 → "AB"."""
    letras = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        letras = chr(ord("A") + resto) + letras
    return letras


def valor_monto(centavos):
    """Centavos int → texto numérico para la celda: 122499000 → "1224990.00"."""
    centavos = int(centavos)
    signo = "-" if centavos < 0 else ""
    pesos, cc = divmod(abs(centavos), 100)
    return "%s%d.%02d" % (signo, pesos, cc)


def titulo_con_fecha(titulo, hoy=None):
    hoy = hoy or date.today()
    return "%s — Emitido el %s" % (titulo, hoy.strftime("%d/%m/%Y"))


def _texto_xml(valor):
    return escape(_RE_CONTROL.sub("", str(valor)))


def _celda(referencia, valor, moneda=False, estilo=0, estilo_monto=MONTO):
    if valor is None or valor == "":
        return '<c r="%s" s="%d"/>' % (referencia, estilo) if estilo else ""
    if moneda and isinstance(valor, int) and not isinstance(valor, bool):
        return '<c r="%s" s="%d"><v>%s</v></c>' % (referencia, estilo_monto, valor_monto(valor))
    if isinstance(valor, int) and not isinstance(valor, bool):
        return '<c r="%s"%s><v>%d</v></c>' % (referencia, ' s="%d"' % estilo if estilo else "", valor)
    texto = _texto_xml(valor)
    espacio = ' xml:space="preserve"' if texto != texto.strip() or "  " in texto else ""
    return '<c r="%s" t="inlineStr"%s><is><t%s>%s</t></is></c>' % (
        referencia, ' s="%d"' % estilo if estilo else "", espacio, texto)


def _largo(valor, moneda):
    if moneda and isinstance(valor, int) and not isinstance(valor, bool):
        return len("{:,}".format(abs(valor) // 100)) + 4
    return max((len(linea) for linea in str("" if valor is None else valor).split("\n")), default=0)


def hoja_xml(titulo, encabezados, filas, columnas_moneda=(), totales=(), sin_miles=()):
    """XML de la hoja como tabla: fila 1 título, fila 2 encabezados (azul, con filtro y fija al bajar), después los datos
    con borde. `totales`: columnas de montos que llevan su suma en una fila TOTAL al final; `sin_miles`: montos con
    formato 0.00 (como se tipean en SAP) en lugar de #,##0.00."""
    moneda, sumar, sap = set(columnas_moneda), set(totales), set(sin_miles)
    columnas = len(encabezados)
    partes = ['<row r="1" ht="24" customHeight="1">%s</row>' % _celda("A1", titulo, estilo=TITULO)]
    partes.append('<row r="2" ht="32" customHeight="1">%s</row>' % "".join(
        _celda("%s2" % letra_columna(i), e, estilo=ENCABEZADO) for i, e in enumerate(encabezados, start=1)))
    anchos = [len(str(e or "")) for e in encabezados]
    n = 2
    for n, fila in enumerate(filas, start=3):
        celdas = []
        for i in range(1, max(columnas, len(fila)) + 1):
            valor = fila[i - 1] if i <= len(fila) else None
            nombre = encabezados[i - 1] if i <= columnas else None
            es_moneda = nombre in moneda
            celdas.append(_celda("%s%d" % (letra_columna(i), n), valor, moneda=es_moneda,
                                 estilo=DATO if i <= columnas else 0, estilo_monto=MONTO_SAP if nombre in sap else MONTO))
            if i <= columnas:
                anchos[i - 1] = max(anchos[i - 1], _largo(valor, es_moneda))
        partes.append('<row r="%d">%s</row>' % (n, "".join(celdas)))
    ultima_dato = n
    if sumar and filas:
        n += 1
        celdas = []
        for i, nombre in enumerate(encabezados, start=1):
            ref = "%s%d" % (letra_columna(i), n)
            if nombre in sumar:
                suma = sum(f[i - 1] for f in filas if i <= len(f) and isinstance(f[i - 1], int) and not isinstance(f[i - 1], bool))
                rango = "%s3:%s%d" % (letra_columna(i), letra_columna(i), ultima_dato)
                celdas.append('<c r="%s" s="%d"><f>SUM(%s)</f><v>%s</v></c>' % (
                    ref, TOTAL_MONTO_SAP if nombre in sap else TOTAL_MONTO, rango, valor_monto(suma)))
                anchos[i - 1] = max(anchos[i - 1], _largo(suma, True))
            else:
                celdas.append(_celda(ref, "TOTAL" if i == 1 else "", estilo=TOTAL_ROTULO))
        partes.append('<row r="%d">%s</row>' % (n, "".join(celdas)))
    cols = "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i, i, max(10, min(50, ancho + 3)))
                   for i, ancho in enumerate(anchos, start=1))
    vista = ('<sheetViews><sheetView workbookViewId="0"><pane ySplit="2" topLeftCell="A3" activePane="bottomLeft" '
             'state="frozen"/></sheetView></sheetViews>')
    filtro = '<autoFilter ref="A2:%s%d"/>' % (letra_columna(columnas), ultima_dato) if columnas else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
            + vista + ("<cols>%s</cols>" % cols if cols else "")
            + "<sheetData>%s</sheetData>" % "".join(partes) + filtro
            # Al imprimir: apaisada y con todas las columnas en el ancho de la hoja.
            + '<pageMargins left="0.4" right="0.4" top="0.5" bottom="0.5" header="0.3" footer="0.3"/>'
            '<pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>'
            "</worksheet>")


def contenido_xlsx(nombre_hoja, titulo, encabezados, filas, columnas_moneda=()):
    """Bytes del .xlsx de una hoja."""
    return contenido_xlsx_hojas([(nombre_hoja, titulo, encabezados, filas, columnas_moneda)])


def _nombre_hoja(nombre, usados):
    base = _RE_NOMBRE_HOJA.sub(" ", nombre or "Hoja").strip()[:31] or "Hoja"
    nombre, n = base, 2
    while nombre.lower() in usados:
        nombre = "%s %d" % (base[:28], n)
        n += 1
    usados.add(nombre.lower())
    return nombre


def contenido_xlsx_hojas(hojas):
    """Bytes del .xlsx con varias hojas (solapas): cada una (nombre, titulo, encabezados, filas, columnas_moneda) y,
    opcional, un sexto elemento con las opciones de `hoja_xml` ({"totales": [...], "sin_miles": [...]})."""
    usados = set()
    nombres = [_nombre_hoja(h[0], usados) for h in hojas]
    tipos = "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                    'spreadsheetml.worksheet+xml"/>\n' % i for i in range(1, len(hojas) + 1))
    hojas_libro = "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(n, {'"': "&quot;"}), i, i)
                          for i, n in enumerate(nombres, start=1))
    relaciones = "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                         'worksheet" Target="worksheets/sheet%d.xml"/>\n' % (i, i) for i in range(1, len(hojas) + 1))
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES % tipos)
        zf.writestr("_rels/.rels", _RELS)
        zf.writestr("xl/workbook.xml", _WORKBOOK % hojas_libro)
        zf.writestr("xl/_rels/workbook.xml.rels", _WORKBOOK_RELS % relaciones)
        zf.writestr("xl/styles.xml", _STYLES)
        for i, hoja in enumerate(hojas, start=1):
            _, titulo, encabezados, filas, moneda = hoja[:5]
            opciones = hoja[5] if len(hoja) > 5 else {}
            zf.writestr("xl/worksheets/sheet%d.xml" % i, hoja_xml(titulo, list(encabezados), filas, moneda, **opciones))
    return salida.getvalue()


def escribir_xlsx(destino, nombre_hoja, titulo, encabezados, filas, columnas_moneda=()):
    """Escribe el .xlsx en `destino` (ruta o archivo binario abierto) y devuelve los bytes escritos."""
    contenido = contenido_xlsx(nombre_hoja, titulo, encabezados, filas, columnas_moneda)
    if hasattr(destino, "write"):
        destino.write(contenido)
    else:
        with open(destino, "wb") as archivo:
            archivo.write(contenido)
    return contenido
