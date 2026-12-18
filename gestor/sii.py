"""Lector de las páginas del SII de PAMI (Autorización de Comprobantes Electrónicos).

Convierte el HTML del **listado** de facturas (`listarFacturas.php`) y de la
página de **detalle** (`detalleFacturas.php`) en datos normalizados. Es puro,
como `oc_pdf` y `factura_pdf`: solo biblioteca estándar y `util`, sin tocar la
base, archivos ni la red. La descarga y el ingreso al portal viven aparte.

Las páginas del SII vienen en Windows-1252; quien descarga decodifica a `str`
antes de llamar acá. Las funciones son tolerantes: ante un campo roto devuelven
None en vez de cortar la lectura del día.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from gestor import util

# Estado del trámite en el SII → clave estable (se compara sin tildes ni mayúsculas).
_ESTADOS = {
    "aprobada": "aprobada",
    "rechazado": "rechazada",
    "rechazada": "rechazada",
    "registrada en sap": "registrada_sap",
    "no autorizado afip": "no_autorizada_afip",
    "no autorizada afip": "no_autorizada_afip",
    "pendiente autorizacion afip": "pendiente_afip",
    "pendiente de autorizacion afip": "pendiente_afip",
    "pendiente autorizacion inssjp": "pendiente_inssjp",
    "pendiente de autorizacion inssjp": "pendiente_inssjp",
    "pendiente de validacion": "pendiente_validacion",
    "pendiente validacion": "pendiente_validacion",
}

_RE_ID_TRAMITE = re.compile(r"id_tramite=(\d+)")
_RE_CAE = re.compile(r"CAE\s+(\d{6,})")


class _LectorTabla(HTMLParser):
    """Junta las filas de una tabla como celdas con su texto, su enlace y si traen imagen.

    Con `tbody_id` solo mira ese `<tbody>` (el listado); sin él junta todas las
    filas (el detalle se filtra después por las etiquetas)."""

    def __init__(self, tbody_id=None):
        super().__init__(convert_charrefs=True)
        self._tbody_id = tbody_id
        self._dentro = tbody_id is None
        self._fila = None
        self._celda = None
        self.filas = []

    def handle_starttag(self, tag, attrs):
        atributos = dict(attrs)
        if tag == "tbody" and self._tbody_id is not None and atributos.get("id") == self._tbody_id:
            self._dentro = True
        elif tag == "tr" and self._dentro:
            self._fila = []
        elif tag in ("td", "th") and self._fila is not None:
            self._celda = {"texto": [], "href": None, "img": False, "th": tag == "th"}
        elif self._celda is not None:
            if tag == "a" and atributos.get("href"):
                self._celda["href"] = atributos["href"]
            elif tag == "img":
                self._celda["img"] = True

    def handle_data(self, data):
        if self._celda is not None:
            self._celda["texto"].append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._celda is not None:
            self._celda["texto"] = " ".join("".join(self._celda["texto"]).split())
            self._fila.append(self._celda)
            self._celda = None
        elif tag == "tr" and self._fila is not None:
            self.filas.append(self._fila)
            self._fila = None
        elif tag == "tbody" and self._tbody_id is not None:
            self._dentro = False


# --- Normalizadores tolerantes ---------------------------------------------

def _solo_digitos(texto):
    return re.sub(r"\D", "", texto or "")


def _periodo(texto):
    """"201308" o "2026-09" → "2013-08" / "2026-09"; otro → None."""
    digitos = _solo_digitos(texto)
    if len(digitos) == 6:
        return "%s-%s" % (digitos[:4], digitos[4:])
    return None


def _fecha(texto):
    if not texto:
        return None
    try:
        return util.iso(util.fecha_desde_texto(texto))
    except (ValueError, TypeError):
        return None


def _centavos(texto):
    if not texto:
        return None
    try:
        return util.a_centavos(texto)
    except (ValueError, TypeError):
        return None


def _estado(texto):
    clave = util.clave_encabezado(texto)
    return _ESTADOS.get(clave, clave)


def _id_tramite(href):
    m = _RE_ID_TRAMITE.search(href or "")
    return int(m.group(1)) if m is not None else None


# --- Listado ----------------------------------------------------------------

def leer_listado(html):
    """HTML de `listarFacturas.php` → lista de facturas (una por fila del listado)."""
    lector = _LectorTabla("BodyListado")
    lector.feed(html or "")
    facturas = []
    for fila in lector.filas:
        if len(fila) < 14:
            continue
        facturas.append(_factura_de_fila(fila))
    return facturas


def _factura_de_fila(celdas):
    return {
        "cod_tramite": celdas[0]["texto"],
        "cuit": _solo_digitos(celdas[1]["texto"]),
        "sap": celdas[2]["texto"],
        "razon_social": celdas[3]["texto"],
        "periodo": _periodo(celdas[4]["texto"]),
        "punto_venta": celdas[5]["texto"],
        "nro_comprobante": celdas[6]["texto"],
        "ugl": celdas[7]["texto"],
        "fecha_emision": _fecha(celdas[8]["texto"]),
        "monto_centavos": _centavos(celdas[9]["texto"]),
        "tipo_servicio": celdas[10]["texto"],
        "estado": _estado(celdas[11]["texto"]),
        "estado_texto": celdas[11]["texto"],
        "contabilizada": celdas[12]["img"],
        "id_tramite": _id_tramite(celdas[13]["href"]),
    }


# --- Detalle ----------------------------------------------------------------

def leer_detalle(html):
    """HTML de `detalleFacturas.php` → datos de la factura (CAE, OC, fecha de ingreso al SII, etc.)."""
    html = html or ""
    lector = _LectorTabla()
    lector.feed(html)
    etiquetas = {}
    for fila in lector.filas:
        if len(fila) == 2 and fila[0]["th"] and fila[0]["texto"].endswith(":"):
            clave = util.clave_encabezado(fila[0]["texto"].rstrip(":"))
            etiquetas[clave] = fila[1]

    def texto(clave):
        celda = etiquetas.get(clave)
        return celda["texto"] if celda is not None else ""

    cae = _RE_CAE.search(html)
    return {
        "cae": cae.group(1) if cae is not None else "",
        "tipo_comprobante": texto("tipo de comprobante"),
        "nro_comprobante": texto("nro de comprobante"),
        "monto_centavos": _centavos(texto("monto facturado")),
        "fecha_emision": _fecha(texto("fecha de emision")),
        "razon_social": texto("razon social"),
        "cuit": _solo_digitos(texto("cuit")),
        "factura_pdf_url": (etiquetas.get("visualizar factura") or {}).get("href"),
        "ugl": texto("ugl"),
        "area_receptora": texto("area receptora"),
        "tipo_servicio": texto("tipo de servicio"),
        "orden_compra": _solo_digitos(texto("orden de compra")),
        "fecha_ingreso_sii": _fecha(texto("fecha de ingreso al sii")),
        "sap": texto("sap proveedor"),
        "periodo": _periodo(texto("periodo facturado")),
        "estado": _estado(texto("estado")),
        "estado_texto": texto("estado"),
    }
