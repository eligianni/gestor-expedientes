"""Reglas de negocio sobre la base (OC, renglones; expedientes desde el paso 9).

Toda escritura va dentro de `db.transaccion`, con control de versión y evento de auditoría.
"""
import copy
import json
import re
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

from gestor import controles, db, textos, util

EFECTORES = ("HBI", "CASPH")
TIPOS_OC = ("SERVICIO", "BIEN", "PROVISION")
ARTICULOS = ("al", "a la", "a los", "a las")

CAMPOS_EDITABLES_OC = (
    "objeto", "objeto_articulo", "concepto_corto", "dia_inicio_periodo", "comodato", "centralizada",
    "tipo", "ca", "expediente_contratacion", "gde_pdf_oc", "leyenda_cv", "extras_cv", "doc_requerida_central",
    "vig_desde", "vig_hasta", "prorroga", "excluida", "motivo_exclusion",
)
CAMPOS_EDITABLES_RENGLON = (
    "desglose_cantidad", "desglose_unidad", "desglose_precio_centavos", "consumo_previo",
    "es_correctivo", "revisar_desglose", "revisar_importe",
)
# Campos que se cargan al dar de alta una OC manual (además de los editables).
CAMPOS_ALTA_OC = ("numero", "efector", "sap", "razon_social", "fecha_oc", "renglones")
CAMPOS_ALTA_RENGLON = (
    "pos", "codigo", "descripcion", "cantidad", "unidad", "precio_centavos", "importe_centavos", "partida",
) + CAMPOS_EDITABLES_RENGLON

_JSON_OC = ("campos_manuales", "extras_cv", "doc_requerida_central")
_JSON_RENGLON = ("campos_manuales", "crudo")


class ErrorValidacion(Exception):
    """Dato inválido (HTTP 400). El mensaje se muestra tal cual a la usuaria."""


class ErrorNegocio(Exception):
    """Regla de negocio que impide la operación (HTTP 422)."""


class NoEncontrado(Exception):
    """El registro pedido no existe (HTTP 404)."""


# --- Validación de valores -------------------------------------------------

def _texto(valor, nombre):
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise ErrorValidacion("El campo %s debe ser texto." % nombre)
    return valor.strip()


def _bandera(valor, nombre):
    if isinstance(valor, (bool, int)) and valor in (0, 1):
        return 1 if valor else 0
    raise ErrorValidacion("El campo %s debe ser 0 o 1." % nombre)


def _entero(valor, nombre, minimo=None):
    if isinstance(valor, bool):
        raise ErrorValidacion("El campo %s debe ser un número entero." % nombre)
    try:
        numero = int(str(valor).strip()) if not isinstance(valor, int) else valor
    except ValueError:
        raise ErrorValidacion("El campo %s debe ser un número entero." % nombre) from None
    if minimo is not None and numero < minimo:
        raise ErrorValidacion("El campo %s no puede ser menor que %d." % (nombre, minimo))
    return numero


def _decimal_texto(valor, nombre, permitir_vacio=False):
    """Cantidad → texto de Decimal (sin float). Acepta "3.600,5", "3600.5", 3600."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        if permitir_vacio:
            return None
        raise ErrorValidacion("Falta el campo %s." % nombre)
    if isinstance(valor, float):
        valor = repr(valor)
    try:
        numero = util.a_decimal(valor, decimales=None)
    except (TypeError, ValueError, InvalidOperation):
        raise ErrorValidacion("El campo %s debe ser un número." % nombre) from None
    if numero < 0:
        raise ErrorValidacion("El campo %s no puede ser negativo." % nombre)
    texto = format(numero, "f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto or "0"


def _fecha(valor, nombre, permitir_vacio=True):
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        if permitir_vacio:
            return None
        raise ErrorValidacion("Falta la fecha %s." % nombre)
    try:
        return util.iso(util.fecha_desde_texto(valor))
    except (ValueError, TypeError):
        raise ErrorValidacion("La fecha %s no es válida (usá dd/mm/aaaa)." % nombre) from None


def _gde(valor, nombre):
    texto = _texto(valor, nombre)
    if not texto:
        return ""
    normalizado = util.normalizar_gde(texto)
    if not util.validar_gde(normalizado):
        raise ErrorValidacion("El número GDE %s no es válido: %s" % (nombre, texto))
    return normalizado


def _validar_campo_oc(campo, valor):
    if campo == "dia_inicio_periodo":
        try:
            dia = _entero(valor, "día de inicio del período")
        except ErrorValidacion:
            raise ErrorValidacion("El día de inicio del período debe estar entre 1 y 28.") from None
        if not 1 <= dia <= 28:
            raise ErrorValidacion("El día de inicio del período debe estar entre 1 y 28.")
        return dia
    if campo == "objeto_articulo":
        if valor not in ARTICULOS:
            raise ErrorValidacion("El artículo del objeto debe ser «al», «a la», «a los» o «a las».")
        return valor
    if campo == "tipo":
        if valor not in TIPOS_OC:
            raise ErrorValidacion("El tipo de OC debe ser SERVICIO, BIEN o PROVISION.")
        return valor
    if campo in ("comodato", "centralizada", "excluida"):
        return _bandera(valor, campo)
    if campo in ("expediente_contratacion", "gde_pdf_oc"):
        return _gde(valor, "de expediente" if campo == "expediente_contratacion" else "del PDF de la OC")
    if campo in ("vig_desde", "vig_hasta", "prorroga"):
        return _fecha(valor, {"vig_desde": "de inicio de vigencia", "vig_hasta": "de fin de vigencia",
                              "prorroga": "de prórroga"}[campo])
    if campo == "extras_cv":
        if not isinstance(valor, dict):
            raise ErrorValidacion("Los datos extra del CV deben ser pares nombre → valor.")
        return valor
    if campo == "doc_requerida_central":
        if not isinstance(valor, list) or not all(isinstance(v, str) for v in valor):
            raise ErrorValidacion("La documentación requerida debe ser una lista de textos.")
        return [v.strip() for v in valor if v.strip()]
    return _texto(valor, campo)


def _validar_campo_renglon(campo, valor):
    if campo == "desglose_cantidad":
        texto = _decimal_texto(valor, "cantidad del desglose", permitir_vacio=True)
        if texto is not None and Decimal(texto) == 0:
            raise ErrorValidacion("La cantidad del desglose debe ser mayor que 0.")
        return texto
    if campo == "desglose_unidad":
        texto = _texto(valor, "unidad del desglose").upper()
        return texto or None
    if campo == "desglose_precio_centavos":
        if valor is None or valor == "":
            return None
        return _entero(valor, "precio del desglose", minimo=0)
    if campo == "consumo_previo":
        return _decimal_texto(valor if valor not in (None, "") else "0", "consumo previo")
    if campo in ("es_correctivo", "revisar_desglose", "revisar_importe"):
        return _bandera(valor, campo)
    raise ErrorValidacion("El campo %s no se puede editar." % campo)


def _validar_cambios(cambios, editables, validar):
    if not isinstance(cambios, dict) or not cambios:
        raise ErrorValidacion("No hay cambios para guardar.")
    desconocidos = [c for c in cambios if c not in editables]
    if desconocidos:
        raise ErrorValidacion("No se puede editar: %s." % ", ".join(sorted(desconocidos)))
    return {campo: validar(campo, valor) for campo, valor in cambios.items()}


def _version(version):
    if isinstance(version, bool) or not isinstance(version, int):
        raise ErrorValidacion("Falta la versión del registro.")
    return version


# --- Lectura ---------------------------------------------------------------

def _decodificar(fila, columnas_json):
    if fila is None:
        return None
    for columna in columnas_json:
        if columna in fila and isinstance(fila[columna], str):
            try:
                fila[columna] = json.loads(fila[columna])
            except ValueError:
                pass
    return fila


def _leer_oc(con, numero):
    oc = db.leer_fila(con, "oc", {"numero": str(numero)})
    if oc is None:
        raise NoEncontrado("No existe la OC %s." % numero)
    return oc


def listar_oc(con, efector=None, texto="", incluir_excluidas=False, area=None):
    """OC con su proveedor, filtradas por efector, texto (sin tildes ni mayúsculas), exclusión y área a cargo
    (`area`: nombre del área o «Sin área»)."""
    sql = (
        "SELECT oc.numero, oc.efector, oc.sap, p.razon_social, oc.objeto, oc.tipo, oc.comodato, oc.centralizada, "
        "oc.vig_desde, oc.vig_hasta, oc.excluida, oc.origen, oc.cerrada_sap, oc.version, oc.concepto_corto, "
        "(SELECT COUNT(*) FROM renglon r WHERE r.oc = oc.numero) AS renglones, "
        "(SELECT COALESCE(SUM(r.importe_centavos), 0) FROM renglon r WHERE r.oc = oc.numero) AS importe_centavos "
        "FROM oc JOIN proveedor p ON p.sap = oc.sap"
    )
    condiciones, parametros = [], []
    if efector in EFECTORES:
        # Las centralizadas se validan por efector: aparecen en la lista de cada uno que las valida (se filtra abajo).
        condiciones.append("(oc.efector = ? OR oc.centralizada = 1)")
        parametros.append(efector)
    if not incluir_excluidas:
        condiciones.append("oc.excluida = 0")
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    sql += " ORDER BY oc.numero DESC"
    filas = [dict(fila) for fila in con.execute(sql, parametros)]
    # Renglones de otro centro (recepciones que a veces no llevan factura del efector).
    parametros_base = db.leer_parametros(con)
    otros = {}
    for r in con.execute("SELECT r.oc, r.crudo, oc.efector FROM renglon r JOIN oc ON oc.numero = r.oc"):
        centro = centro_de_renglon({"crudo": r["crudo"]})
        if centro and centro not in CENTROS_CENTRALES and centro not in centros_propios(parametros_base, r["efector"]):
            otros[r["oc"]] = otros.get(r["oc"], 0) + 1
    repartos = {}
    for r in con.execute("SELECT r.oc, r.crudo FROM renglon r JOIN oc ON oc.numero = r.oc WHERE oc.centralizada = 1"):
        for e, c in por_efector_de({"crudo": r["crudo"]}).items():
            if _cantidad(c) > 0:
                repartos.setdefault(r["oc"], set()).add(e)
    for f in filas:
        f["efectores"] = [e for e in EFECTORES if e == f["efector"] or e in repartos.get(f["numero"], set())]
    if efector in EFECTORES:
        filas = [f for f in filas if efector in f["efectores"]]
    con_pdf = ocs_con_pdf(con)
    areas = areas_de_ocs(con)
    for f in filas:
        f["area"] = areas.get(f["numero"], "")
        f["renglones_otro_centro"] = otros.get(f["numero"], 0)
        f["pdf_cargado"] = f["numero"] in con_pdf
        f["cerrada"] = oc_cerrada(con, f)
    if area:
        filas = [f for f in filas if (f["area"] or SIN_AREA) == area]
    buscado = util.normalizar_texto(texto or "")
    if buscado:
        filas = [
            f for f in filas
            if buscado in util.normalizar_texto(" ".join(str(f[c] or "") for c in ("numero", "sap", "razon_social", "objeto")))
        ]
    return filas


# Centro físico propio de cada efector cuando la tabla config no lo tiene (CASPH no tiene `centros` cargados por defecto).
CENTROS_PROPIOS_POR_DEFECTO = {"HBI": ["1900"], "CASPH": ["1300"]}


def centros_propios(parametros, efector):
    """Centros SAP propios del efector: los de Configuración o, si no hay, los de siempre (1900 HBI, 1300 CASPH)."""
    datos = (parametros.get("efectores") or {}).get(efector) or {}
    valores = [str(c).strip() for c in datos.get("centros") or [] if str(c).strip()]
    return set(valores or CENTROS_PROPIOS_POR_DEFECTO.get(efector, []))


def centro_de_renglon(renglon):
    """Centro SAP del renglón según la fila del z_compras2 que lo trajo ("" si se cargó a mano)."""
    crudo = renglon.get("crudo")
    if isinstance(crudo, str):
        try:
            crudo = json.loads(crudo)
        except ValueError:
            crudo = {}
    for encabezado, valor in (crudo or {}).items():
        if util.clave_encabezado(encabezado) == "centro":
            return str(valor or "").strip()
    return ""


CENTROS_CENTRALES = ("0010",)  # Nivel Central: sus renglones son de una OC centralizada


def marcar_otro_centro(renglones, propios):
    """Agrega a cada renglón `centro`, `central` (1 si es del centro de Nivel Central: centralizada) y `otro_centro`
    (1 si es de otro centro que no es del efector ni de Nivel Central: se recibe y a veces no lleva factura)."""
    for r in renglones:
        r["centro"] = centro_de_renglon(r)
        r["central"] = 1 if r["centro"] in CENTROS_CENTRALES else 0
        r["otro_centro"] = 1 if r["centro"] and not r["central"] and r["centro"] not in propios else 0
    return renglones


def ficha_oc(con, numero):
    """OC + proveedor + renglones (marcados si son de otro centro) + expedientes."""
    oc = _decodificar(_leer_oc(con, numero), _JSON_OC)
    proveedor = db.leer_fila(con, "proveedor", {"sap": oc["sap"]})
    renglones = marcar_otro_centro([
        _decodificar(dict(fila), _JSON_RENGLON)
        for fila in con.execute("SELECT * FROM renglon WHERE oc = ? ORDER BY pos", (oc["numero"],))
    ], centros_propios(db.leer_parametros(con), oc["efector"]))
    for r in renglones:
        r["subrenglones"] = subrenglones_de(r)
        r["por_efector"] = por_efector_de(r)
    expedientes = [
        _resumen_expediente_oc(dict(fila))
        for fila in con.execute(
            "SELECT id, tipo, efector, periodo, estado, factura, version, datos FROM expediente WHERE oc = ? "
            "ORDER BY periodo, id",
            (oc["numero"],),
        )
    ]
    oc["efectores"] = efectores_de_oc(con, oc)
    oc["cerrada"] = oc_cerrada(con, oc)
    return {"oc": oc, "proveedor": proveedor, "renglones": renglones, "expedientes": expedientes,
            "pdf_oc": ultimo_pdf_oc(con, oc["numero"]), "area": area_de_oc(con, oc["numero"]),
            "areas_disponibles": sorted(responsables_por_area(db.leer_parametros(con)))}


def _resumen_expediente_oc(fila):
    """Fila de «Expedientes de esta OC»: importe de la factura y de dónde sale su consumo."""
    datos = _datos_de(fila)
    factura = datos.get("factura") if isinstance(datos.get("factura"), dict) else {}
    centavos = factura.get("centavos")
    fila.pop("datos", None)
    fila["importe_centavos"] = centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else None
    fila["consumo_remitos"] = bool(_cantidades_de_remitos(datos))
    manual = datos.get("consumo_manual") if isinstance(datos.get("consumo_manual"), dict) else {}
    fila["consumo_manual"] = {str(k): str(v) for k, v in manual.items()}
    central = datos.get("centralizada") if isinstance(datos.get("centralizada"), dict) else {}
    fila["numero_cv"] = central.get("numero_cv") or ""
    fila["numero_nota"] = central.get("numero_nota") or ""
    return fila


# --- Escritura -------------------------------------------------------------

def _con_manuales(actual, campos):
    manuales = json.loads(actual.get("campos_manuales") or "[]")
    for campo in campos:
        if campo not in manuales:
            manuales.append(campo)
    return sorted(manuales)


def _validar_vigencia(desde, hasta):
    if desde and hasta and hasta < desde:
        raise ErrorValidacion("El fin de la vigencia no puede ser anterior al inicio.")


def actualizar_oc(con, numero, version, cambios):
    """Edita campos manuales de la OC (quedan marcados en campos_manuales) y devuelve la ficha."""
    version = _version(version)
    validos = _validar_cambios(cambios, CAMPOS_EDITABLES_OC, _validar_campo_oc)
    with db.transaccion(con):
        actual = _leer_oc(con, numero)
        _validar_vigencia(validos.get("vig_desde", actual["vig_desde"]), validos.get("vig_hasta", actual["vig_hasta"]))
        validos["campos_manuales"] = _con_manuales(actual, [c for c in validos if c != "campos_manuales"])
        nueva = db.actualizar_con_version(con, "oc", {"numero": actual["numero"]}, version, validos)
        if nueva.get("centralizada"):
            _recalcular_periodos_centralizada(con, nueva)
    return ficha_oc(con, numero)


def _recalcular_periodos_centralizada(con, oc):
    """Ajusta las fechas de las validaciones de la OC a su regla de períodos (al cambiar el día de inicio, la vigencia
    o «períodos desde el día de inicio»). Las que quedan fuera de la vigencia no se tocan. Va dentro de la transacción."""
    for fila in con.execute("SELECT id, periodo, periodo_desde, periodo_hasta, version FROM expediente WHERE oc = ? "
                            "AND tipo = 'CENTRALIZADA' AND estado <> 'ANULADO' AND periodo IS NOT NULL AND periodo <> ''",
                            (oc["numero"],)).fetchall():
        desde, hasta = limites_centralizada(oc, fila["periodo"])
        if desde > hasta or (util.iso(desde), util.iso(hasta)) == (fila["periodo_desde"], fila["periodo_hasta"]):
            continue
        db.actualizar_con_version(con, "expediente", {"id": fila["id"]}, fila["version"],
                                  {"periodo_desde": util.iso(desde), "periodo_hasta": util.iso(hasta), "periodo_manual": 1})


def _renglon_desde_datos(numero, datos, pos_por_defecto):
    if not isinstance(datos, dict):
        raise ErrorValidacion("Cada renglón debe ser un objeto con sus datos.")
    desconocidos = [c for c in datos if c not in CAMPOS_ALTA_RENGLON]
    if desconocidos:
        raise ErrorValidacion("Campos desconocidos en el renglón: %s." % ", ".join(sorted(desconocidos)))
    pos = _entero(datos.get("pos", pos_por_defecto), "posición", minimo=1)
    descripcion = _texto(datos.get("descripcion"), "descripción")
    if not descripcion:
        raise ErrorValidacion("Falta la descripción del renglón %d." % pos)
    cantidad = _decimal_texto(datos.get("cantidad", "1"), "cantidad")
    precio = _entero(datos.get("precio_centavos", 0), "precio", minimo=0)
    if "importe_centavos" in datos and datos["importe_centavos"] not in (None, ""):
        importe = _entero(datos["importe_centavos"], "importe", minimo=0)
    else:
        importe = int((Decimal(cantidad) * precio).to_integral_value())
    fila = {
        "oc": numero,
        "pos": pos,
        "codigo": _texto(datos.get("codigo"), "código"),
        "descripcion": descripcion,
        "cantidad": cantidad,
        "unidad": _texto(datos.get("unidad"), "unidad").upper(),
        "precio_centavos": precio,
        "importe_centavos": importe,
        "partida": _texto(datos.get("partida"), "partida"),
        "sap_por_entregar": cantidad,
    }
    for campo in CAMPOS_EDITABLES_RENGLON:
        if campo in datos:
            fila[campo] = _validar_campo_renglon(campo, datos[campo])
    if fila.get("desglose_cantidad") is not None:
        fila["sap_por_entregar"] = fila["desglose_cantidad"]
    fila["campos_manuales"] = sorted(c for c in CAMPOS_EDITABLES_RENGLON if c in datos)
    return fila


def crear_oc_manual(con, datos):
    """Alta de una OC cargada a mano (origen MANUAL) con sus renglones; todos sus campos quedan como manuales."""
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos de la OC.")
    desconocidos = [c for c in datos if c not in CAMPOS_ALTA_OC + CAMPOS_EDITABLES_OC]
    if desconocidos:
        raise ErrorValidacion("Campos desconocidos: %s." % ", ".join(sorted(desconocidos)))
    numero = util.sap_sin_ceros(_texto(datos.get("numero"), "número de OC"))
    if not numero.isdigit():
        raise ErrorValidacion("El número de OC debe tener solo dígitos.")
    efector = datos.get("efector")
    if efector not in EFECTORES:
        raise ErrorValidacion("Elegí el efector (HBI o CASPH).")
    sap = util.sap_sin_ceros(_texto(datos.get("sap"), "SAP"))
    if not sap.isdigit():
        raise ErrorValidacion("El número SAP del proveedor debe tener solo dígitos.")
    razon_social = _texto(datos.get("razon_social"), "razón social")

    oc = {"numero": numero, "efector": efector, "sap": sap, "origen": "MANUAL",
          "fecha_oc": _fecha(datos.get("fecha_oc"), "de la OC")}
    for campo in CAMPOS_EDITABLES_OC:
        if campo in datos:
            oc[campo] = _validar_campo_oc(campo, datos[campo])
    _validar_vigencia(oc.get("vig_desde"), oc.get("vig_hasta"))
    oc["campos_manuales"] = sorted(c for c in CAMPOS_EDITABLES_OC + ("fecha_oc",) if c in datos)

    renglones_datos = datos.get("renglones") or []
    if not isinstance(renglones_datos, list):
        raise ErrorValidacion("Los renglones deben ser una lista.")
    renglones = [_renglon_desde_datos(numero, r, i + 1) for i, r in enumerate(renglones_datos)]
    posiciones = [r["pos"] for r in renglones]
    if len(set(posiciones)) != len(posiciones):
        raise ErrorValidacion("Hay posiciones repetidas en los renglones.")

    with db.transaccion(con):
        if db.leer_fila(con, "oc", {"numero": numero}) is not None:
            raise ErrorNegocio("La OC %s ya existe." % numero)
        if db.leer_fila(con, "proveedor", {"sap": sap}) is None:
            if not razon_social:
                raise ErrorValidacion("Falta la razón social del proveedor %s." % sap)
            db.insertar(con, "proveedor", {"sap": sap, "razon_social": razon_social})
        db.insertar(con, "oc", oc)
        for renglon in renglones:
            db.insertar(con, "renglon", renglon)
    return ficha_oc(con, numero)


def agregar_renglon(con, numero, datos):
    """Agrega un renglón a una OC cargada a mano."""
    with db.transaccion(con):
        oc = _leer_oc(con, numero)
        if oc["origen"] != "MANUAL":
            raise ErrorNegocio("Solo se pueden agregar renglones a una OC cargada a mano.")
        maximo = con.execute("SELECT COALESCE(MAX(pos), 0) FROM renglon WHERE oc = ?", (oc["numero"],)).fetchone()[0]
        renglon = _renglon_desde_datos(oc["numero"], datos, maximo + 1)
        if db.leer_fila(con, "renglon", {"oc": oc["numero"], "pos": renglon["pos"]}) is not None:
            raise ErrorNegocio("La posición %d ya existe en la OC %s." % (renglon["pos"], oc["numero"]))
        db.insertar(con, "renglon", renglon)
    return ficha_oc(con, numero)


def actualizar_renglon(con, numero, pos, version, cambios):
    """Edita desglose, consumo previo y banderas de un renglón (quedan como campos manuales)."""
    version = _version(version)
    validos = _validar_cambios(cambios, CAMPOS_EDITABLES_RENGLON, _validar_campo_renglon)
    pos = _entero(pos, "posición", minimo=1)
    with db.transaccion(con):
        oc = _leer_oc(con, numero)
        actual = db.leer_fila(con, "renglon", {"oc": oc["numero"], "pos": pos})
        if actual is None:
            raise NoEncontrado("No existe la posición %d de la OC %s." % (pos, oc["numero"]))
        desglose = [validos.get(c, actual[c]) for c in ("desglose_cantidad", "desglose_unidad", "desglose_precio_centavos")]
        if any(v is not None for v in desglose) and not all(v is not None for v in desglose):
            raise ErrorValidacion("El desglose necesita cantidad, unidad y precio (o los tres vacíos).")
        validos["campos_manuales"] = _con_manuales(actual, [c for c in validos if c != "campos_manuales"])
        db.actualizar_con_version(con, "renglon", {"oc": oc["numero"], "pos": pos}, version, validos)
    return ficha_oc(con, numero)


# --- PDF de la OC --------------------------------------------------------------
# El PDF digital de la OC (el firmado en GDE) trae bien el objeto, las cantidades y los subrenglones que el z_compras2
# muestra mal (servicios medidos en meses, renglones con subrenglones). Se lee, se compara con la base y la usuaria
# elige qué aplicar; lo aplicado queda como campo manual para que la próxima importación no lo pise.

CAMPOS_OC_PDF = ("objeto", "objeto_articulo", "ca", "expediente_contratacion", "gde_pdf_oc", "vig_desde", "vig_hasta",
                 "dia_inicio_periodo", "centralizada")
# Se resuelven solos con reglas fijas: vienen tildados aunque el dato se haya editado a mano.
CAMPOS_OC_PDF_AUTOMATICOS = ("objeto_articulo", "dia_inicio_periodo", "gde_pdf_oc", "centralizada")
# En los bienes no hay períodos: la vigencia y el día de inicio no se toman del PDF.
CAMPOS_SIN_PERIODO = ("vig_desde", "vig_hasta", "dia_inicio_periodo")
CAMPOS_RENGLON_PDF = ("codigo", "descripcion", "cantidad", "unidad", "precio_centavos", "importe_centavos",
                      "desglose_cantidad", "desglose_unidad", "desglose_precio_centavos")
ETIQUETAS_PDF = {
    "objeto": "Objeto", "objeto_articulo": "Artículo del objeto", "ca": "CA (licitación-año)",
    "expediente_contratacion": "Expediente de contratación", "gde_pdf_oc": "N° GDE del PDF de la OC",
    "vig_desde": "Vigencia desde", "vig_hasta": "Vigencia hasta", "dia_inicio_periodo": "Día de inicio del período",
    "centralizada": "Es centralizada (UOC: Nivel central)",
    "codigo": "Código", "descripcion": "Descripción",
    "cantidad": "Cantidad", "unidad": "Unidad", "precio_centavos": "Precio unitario", "importe_centavos": "Importe",
    "desglose_cantidad": "Desglose: cantidad", "desglose_unidad": "Desglose: unidad",
    "desglose_precio_centavos": "Desglose: precio",
}
FUENTE_PDF = "pdf_oc"


def _iguales(campo, a, b):
    if campo in ("cantidad", "desglose_cantidad"):
        if a in (None, "") or b in (None, ""):
            return a in (None, "") and b in (None, "")
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return False
    return (a if a != "" else None) == (b if b != "" else None)


def _propuesta_renglon(leido):
    desglose = leido.get("desglose") or {}
    return {
        "codigo": leido.get("codigo") or "",
        "descripcion": leido.get("descripcion") or "",
        "cantidad": leido.get("cantidad"),
        "unidad": leido.get("unidad") or "",
        "precio_centavos": leido.get("precio_centavos"),
        "importe_centavos": leido.get("importe_centavos"),
        "desglose_cantidad": desglose.get("cantidad"),
        "desglose_unidad": desglose.get("unidad"),
        "desglose_precio_centavos": desglose.get("precio_centavos"),
    }


_PATRON_PDF = '%"fuente": "pdf_oc"%'


def ocs_con_pdf(con):
    """Números de OC que tienen cargado su PDF."""
    numeros = set()
    for fila in con.execute("SELECT clave FROM evento WHERE tabla = 'oc' AND accion = 'IMPORTACION' AND despues LIKE ?",
                            (_PATRON_PDF,)):
        try:
            numeros.add(str(json.loads(fila["clave"]).get("numero")))
        except (ValueError, AttributeError):
            continue
    return numeros


def ultimo_pdf_oc(con, numero):
    """Última carga del PDF de la OC ({fecha, usuario, archivo}) o None."""
    fila = con.execute(
        "SELECT fecha, usuario, despues FROM evento WHERE tabla = 'oc' AND accion = 'IMPORTACION' AND clave = ? "
        "AND despues LIKE ? ORDER BY id DESC LIMIT 1",
        (json.dumps({"numero": str(numero)}, ensure_ascii=False, sort_keys=True), _PATRON_PDF),
    ).fetchone()
    if fila is None:
        return None
    try:
        despues = json.loads(fila["despues"] or "{}")
    except ValueError:
        despues = {}
    if despues.get("fuente") != FUENTE_PDF:
        return None
    return {"fecha": fila["fecha"], "usuario": fila["usuario"], "archivo": despues.get("archivo") or ""}


# --- Área a cargo de la OC ----------------------------------------------------------
# Sale del «Contacto de entrega» del PDF de la OC comparado con los responsables de cada área (parámetro compartido
# `areas_responsables`, editable en Configuración): primero por correo y, si no, por nombre. Los contactos se guardan
# en la tabla `oc_area`; el área se calcula al leer, así un cambio de responsables rige para todas las OC. Se puede
# fijar a mano (`area_manual`), y entonces manda esa.

AREAS_RESPONSABLES = {
    "Mantenimiento": [
        {"nombre": "Silvana Avena", "correo": "savena@proyectos.pami.org.ar"},
        {"nombre": "Jonathan Lara", "correo": "jolara@proyectos.pami.org.ar"},
        {"nombre": "Federico Manzán", "correo": "fmanzan@proyectos.pami.org.ar"},
        {"nombre": "Natalia Fernández", "correo": "nafernandez@proyectos.pami.org.ar"},
        {"nombre": "Nicolás García", "correo": "nmgarcia@pami.org.ar"},
    ],
}
SIN_AREA = "Sin área"


def responsables_por_area(parametros):
    """{área: [{nombre, correo}]} del parámetro `areas_responsables` (o el de siempre si no está)."""
    valor = parametros.get("areas_responsables")
    if not isinstance(valor, dict):
        valor = AREAS_RESPONSABLES
    limpio = {}
    for area, lista in valor.items():
        area = str(area or "").strip()
        if not area or area == SIN_AREA:
            continue
        limpio[area] = [
            {"nombre": str((r or {}).get("nombre") or "").strip(), "correo": str((r or {}).get("correo") or "").strip().lower()}
            for r in (lista if isinstance(lista, list) else []) if isinstance(r, dict)
        ]
    return limpio


def _palabras(nombre):
    return set(util.normalizar_texto(re.sub(r"[^\w\s]", " ", nombre or "")).split())


def area_de_contactos(parametros, contactos):
    """Área cuyo responsable figura en los contactos de entrega: primero por correo, después por nombre ("" si ninguna)."""
    areas = responsables_por_area(parametros)
    contactos = [c for c in contactos or [] if isinstance(c, dict)]
    correos = {str(c.get("correo") or "").strip().lower() for c in contactos} - {""}
    for area, responsables in areas.items():
        if any(r["correo"] and r["correo"] in correos for r in responsables):
            return area
    nombres = [_palabras(c.get("nombre")) for c in contactos]
    for area, responsables in areas.items():
        for r in responsables:
            buscado = _palabras(r["nombre"])
            if len(buscado) >= 2 and any(buscado <= n for n in nombres):
                return area
    return ""


def _info_area(parametros, fila):
    contactos = []
    if fila is not None:
        try:
            contactos = json.loads(fila["contactos"] or "[]")
        except ValueError:
            contactos = []
    manual = (fila["area_manual"] if fila is not None else "") or ""
    automatica = area_de_contactos(parametros, contactos)
    area = manual or automatica
    return {"area": "" if area == SIN_AREA else area, "manual": manual, "automatica": automatica,
            "contactos": contactos, "version": fila["version"] if fila is not None else None}


def areas_de_ocs(con):
    """{numero de OC: área ("" sin área)} de todas las OC que tienen contactos o área fijada a mano."""
    parametros = db.leer_parametros(con)
    return {fila["oc"]: _info_area(parametros, fila)["area"] for fila in con.execute("SELECT * FROM oc_area")}


def area_de_oc(con, numero):
    return _info_area(db.leer_parametros(con), con.execute("SELECT * FROM oc_area WHERE oc = ?", (str(numero),)).fetchone())


def _guardar_contactos_oc(con, numero, contactos):
    """Dentro de una transacción: guarda los contactos de entrega leídos del PDF (no toca el área fijada a mano)."""
    limpios = [{"nombre": str(c.get("nombre") or "").strip(), "correo": str(c.get("correo") or "").strip().lower()}
               for c in contactos or [] if isinstance(c, dict)]
    limpios = [c for c in limpios if c["nombre"] or c["correo"]]
    fila = db.leer_fila(con, "oc_area", {"oc": numero})
    if fila is None:
        if limpios:
            db.insertar(con, "oc_area", {"oc": numero, "contactos": limpios, "area_manual": ""})
        return
    if limpios and json.loads(fila["contactos"] or "[]") != limpios:
        db.actualizar_con_version(con, "oc_area", {"oc": numero}, fila["version"], {"contactos": limpios})


def guardar_area_oc(con, numero, version, area):
    """Fija a mano el área a cargo de la OC ("" vuelve a la del contacto de entrega; «Sin área» la saca)."""
    area = str(area or "").strip()
    with db.transaccion(con):
        oc = _leer_oc(con, numero)
        validas = set(responsables_por_area(db.leer_parametros(con))) | {SIN_AREA}
        if area and area not in validas:
            raise ErrorValidacion("Área desconocida: %s. Las áreas se configuran en Configuración." % area)
        fila = db.leer_fila(con, "oc_area", {"oc": oc["numero"]})
        if fila is None:
            if version not in (None, ""):
                raise db.ConflictoVersion()
            db.insertar(con, "oc_area", {"oc": oc["numero"], "contactos": [], "area_manual": area})
        else:
            db.actualizar_con_version(con, "oc_area", {"oc": oc["numero"]}, _version(version), {"area_manual": area})
    return ficha_oc(con, numero)


# --- Bandeja «OC recibidas por mail» (tabla correo_adjunto; la llena gestor/correo.py) ----------

ESTADOS_ADJUNTO = ("NUEVO", "PROCESADO", "DESCARTADO", "ILEGIBLE")


def mensajes_de_correo_conocidos(con):
    """Message-ID de los mails ya registrados (no se vuelven a bajar)."""
    return {fila["message_id"] for fila in con.execute("SELECT DISTINCT message_id FROM correo_adjunto")}


def registrar_adjuntos_correo(con, filas):
    """Agrega a la bandeja los adjuntos bajados. Idempotente: un mail ya registrado o un PDF idéntico a uno que ya está
    no se repite. Devuelve cuántos PDF nuevos quedaron para revisar."""
    nuevos = 0
    with db.transaccion(con):
        for f in filas:
            if con.execute("SELECT 1 FROM correo_adjunto WHERE message_id = ? AND archivo = ?",
                           (f["message_id"], f["archivo"])).fetchone() is not None:
                continue
            if f["sha256"] and con.execute("SELECT 1 FROM correo_adjunto WHERE sha256 = ?", (f["sha256"],)).fetchone():
                # El mismo PDF ya llegó en otro mail: queda registrado (así no se vuelve a bajar) pero no se revisa.
                f = dict(f, estado="DESCARTADO", detalle="El mismo PDF ya había llegado en otro mail.")
            db.insertar(con, "correo_adjunto", {
                "message_id": f["message_id"], "asunto": f["asunto"][:300], "remitente": f["remitente"][:200],
                "fecha_mail": f["fecha_mail"], "archivo": f["archivo"][:200], "ruta": f["ruta"], "sha256": f["sha256"],
                "numero_oc": f["numero_oc"], "estado": f["estado"], "detalle": f["detalle"][:500],
                "usuario": db.usuario_actual(), "creado": db.ahora_utc()})
            if f["estado"] == "NUEVO":
                nuevos += 1
    return nuevos


def leer_adjunto_correo(con, id_adjunto):
    fila = db.leer_fila(con, "correo_adjunto", {"id": _entero(id_adjunto, "adjunto", minimo=1)})
    if fila is None:
        raise NoEncontrado("No existe el adjunto %s." % id_adjunto)
    return fila


def listar_correo_oc(con, estado=None):
    """Bandeja: adjuntos (los NUEVO e ILEGIBLE por defecto; `estado` "todos" trae todo) con lo que se sabe de su OC."""
    if estado == "todos":
        filas = con.execute("SELECT * FROM correo_adjunto ORDER BY fecha_mail DESC, id DESC").fetchall()
    elif estado in ESTADOS_ADJUNTO:
        filas = con.execute("SELECT * FROM correo_adjunto WHERE estado = ? ORDER BY fecha_mail DESC, id DESC",
                            (estado,)).fetchall()
    else:
        filas = con.execute("SELECT * FROM correo_adjunto WHERE estado IN ('NUEVO', 'ILEGIBLE') "
                            "ORDER BY fecha_mail DESC, id DESC").fetchall()
    con_pdf = ocs_con_pdf(con)
    resultado = []
    for fila in filas:
        x = dict(fila)
        x.pop("sha256", None)
        oc = con.execute("SELECT oc.numero, p.razon_social FROM oc JOIN proveedor p ON p.sap = oc.sap WHERE oc.numero = ?",
                         (x["numero_oc"],)).fetchone() if x["numero_oc"] else None
        x["oc_existe"] = oc is not None
        x["razon_social"] = oc["razon_social"] if oc is not None else ""
        x["pdf_cargado"] = x["numero_oc"] in con_pdf
        resultado.append(x)
    return resultado


def cantidad_correo_oc(con):
    return con.execute("SELECT COUNT(*) FROM correo_adjunto WHERE estado = 'NUEVO'").fetchone()[0]


def marcar_adjunto_correo(con, id_adjunto, version, estado):
    """Descarta un adjunto de la bandeja o lo vuelve a poner para revisar (NUEVO)."""
    if estado not in ("DESCARTADO", "NUEVO", "PROCESADO"):
        raise ErrorValidacion("Estado inválido para el adjunto: %s." % estado)
    with db.transaccion(con):
        actual = leer_adjunto_correo(con, id_adjunto)
        if estado == "NUEVO" and not actual["numero_oc"]:
            raise ErrorNegocio("Ese adjunto no se pudo leer como OC: no se puede revisar.")
        db.actualizar_con_version(con, "correo_adjunto", {"id": actual["id"]}, _version(version), {"estado": estado})
    return leer_adjunto_correo(con, id_adjunto)


def _procesar_adjunto(con, id_adjunto, numero):
    """Dentro de una transacción: el PDF del mail ya se usó para crear o actualizar la OC → PROCESADO."""
    if id_adjunto in (None, ""):
        return
    fila = db.leer_fila(con, "correo_adjunto", {"id": _entero(id_adjunto, "adjunto", minimo=1)})
    if fila is None or fila["estado"] == "PROCESADO":
        return
    if fila["numero_oc"] and fila["numero_oc"] != str(numero):
        raise ErrorNegocio("El adjunto del mail es de la OC %s, no de la %s." % (fila["numero_oc"], numero))
    db.actualizar_con_version(con, "correo_adjunto", {"id": fila["id"]}, fila["version"], {"estado": "PROCESADO"})


# --- Facturas del SII -------------------------------------------------------
# Espejo de lo que el portal del SII tiene cargado (lo llena la lectura del portal, solo lectura del lado del SII).
# Se vincula con el expediente por CUIT + número de factura; nunca da de baja ni cambia nada en el portal.

_COLUMNAS_TEXTO_SII = ("cuit", "sap", "razon_social", "periodo", "punto_venta", "nro_comprobante", "ugl",
                       "fecha_emision", "tipo_servicio", "estado", "orden_compra", "area_receptora", "cae",
                       "fecha_ingreso_sii", "factura_pdf_url")


def _columnas_sii(factura):
    """Toma de una factura leída del SII solo las columnas presentes (así el detalle enriquece sin pisar con vacíos)."""
    fila = {}
    if "id_tramite" in factura:
        fila["id_tramite"] = factura["id_tramite"]
    if "monto_centavos" in factura:
        fila["monto_centavos"] = factura["monto_centavos"]
    if "contabilizada" in factura:
        fila["contabilizada"] = 1 if factura["contabilizada"] else 0
    for columna in _COLUMNAS_TEXTO_SII:
        if columna in factura:
            fila[columna] = factura[columna] or ""
    return fila


def registrar_facturas_sii(con, facturas):
    """Guarda/actualiza en `sii_factura` lo leído del SII, por `cod_tramite`. Idempotente: vuelve a leer y solo
    cambia lo que cambió. Devuelve {"nuevas", "actualizadas"}."""
    nuevas = actualizadas = 0
    with db.transaccion(con):
        for factura in facturas:
            cod = str(factura.get("cod_tramite") or "").strip()
            if not cod:
                continue
            datos = _columnas_sii(factura)
            existe = con.execute("SELECT * FROM sii_factura WHERE cod_tramite = ?", (cod,)).fetchone()
            if existe is None:
                db.insertar(con, "sii_factura",
                            dict(datos, cod_tramite=cod, consultado=db.ahora_utc(), usuario=db.usuario_actual()))
                nuevas += 1
            else:
                cambios = {k: v for k, v in datos.items() if existe[k] != v}
                cambios["consultado"] = db.ahora_utc()
                db.actualizar_con_version(con, "sii_factura", {"id": existe["id"]}, existe["version"],
                                          cambios, accion="IMPORTACION")
                actualizadas += 1
    return {"nuevas": nuevas, "actualizadas": actualizadas}


def listar_sii_facturas(con, estado=None):
    """Facturas del SII guardadas, la última por período primero. `estado` filtra por la clave normalizada."""
    if estado:
        filas = con.execute("SELECT * FROM sii_factura WHERE estado = ? ORDER BY periodo DESC, id DESC", (estado,))
    else:
        filas = con.execute("SELECT * FROM sii_factura ORDER BY periodo DESC, id DESC")
    return [dict(fila) for fila in filas]


def buscar_sii_factura(con, cuit, numero_factura):
    """La factura del SII que coincide con ese CUIT y número (punto de venta + número, `util.misma_factura`), o None."""
    digitos = re.sub(r"\D", "", str(cuit or ""))
    if not digitos or not numero_factura:
        return None
    filas = con.execute("SELECT * FROM sii_factura WHERE cuit = ? ORDER BY id DESC", (digitos,)).fetchall()
    for fila in filas:
        if util.misma_factura(_factura_sii_combinada(fila), numero_factura):
            return dict(fila)
    return None


def _factura_sii_combinada(fila):
    """"punto de venta + número" tal como los guarda el SII (el N° del SII trunca los ceros del punto de venta,
    así que esto SIEMPRE se compara con `util.misma_factura`, nunca por texto)."""
    return "%s-%s" % (fila["punto_venta"] or "", fila["nro_comprobante"] or "")


def clasificar_sii_facturas(con):
    """Cruza lo consultado en el SII con los expedientes (por SAP del proveedor + N° de factura, `util.misma_factura`).
    Devuelve {"sin_expediente": [...], "con_expediente": [...]}; "con_expediente" trae `expediente_id`/`expediente_estado`."""
    expedientes = [
        dict(f) for f in con.execute(
            "SELECT id, oc, sap, factura, estado FROM expediente WHERE estado <> 'ANULADO' AND factura <> ''")
    ]
    sin_exp, con_exp = [], []
    for fila in listar_sii_facturas(con):
        combinada = _factura_sii_combinada(fila)
        sap_sii = util.sap_sin_ceros(fila.get("sap") or "")
        exp = next((e for e in expedientes
                    if util.sap_sin_ceros(e["sap"] or "") == sap_sii
                    and util.misma_factura(e["factura"], combinada)), None)
        if exp is not None:
            con_exp.append(dict(fila, expediente_id=exp["id"], expediente_estado=exp["estado"]))
        else:
            sin_exp.append(dict(fila))
    return {"sin_expediente": sin_exp, "con_expediente": con_exp}


def cantidad_sii_sin_expediente(con):
    return len(clasificar_sii_facturas(con)["sin_expediente"])


# Subrenglones (los del PDF de la OC: 1-10, 1-20…). No tienen columna propia: van en `renglon.crudo["_subrenglones"]`
# y la importación del z_compras2 los conserva. Su cantidad es la que va en el certificado de validación.
CLAVE_SUBRENGLONES = "_subrenglones"


def subrenglones_de(renglon):
    """Lista [{pos, cantidad, unidad, descripcion, precio_centavos}] guardada en el renglón (vacía si no tiene)."""
    crudo = renglon.get("crudo")
    if isinstance(crudo, str):
        try:
            crudo = json.loads(crudo or "{}")
        except ValueError:
            crudo = {}
    lista = (crudo or {}).get(CLAVE_SUBRENGLONES) if isinstance(crudo, dict) else None
    return list(lista) if isinstance(lista, list) else []


# Cantidades por efector de una OC centralizada (Líderes: cada renglón es de un efector; Aqualine: el mismo renglón con
# la cantidad de cada uno según el pliego). Van en `renglon.crudo["_por_efector"]` = {"HBI": "8", "CASPH": "4"}.
CLAVE_POR_EFECTOR = "_por_efector"


def por_efector_de(renglon):
    crudo = renglon.get("crudo")
    if isinstance(crudo, str):
        try:
            crudo = json.loads(crudo or "{}")
        except ValueError:
            crudo = {}
    valor = (crudo or {}).get(CLAVE_POR_EFECTOR) if isinstance(crudo, dict) else None
    return {k: str(v) for k, v in valor.items() if k in EFECTORES} if isinstance(valor, dict) else {}


def cantidad_de_efector(renglon, efector, cantidad_oc):
    """Cantidad del renglón que le toca al efector; sin reparto cargado, toda la del renglón."""
    reparto = por_efector_de(renglon)
    if not reparto:
        return cantidad_oc
    return _cantidad(reparto.get(efector))


def efectores_de_oc(con, oc):
    """Efectores que validan la OC: el suyo y, en una centralizada, los que tienen cantidad en algún renglón."""
    efectores = {oc["efector"]}
    if oc.get("centralizada"):
        for fila in con.execute("SELECT crudo FROM renglon WHERE oc = ?", (oc["numero"],)):
            efectores.update(e for e, c in por_efector_de({"crudo": fila["crudo"]}).items() if _cantidad(c) > 0)
    return [e for e in EFECTORES if e in efectores]


def guardar_por_efector(con, numero, pos, version, reparto):
    """Cantidad de cada efector en un renglón de una OC centralizada ({} = sin reparto: toda la cantidad)."""
    version = _version(version)
    pos = _entero(pos, "renglón", minimo=1)
    if not isinstance(reparto, dict):
        raise ErrorValidacion("Faltan las cantidades por efector.")
    limpio = {}
    for efector, valor in reparto.items():
        if efector not in EFECTORES:
            raise ErrorValidacion("Efector desconocido: %s." % efector)
        if str(valor if valor is not None else "").strip() == "":
            continue
        limpio[efector] = _decimal_texto(valor, "cantidad de %s" % efector)
    with db.transaccion(con):
        oc = _leer_oc(con, numero)
        if not oc.get("centralizada"):
            raise ErrorNegocio("La OC %s no es centralizada: no se reparte entre efectores." % oc["numero"])
        fila = db.leer_fila(con, "renglon", {"oc": oc["numero"], "pos": pos})
        if fila is None:
            raise NoEncontrado("La OC %s no tiene el renglón %d." % (oc["numero"], pos))
        crudo = json.loads(fila.get("crudo") or "{}")
        if limpio:
            crudo[CLAVE_POR_EFECTOR] = limpio
        else:
            crudo.pop(CLAVE_POR_EFECTOR, None)
        db.actualizar_con_version(con, "renglon", {"oc": oc["numero"], "pos": pos}, version, {"crudo": crudo})
    return ficha_oc(con, numero)


def _validar_subrenglones(lista, pos_renglon):
    if lista is None:
        return []
    if not isinstance(lista, list):
        raise ErrorValidacion("Los subrenglones del renglón %d deben ser una lista." % pos_renglon)
    limpios, vistos = [], set()
    for sub in lista:
        if not isinstance(sub, dict):
            raise ErrorValidacion("Subrenglón inválido en el renglón %d." % pos_renglon)
        pos = _entero(sub.get("pos"), "subrenglón", minimo=1)
        if pos in vistos:
            raise ErrorValidacion("El subrenglón %d-%d está repetido." % (pos_renglon, pos))
        vistos.add(pos)
        precio = sub.get("precio_centavos")
        limpios.append({
            "pos": pos,
            "cantidad": _decimal_texto(sub.get("cantidad"), "cantidad del subrenglón %d-%d" % (pos_renglon, pos)),
            "unidad": _texto(sub.get("unidad") or "", "unidad").upper(),
            "descripcion": _texto(sub.get("descripcion") or "", "descripción"),
            "precio_centavos": None if precio in (None, "") else _entero(precio, "precio del subrenglón", minimo=0),
        })
    return sorted(limpios, key=lambda x: x["pos"])


def _escribir_subrenglones(con, numero, pos, lista, version=None):
    """Dentro de una transacción: guarda los subrenglones en el crudo del renglón (versión + evento)."""
    fila = db.leer_fila(con, "renglon", {"oc": numero, "pos": pos})
    if fila is None:
        return
    crudo = json.loads(fila.get("crudo") or "{}")
    if (crudo.get(CLAVE_SUBRENGLONES) or []) == lista:
        if version is not None and version != fila["version"]:
            raise db.ConflictoVersion()
        return
    if lista:
        crudo[CLAVE_SUBRENGLONES] = lista
    else:
        crudo.pop(CLAVE_SUBRENGLONES, None)
    db.actualizar_con_version(con, "renglon", {"oc": numero, "pos": pos},
                              fila["version"] if version is None else version, {"crudo": crudo})


def guardar_subrenglones(con, numero, pos, version, lista):
    """Edita a mano los subrenglones de un renglón (descripción, cantidad, unidad)."""
    version = _version(version)
    pos = _entero(pos, "renglón", minimo=1)
    limpios = _validar_subrenglones(lista, pos)
    with db.transaccion(con):
        oc = _leer_oc(con, numero)
        if db.leer_fila(con, "renglon", {"oc": oc["numero"], "pos": pos}) is None:
            raise NoEncontrado("La OC %s no tiene el renglón %d." % (oc["numero"], pos))
        _escribir_subrenglones(con, oc["numero"], pos, limpios, version)
    return ficha_oc(con, numero)


def _subrenglones_por_renglon(valor):
    """{pos: [subrenglones]} validado (lo que manda la pantalla al aplicar o crear desde el PDF)."""
    if not valor:
        return {}
    if not isinstance(valor, dict):
        raise ErrorValidacion("Los subrenglones deben ser un objeto renglón → lista.")
    return {int(pos): _validar_subrenglones(lista, int(pos)) for pos, lista in valor.items() if str(pos).isdigit()}


def comparar_oc_pdf(con, numero, leido):
    """Compara lo leído del PDF (gestor.oc_pdf.leer_oc) con la OC de la base. No escribe nada."""
    ficha = ficha_oc(con, numero)
    oc = ficha["oc"]
    if leido.get("numero") and leido["numero"] != oc["numero"]:
        raise ErrorNegocio("El PDF es de la OC %s, no de la %s." % (leido["numero"], oc["numero"]))
    avisos = list(leido.get("avisos") or [])
    if leido.get("sap") and leido["sap"] != oc["sap"]:
        avisos.append("El proveedor del PDF (SAP %s, %s) no es el de la OC en la base (SAP %s)." % (
            leido["sap"], leido.get("razon_social") or "", oc["sap"]))
    manuales_oc = set(oc.get("campos_manuales") or [])
    campos_oc = []
    for campo in CAMPOS_OC_PDF:
        pdf = leido.get(campo)
        if pdf in (None, "") or (oc["tipo"] == "BIEN" and campo in CAMPOS_SIN_PERIODO):
            continue
        if campo == "centralizada" and not pdf:
            continue  # el PDF solo marca (UOC Nivel Central); nunca saca la marca (org. 0100/0110 con UOC del hospital)
        actual = oc.get(campo)
        campos_oc.append({"campo": campo, "etiqueta": ETIQUETAS_PDF[campo], "actual": actual, "pdf": pdf,
                          "distinto": not _iguales(campo, actual, pdf), "manual": campo in manuales_oc,
                          "automatico": campo in CAMPOS_OC_PDF_AUTOMATICOS})

    actuales = {r["pos"]: r for r in ficha["renglones"]}
    renglones = []
    for r in leido.get("renglones") or []:
        actual = actuales.get(r["pos"])
        propuesta = _propuesta_renglon(r)
        diferencias = []
        for campo in CAMPOS_RENGLON_PDF:
            valor_actual = actual.get(campo) if actual is not None else None
            if actual is not None and campo in ("codigo", "descripcion") and valor_actual:
                continue  # el texto del z_compras2 se respeta; solo se completa si falta
            if propuesta[campo] in (None, "") and campo not in ("desglose_cantidad", "desglose_unidad",
                                                               "desglose_precio_centavos"):
                continue
            if actual is None or not _iguales(campo, valor_actual, propuesta[campo]):
                diferencias.append({"campo": campo, "etiqueta": ETIQUETAS_PDF[campo], "actual": valor_actual,
                                    "pdf": propuesta[campo]})
        if actual is not None and actual.get("desglose_cantidad") is not None and propuesta["desglose_cantidad"] is None:
            # El PDF no trae subrenglones: no se borra un desglose cargado (puede ser manual o inferido a propósito).
            diferencias = [d for d in diferencias if not d["campo"].startswith("desglose_")]
        renglones.append({
            "pos": r["pos"], "existe": actual is not None, "version": actual["version"] if actual is not None else None,
            "descripcion": (actual or {}).get("descripcion") or propuesta["descripcion"],
            "propuesta": propuesta, "diferencias": diferencias, "subrenglones": r.get("subrenglones") or [],
            "sol_ped": r.get("sol_ped") or "",
        })
    en_pdf = {r["pos"] for r in leido.get("renglones") or []}
    for pos in sorted(set(actuales) - en_pdf):
        avisos.append("El renglón %d está en la base (z_compras2) pero no en el PDF de la OC." % pos)
    cabecera = {k: v for k, v in leido.items() if k not in ("renglones", "avisos")}
    return {"oc": {"numero": oc["numero"], "version": oc["version"], "origen": oc["origen"]}, "leido": cabecera,
            "campos_oc": campos_oc, "renglones": renglones, "avisos": avisos,
            "ultimo_pdf": ultimo_pdf_oc(con, oc["numero"])}


def crear_oc_desde_pdf(con, datos, archivo="", leido=None, subrenglones=None, correo_adjunto=None):
    """Alta de una OC con los datos del PDF confirmados por la usuaria (ventana «Nueva OC»).

    Es una OC cargada a mano (origen MANUAL) con todos sus datos como manuales —también cantidad, unidad, precio y
    desglose de los renglones—, así la importación del z_compras2 no los pisa; y queda registrada la carga del PDF.
    """
    por_renglon = _subrenglones_por_renglon(subrenglones)
    ficha = crear_oc_manual(con, datos)
    numero = ficha["oc"]["numero"]
    with db.transaccion(con):
        for pos, lista in por_renglon.items():
            _escribir_subrenglones(con, numero, pos, lista)
        for fila in con.execute("SELECT * FROM renglon WHERE oc = ? ORDER BY pos", (numero,)).fetchall():
            fila = dict(fila)
            presentes = [c for c in CAMPOS_RENGLON_PDF if fila.get(c) not in (None, "")]
            manuales = _con_manuales(fila, presentes)
            if manuales != json.loads(fila.get("campos_manuales") or "[]"):
                db.actualizar_con_version(con, "renglon", {"oc": numero, "pos": fila["pos"]}, fila["version"],
                                          {"campos_manuales": manuales})
        if isinstance(leido, dict):
            _guardar_contactos_oc(con, numero, leido.get("contactos_entrega"))
        _procesar_adjunto(con, correo_adjunto, numero)
        db.registrar_evento(con, "IMPORTACION", "oc", {"numero": numero}, None, {
            "fuente": FUENTE_PDF, "archivo": _texto(archivo, "archivo"), "alta": True,
            "leido": leido if isinstance(leido, dict) else {},
        })
    return ficha_oc(con, numero)


def _validar_campo_renglon_pdf(campo, valor):
    if campo in ("codigo", "descripcion"):
        return _texto(valor, ETIQUETAS_PDF[campo].lower())
    if campo == "unidad":
        return _texto(valor, "unidad").upper()
    if campo == "cantidad":
        return _decimal_texto(valor, "cantidad")
    if campo in ("precio_centavos", "importe_centavos"):
        return _entero(valor, ETIQUETAS_PDF[campo].lower(), minimo=0)
    return _validar_campo_renglon(campo, valor)


def _por_entregar(cantidad, desglose_cantidad, entregado):
    """sap_por_entregar y exceso_sap medidos en la unidad del desglose cuando lo hay (como la importación)."""
    base = Decimal(desglose_cantidad if desglose_cantidad is not None else (cantidad or "0"))
    entregado = Decimal(entregado or "0")
    resto = max(Decimal(0), base - entregado)
    texto = format(resto, "f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto, 1 if entregado > base else 0


def aplicar_oc_pdf(con, numero, datos):
    """Aplica lo elegido del PDF: campos de la OC y de los renglones (quedan como manuales) y deja constancia.

    `datos`: {"version", "oc": {campo: valor}, "renglones": [{"pos", "version" (None si es nuevo), "cambios"}],
    "archivo", "leido"} — `leido` es la cabecera que devolvió la comparación, para la auditoría.
    """
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos a aplicar.")
    version = _version(datos.get("version"))
    cambios_oc = datos.get("oc") or {}
    if not isinstance(cambios_oc, dict):
        raise ErrorValidacion("Los campos de la OC deben ser un objeto.")
    desconocidos = [c for c in cambios_oc if c not in CAMPOS_OC_PDF]
    if desconocidos:
        raise ErrorValidacion("No se puede tomar del PDF: %s." % ", ".join(sorted(desconocidos)))
    validos_oc = {campo: _validar_campo_oc(campo, valor) for campo, valor in cambios_oc.items()}
    if not validos_oc.get("centralizada", 1):
        del validos_oc["centralizada"]  # el PDF nunca saca la marca de centralizada

    renglones = datos.get("renglones") or []
    if not isinstance(renglones, list):
        raise ErrorValidacion("Los renglones deben ser una lista.")
    validos_renglones = []
    for item in renglones:
        if not isinstance(item, dict):
            raise ErrorValidacion("Cada renglón debe ser un objeto con sus datos.")
        pos = _entero(item.get("pos"), "posición", minimo=1)
        cambios = item.get("cambios") or {}
        if not isinstance(cambios, dict):
            raise ErrorValidacion("Los cambios del renglón %d deben ser un objeto." % pos)
        desconocidos = [c for c in cambios if c not in CAMPOS_RENGLON_PDF]
        if desconocidos:
            raise ErrorValidacion("No se puede tomar del PDF en el renglón %d: %s." % (pos, ", ".join(sorted(desconocidos))))
        if not cambios:
            continue
        version_renglon = item.get("version")
        if version_renglon is not None:
            version_renglon = _version(version_renglon)
        validos_renglones.append((pos, version_renglon, {c: _validar_campo_renglon_pdf(c, v) for c, v in cambios.items()}))

    archivo = _texto(datos.get("archivo"), "archivo")
    leido = datos.get("leido") if isinstance(datos.get("leido"), dict) else {}
    por_renglon = _subrenglones_por_renglon(datos.get("subrenglones"))

    with db.transaccion(con):
        actual = _leer_oc(con, numero)
        if validos_oc:
            _validar_vigencia(validos_oc.get("vig_desde", actual["vig_desde"]), validos_oc.get("vig_hasta", actual["vig_hasta"]))
            validos_oc["campos_manuales"] = _con_manuales(actual, list(validos_oc))
            db.actualizar_con_version(con, "oc", {"numero": actual["numero"]}, version, validos_oc)
        elif actual["version"] != version:
            raise db.ConflictoVersion()
        for pos, version_renglon, cambios in validos_renglones:
            fila = db.leer_fila(con, "renglon", {"oc": actual["numero"], "pos": pos})
            if fila is None:
                nuevo = {"oc": actual["numero"], "pos": pos, "codigo": "", "descripcion": "", "cantidad": "1", "unidad": "",
                         "precio_centavos": 0, "importe_centavos": 0}
                nuevo.update(cambios)
                if not nuevo["descripcion"]:
                    raise ErrorValidacion("Falta la descripción del renglón %d." % pos)
                if "importe_centavos" not in cambios:
                    nuevo["importe_centavos"] = int((Decimal(nuevo["cantidad"]) * nuevo["precio_centavos"]).to_integral_value())
                nuevo["sap_por_entregar"], nuevo["exceso_sap"] = _por_entregar(
                    nuevo["cantidad"], nuevo.get("desglose_cantidad"), "0")
                nuevo["campos_manuales"] = sorted(cambios)
                db.insertar(con, "renglon", nuevo)
                continue
            if version_renglon is None:
                raise db.ConflictoVersion()
            desglose = [cambios.get(c, fila[c]) for c in ("desglose_cantidad", "desglose_unidad", "desglose_precio_centavos")]
            if any(v is not None for v in desglose) and not all(v is not None for v in desglose):
                raise ErrorValidacion("El desglose del renglón %d necesita cantidad, unidad y precio." % pos)
            por_entregar, exceso = _por_entregar(cambios.get("cantidad", fila["cantidad"]), desglose[0], fila["sap_entregado"])
            if por_entregar != fila["sap_por_entregar"]:
                cambios["sap_por_entregar"] = por_entregar
            if exceso != fila["exceso_sap"]:
                cambios["exceso_sap"] = exceso
            if desglose[0] is not None and fila["revisar_desglose"]:
                cambios["revisar_desglose"] = 0
            cambios["campos_manuales"] = _con_manuales(fila, [c for c in cambios if c in CAMPOS_RENGLON_PDF])
            db.actualizar_con_version(con, "renglon", {"oc": actual["numero"], "pos": pos}, version_renglon, cambios)
        for pos, lista in por_renglon.items():
            fila = db.leer_fila(con, "renglon", {"oc": actual["numero"], "pos": pos})
            if fila is None:
                continue
            # Si ya estaban cargados, se conserva la descripción editada a mano de cada subrenglón.
            descripciones = {s["pos"]: s.get("descripcion") for s in subrenglones_de(fila)}
            lista = [dict(s, descripcion=descripciones.get(s["pos"]) or s["descripcion"]) for s in lista]
            _escribir_subrenglones(con, actual["numero"], pos, lista)
        _guardar_contactos_oc(con, actual["numero"], leido.get("contactos_entrega"))
        _procesar_adjunto(con, datos.get("correo_adjunto"), actual["numero"])
        db.registrar_evento(con, "IMPORTACION", "oc", {"numero": actual["numero"]}, None, {
            "fuente": FUENTE_PDF, "archivo": archivo, "leido": leido,
            "campos_oc": sorted(c for c in validos_oc if c != "campos_manuales"),
            "renglones": [pos for pos, _, _ in validos_renglones],
        })
    return ficha_oc(con, numero)


# --- Expedientes -----------------------------------------------------------

TIPOS_EXPEDIENTE = ("COMUN", "CENTRALIZADA", "CORRECTIVO", "EVENTUAL")

# Estructura con la que nace todo expediente (blueprint §4, expediente.datos).
DATOS_INICIALES = {
    "remitos": [],
    "factura": {},
    "sii": {},
    "gde": {},
    "sap": {},
    "notas_aclaratorias": [],
    "checklist": {},
    "correctivo": {},
    "eventual": {},
    "centralizada": {},
    "historial": [],
}
# Claves de `datos` que se pueden reemplazar al editar (el historial lo escribe el sistema).
CLAVES_DATOS_EDITABLES = tuple(c for c in DATOS_INICIALES if c != "historial")
_TIPOS_DATOS = {clave: type(valor) for clave, valor in DATOS_INICIALES.items()}

CAMPOS_EDITABLES_EXPEDIENTE = (
    "periodo", "periodo_desde", "periodo_hasta", "periodo_manual", "motivo_pendiente", "fecha_seguimiento",
)
_RE_PERIODO = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def _periodo(valor):
    if valor is None or valor == "":
        return None
    if not isinstance(valor, str) or _RE_PERIODO.fullmatch(valor.strip()) is None:
        raise ErrorValidacion("El período debe tener la forma AAAA-MM (por ejemplo 2026-08).")
    return valor.strip()


def _validar_campo_expediente(campo, valor):
    if campo == "periodo":
        return _periodo(valor)
    if campo in ("periodo_desde", "periodo_hasta"):
        return _fecha(valor, "del período" + (" (desde)" if campo == "periodo_desde" else " (hasta)"))
    if campo == "fecha_seguimiento":
        return _fecha(valor, "de seguimiento")
    if campo == "periodo_manual":
        return _bandera(valor, "período manual")
    return _texto(valor, campo)


def _validar_datos(datos):
    if not isinstance(datos, dict):
        raise ErrorValidacion("Los datos del expediente deben ser un objeto.")
    for clave, valor in datos.items():
        if clave not in CLAVES_DATOS_EDITABLES:
            raise ErrorValidacion("No se puede editar datos.%s." % clave)
        if not isinstance(valor, _TIPOS_DATOS[clave]):
            tipo = "una lista" if _TIPOS_DATOS[clave] is list else "un objeto"
            raise ErrorValidacion("datos.%s debe ser %s." % (clave, tipo))
    return datos


def numero_factura_tal_cual(numero):
    """El N° de factura como figura en la FC (punto de venta de 4 o 5 dígitos), sin espacios ni guiones:
    "00004B00000341" queda igual; "0002 - 00003908" → "000200003908"."""
    texto = re.sub(r"[\s\-]", "", numero) if isinstance(numero, str) else ""
    return texto.upper()


def numero_factura_de(exp):
    """N° de la factura del expediente tal cual la FC (si no hay datos, la columna normalizada)."""
    factura = (exp.get("datos") or {}).get("factura") or {}
    return numero_factura_tal_cual(factura.get("numero")) if factura.get("numero") else (exp.get("factura") or "")


def numero_factura_normalizado(numero):
    """"0003B00031812" → "0003B00031812"; "0002 - 00003908" → "000200003908"; vacío → ""."""
    texto = numero.strip() if isinstance(numero, str) else ""
    if not texto:
        return ""
    try:
        pv, letra, nro = util.normalizar_factura(texto)
    except ValueError:
        raise ErrorValidacion("El número de factura %s no es válido." % texto) from None
    return "%04d%s%08d" % (pv, letra or "", nro)


def _entrada_historial(accion, estado):
    return {"fecha": db.ahora_utc(), "usuario": db.usuario_actual(), "accion": accion, "estado": estado}


def _leer_expediente(con, id_expediente):
    try:
        id_expediente = int(id_expediente)
    except (TypeError, ValueError):
        raise NoEncontrado("No existe el expediente %s." % id_expediente) from None
    fila = db.leer_fila(con, "expediente", {"id": id_expediente})
    if fila is None:
        raise NoEncontrado("No existe el expediente %s." % id_expediente)
    return fila


def _datos_de(fila):
    datos = copy.deepcopy(DATOS_INICIALES)
    try:
        guardados = json.loads(fila.get("datos") or "{}")
    except ValueError:
        guardados = {}
    datos.update(guardados if isinstance(guardados, dict) else {})
    return datos


def obtener_expediente(con, id_expediente):
    """Expediente con `datos` decodificado y la razón social del proveedor."""
    fila = _leer_expediente(con, id_expediente)
    fila["datos"] = _datos_de(fila)
    proveedor = db.leer_fila(con, "proveedor", {"sap": fila["sap"]}) if fila["sap"] else None
    fila["razon_social"] = proveedor["razon_social"] if proveedor else ""
    fila["destinos"] = list(_transiciones(fila["tipo"]).get(fila["estado"], []))
    fila["remitos_fuera_de_periodo"] = remitos_fuera_de_periodo(_periodo_del_expediente(fila), fila["datos"].get("remitos") or [])
    # Fechas del período calculadas con una regla anterior (p. ej. un bien con «día de inicio» de la OC): la pantalla las corrige.
    fila["periodo_desactualizado"] = False
    fila["periodo_mes_calendario"] = False
    if fila.get("periodo") and fila.get("oc") and fila["tipo"] != "CENTRALIZADA":
        limites = limites_de_periodo(fila["periodo"], _dia_inicio(con, fila))
        fila["periodo_desactualizado"] = (util.iso(limites.desde), util.iso(limites.hasta)) != (
            fila.get("periodo_desde"), fila.get("periodo_hasta"))
        fila["periodo_mes_calendario"] = _dia_inicio(con, fila) == 1
    fila["oc_centralizada"] = bool(fila["tipo"] == "COMUN" and fila.get("oc")
                                   and oc_es_centralizada(con, db.leer_fila(con, "oc", {"numero": fila["oc"]})))
    fila["etapas"] = etapas_del_expediente(fila)
    fila["instancia"] = instancia_del_expediente(fila)
    fila["disponible_por_renglon"] = {str(pos): _cantidad_texto(c) for pos, c in disponible_por_renglon(con, fila).items()}
    fila["comunicaciones_pendientes"] = con.execute(
        "SELECT COUNT(*) FROM comunicacion WHERE expediente_id = ? AND estado = 'PENDIENTE'", (fila["id"],)).fetchone()[0]
    abiertas, importantes = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(importante), 0) FROM anotacion WHERE expediente_id = ? AND estado = 'ABIERTA'",
        (fila["id"],)).fetchone()
    fila["anotaciones_abiertas"], fila["anotaciones_importantes"] = abiertas, importantes
    return fila


def crear_expediente(con, datos):
    """Alta en BORRADOR; el SAP se copia de la OC (salvo EVENTUAL, que puede no tener OC)."""
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos del expediente.")
    permitidos = ("tipo", "efector", "oc", "sap", "datos") + CAMPOS_EDITABLES_EXPEDIENTE
    desconocidos = [c for c in datos if c not in permitidos]
    if desconocidos:
        raise ErrorValidacion("Campos desconocidos: %s." % ", ".join(sorted(desconocidos)))
    tipo = datos.get("tipo", "COMUN")
    if tipo not in TIPOS_EXPEDIENTE:
        raise ErrorValidacion("El tipo de expediente debe ser COMUN, CENTRALIZADA, CORRECTIVO o EVENTUAL.")
    numero_oc = util.sap_sin_ceros(_texto(datos.get("oc"), "OC"))
    efector = datos.get("efector")
    if numero_oc:
        oc = _leer_oc(con, numero_oc)
        if tipo == "COMUN" and oc_es_centralizada(con, oc):
            tipo = "CENTRALIZADA"  # una OC de Nivel Central no lleva expediente de pago: se valida
        if efector is None:
            efector = oc["efector"]
        elif efector != oc["efector"] and not (tipo == "CENTRALIZADA" and oc.get("centralizada")):
            raise ErrorValidacion("La OC %s es de %s, no de %s." % (numero_oc, oc["efector"], efector))
        sap = oc["sap"]
    elif tipo != "EVENTUAL":
        raise ErrorValidacion("Elegí la OC del expediente.")
    else:
        sap = util.sap_sin_ceros(_texto(datos.get("sap"), "SAP"))
    if efector not in EFECTORES:
        raise ErrorValidacion("Elegí el efector (HBI o CASPH).")

    contenido = copy.deepcopy(DATOS_INICIALES)
    contenido.update(copy.deepcopy(_validar_datos(datos.get("datos") or {})))
    estado_inicial = ESTADO_INICIAL.get(tipo, "BORRADOR")
    contenido["historial"] = [_entrada_historial("ALTA", estado_inicial)]
    ahora = db.ahora_utc()
    fila = {
        "tipo": tipo,
        "efector": efector,
        "oc": numero_oc or None,
        "sap": sap,
        "estado": estado_inicial,
        "datos": contenido,
        "factura": numero_factura_normalizado((contenido.get("factura") or {}).get("numero")),
        "creado": ahora,
        "actualizado": ahora,
        "usuario": db.usuario_actual(),
    }
    for campo in CAMPOS_EDITABLES_EXPEDIENTE:
        if campo in datos:
            fila[campo] = _validar_campo_expediente(campo, datos[campo])
    if fila.get("periodo") and numero_oc and not (fila.get("periodo_desde") and fila.get("periodo_hasta")):
        # Período elegido al crear (por ejemplo desde el tablero de centralizadas): queda fijo, con sus fechas.
        if tipo == "CENTRALIZADA":
            desde, hasta = limites_centralizada(oc, fila["periodo"])
            if desde > hasta:
                raise ErrorNegocio("El período %s queda fuera de la vigencia de la OC %s." % (fila["periodo"], numero_oc))
        else:
            limites = limites_de_periodo(fila["periodo"], dia_inicio_de(oc))
            desde, hasta = limites.desde, limites.hasta
        fila.update(periodo_desde=util.iso(desde), periodo_hasta=util.iso(hasta), periodo_manual=1)
    with db.transaccion(con):
        nuevo_id = db.insertar(con, "expediente", fila)
    return obtener_expediente(con, nuevo_id)


def _no_anulado(fila):
    if fila["estado"] == "ANULADO":
        raise ErrorNegocio("El expediente está anulado.")


def actualizar_expediente(con, id_expediente, version, cambios):
    """Edita columnas de período/seguimiento y reemplaza claves de primer nivel de `datos`."""
    version = _version(version)
    if not isinstance(cambios, dict) or not cambios:
        raise ErrorValidacion("No hay cambios para guardar.")
    desconocidos = [c for c in cambios if c not in CAMPOS_EDITABLES_EXPEDIENTE + ("datos",)]
    if desconocidos:
        raise ErrorValidacion("No se puede editar: %s." % ", ".join(sorted(desconocidos)))
    columnas = {c: _validar_campo_expediente(c, v) for c, v in cambios.items() if c != "datos"}
    nuevos_datos = _validar_datos(cambios.get("datos") or {})
    if "periodo" in columnas and "periodo_manual" not in columnas:
        columnas["periodo_manual"] = 1  # cambiar el período a mano lo fija
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if columnas.get("periodo") and ("periodo_desde" not in columnas or "periodo_hasta" not in columnas):
            if actual["tipo"] == "CENTRALIZADA" and actual.get("oc"):
                desde, hasta = limites_centralizada(db.leer_fila(con, "oc", {"numero": actual["oc"]}), columnas["periodo"])
            else:
                limites = limites_de_periodo(columnas["periodo"], _dia_inicio(con, actual))
                desde, hasta = limites.desde, limites.hasta
            columnas.setdefault("periodo_desde", util.iso(desde))
            columnas.setdefault("periodo_hasta", util.iso(hasta))
        contenido = _datos_de(actual)
        contenido.update(copy.deepcopy(nuevos_datos))
        if "remitos" in nuevos_datos:
            _controlar_excedente(con, actual, contenido)
        if "factura" in nuevos_datos:
            columnas["factura"] = numero_factura_normalizado(nuevos_datos["factura"].get("numero"))
        accion = "PERIODO_MANUAL" if columnas.get("periodo_manual") == 1 and "periodo" in columnas else "EDICION"
        contenido["historial"].append(_entrada_historial(accion, actual["estado"]))
        columnas["datos"] = contenido
        columnas["actualizado"] = db.ahora_utc()
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, columnas)
    return obtener_expediente(con, id_expediente)


# --- Remitos y período -----------------------------------------------------

_ERROR_LINEA_REMITO = 'Línea %d: se esperaba "numero;fecha[;fecha_firma]".'


def parsear_remitos_pegados(texto):
    """Una línea por remito: numero;fecha[;fecha_firma] (fechas dd/mm/aaaa). Devuelve remitos con fechas ISO."""
    remitos = []
    for numero_linea, linea in enumerate((texto or "").splitlines(), start=1):
        if not linea.strip():
            continue
        partes = [p.strip() for p in linea.split(";")]
        if len(partes) not in (2, 3) or not partes[0] or not partes[1]:
            raise ErrorValidacion(_ERROR_LINEA_REMITO % numero_linea)
        try:
            fecha = util.iso(util.fecha_desde_texto(partes[1]))
            fecha_firma = util.iso(util.fecha_desde_texto(partes[2])) if len(partes) == 3 and partes[2] else None
        except ValueError:
            raise ErrorValidacion(_ERROR_LINEA_REMITO % numero_linea) from None
        remitos.append({
            "numero": partes[0],
            "fecha": fecha,
            "fecha_firma": fecha_firma,
            "es_equipo_comodato": False,
            "aclara_periodo": False,
            "items": [],
        })
    return remitos


def fecha_base(remito):
    """Fecha que define el período: la de firma si existe, si no la del remito."""
    return remito.get("fecha_firma") or remito.get("fecha")


def _remitos_de_periodo(remitos):
    return [r for r in remitos if not r.get("es_equipo_comodato") and fecha_base(r)]


def periodo_sugerido(oc, remitos):
    """Período del remito (no de equipo) con la fecha base más reciente; None si no hay remitos."""
    candidatos = _remitos_de_periodo(remitos)
    if not candidatos:
        return None
    mas_reciente = max(fecha_base(r) for r in candidatos)
    dia = dia_inicio_centralizada(oc) if oc and oc.get("centralizada") else dia_inicio_de(oc)
    return util.periodo_de_fecha(util.fecha_desde_texto(mas_reciente), dia)


def remitos_fuera_de_periodo(periodo, remitos):
    """Números de remito (no de equipo, sin aclaración de período) que no caen en el período ni por fecha ni por firma."""
    if periodo is None:
        return []
    desde, hasta = util.iso(periodo.desde), util.iso(periodo.hasta)
    # Está bien si la fecha del remito o la de firma caen en el período.
    return [
        r["numero"] for r in _remitos_de_periodo(remitos)
        if not r.get("aclara_periodo")
        and not any(f and desde <= f <= hasta for f in (r.get("fecha"), r.get("fecha_firma")))
    ]


def limites_de_periodo(periodo, dia_inicio=1):
    """"2026-11" con día 17 → Periodo("2026-11", 2026-10-17, 2026-11-16); con día 1 → el mes calendario."""
    anio, mes = (int(p) for p in _periodo(periodo).split("-"))
    if dia_inicio == 1:
        return util.periodo_de_fecha(util.fecha_desde_texto("%04d-%02d-01" % (anio, mes)), 1)
    # el período se nombra por el mes en que termina: su último día es dia_inicio - 1 de ese mes
    return util.periodo_de_fecha(util.fecha_desde_texto("%04d-%02d-01" % (anio, mes)), dia_inicio)


def dia_inicio_de(oc):
    """Día en que arranca cada período: en bienes (adquisición por única vez) siempre el mes calendario del remito;
    en servicios, el de la OC (por ejemplo 15 → del 15 al 14 del mes siguiente)."""
    if not oc or oc.get("tipo") == "BIEN":
        return 1
    return int(oc.get("dia_inicio_periodo") or 1)


def _dia_inicio(con, expediente):
    if not expediente.get("oc"):
        return 1
    return dia_inicio_de(db.leer_fila(con, "oc", {"numero": expediente["oc"]}))


def _periodo_dict(periodo):
    if periodo is None:
        return None
    return {"periodo": periodo.periodo, "desde": util.iso(periodo.desde), "hasta": util.iso(periodo.hasta)}


def _periodo_del_expediente(fila):
    if not fila.get("periodo") or not fila.get("periodo_desde") or not fila.get("periodo_hasta"):
        return None
    return util.Periodo(fila["periodo"], util.fecha_desde_texto(fila["periodo_desde"]),
                        util.fecha_desde_texto(fila["periodo_hasta"]))


MAX_REMITOS = 20


def remitos_del_formulario(remitos):
    """Remitos cargados uno por uno: [{numero, fecha, fecha_firma?, es_equipo_comodato?}] con fechas ISO o dd/mm/aaaa."""
    if not isinstance(remitos, list):
        raise ErrorValidacion("Faltan los remitos.")
    nuevos = []
    for orden, remito in enumerate(remitos, start=1):
        if not isinstance(remito, dict):
            raise ErrorValidacion("Remito %d: datos inválidos." % orden)
        numero = str(remito.get("numero") or "").strip()
        if not numero:
            raise ErrorValidacion("Remito %d: falta el número." % orden)
        try:
            fecha = util.iso(util.fecha_desde_texto(str(remito.get("fecha") or "").strip()))
        except ValueError:
            raise ErrorValidacion("Remito %s: falta la fecha o no es válida." % numero) from None
        firma = str(remito.get("fecha_firma") or "").strip()
        try:
            fecha_firma = util.iso(util.fecha_desde_texto(firma)) if firma else None
        except ValueError:
            raise ErrorValidacion("Remito %s: la fecha de firma no es válida." % numero) from None
        comodato = _bandera(remito.get("es_equipo_comodato") or 0, "es_equipo_comodato") == 1
        nuevos.append({
            "numero": numero, "fecha": fecha, "fecha_firma": fecha_firma, "es_equipo_comodato": comodato,
            "aclara_periodo": False, "items": [] if comodato else _items_del_formulario(numero, remito.get("items")),
        })
    return nuevos


def _items_del_formulario(numero, items):
    """Cantidades por renglón cargadas junto con el remito: [{pos, cantidad}] (coma o punto decimal; vacío = nada)."""
    if items in (None, ""):
        return []
    if not isinstance(items, list):
        raise ErrorValidacion("Remito %s: las cantidades deben ser una lista." % numero)
    limpios = []
    for item in items:
        texto = str((item or {}).get("cantidad") or "").strip().replace(",", ".") if isinstance(item, dict) else ""
        if not texto:
            continue
        try:
            pos = int(item.get("pos"))
            cantidad = Decimal(texto)
            if not cantidad.is_finite() or cantidad < 0:
                raise InvalidOperation
        except (TypeError, ValueError, InvalidOperation):
            raise ErrorValidacion("Remito %s: la cantidad «%s» no es válida." % (numero, item.get("cantidad"))) from None
        if cantidad:
            limpios.append({"pos": pos, "cantidad": _cantidad_texto(cantidad), "codigo": ""})
    return limpios


def pegar_remitos(con, id_expediente, version, texto, es_equipo_comodato=False, remitos=None):
    """Agrega remitos (pegados o del formulario, uno por uno); un mismo número reemplaza al anterior (conserva sus cantidades).

    Máximo MAX_REMITOS por expediente. Si el período no es manual, lo sugiere.
    """
    version = _version(version)
    if remitos is not None:
        nuevos = remitos_del_formulario(remitos)
    else:
        nuevos = parsear_remitos_pegados(texto)
        equipo = _bandera(es_equipo_comodato if es_equipo_comodato is not None else 0, "es_equipo_comodato") == 1
        for remito in nuevos:
            remito["es_equipo_comodato"] = equipo
    if not nuevos:
        raise ErrorValidacion("Cargá al menos un remito (número y fecha).")
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        contenido = _datos_de(actual)
        por_numero = {r["numero"]: i for i, r in enumerate(contenido["remitos"])}
        for remito in nuevos:
            if remito["numero"] in por_numero:
                anterior = contenido["remitos"][por_numero[remito["numero"]]]
                if not remito["es_equipo_comodato"] and not anterior.get("es_equipo_comodato"):
                    remito["items"] = remito["items"] or anterior.get("items") or []
                    remito["aclara_periodo"] = bool(anterior.get("aclara_periodo"))
                contenido["remitos"][por_numero[remito["numero"]]] = remito
            else:
                por_numero[remito["numero"]] = len(contenido["remitos"])
                contenido["remitos"].append(remito)
        if len(contenido["remitos"]) > MAX_REMITOS:
            raise ErrorValidacion("Un expediente puede tener hasta %d remitos (quedarían %d)."
                                  % (MAX_REMITOS, len(contenido["remitos"])))
        _controlar_excedente(con, actual, contenido)
        oc = db.leer_fila(con, "oc", {"numero": actual["oc"]}) if actual.get("oc") else None
        sugerido = periodo_sugerido(oc, contenido["remitos"])
        columnas = {}
        if sugerido is not None and not actual["periodo_manual"]:
            columnas.update(periodo=sugerido.periodo, periodo_desde=util.iso(sugerido.desde),
                            periodo_hasta=util.iso(sugerido.hasta))
        contenido["historial"].append(_entrada_historial("REMITOS", actual["estado"]))
        columnas["datos"] = contenido
        columnas["actualizado"] = db.ahora_utc()
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, columnas)
    expediente = obtener_expediente(con, id_expediente)
    expediente["periodo_sugerido"] = _periodo_dict(sugerido)
    expediente["fuera_de_periodo"] = remitos_fuera_de_periodo(
        _periodo_del_expediente(expediente), expediente["datos"]["remitos"])
    return expediente


def anular_expediente(con, id_expediente, version, motivo):
    """Pasa a ANULADO con motivo (la fila nunca se borra) y registra el evento ANULACION."""
    version = _version(version)
    motivo = motivo.strip() if isinstance(motivo, str) else ""
    if not motivo:
        raise ErrorValidacion("Indicá el motivo de la anulación.")
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        contenido = _datos_de(actual)
        contenido["historial"].append(_entrada_historial("ANULACION", "ANULADO"))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "estado": "ANULADO",
            "motivo_anulacion": motivo,
            "datos": contenido,
            "actualizado": db.ahora_utc(),
        }, accion="ANULACION")
    return obtener_expediente(con, id_expediente)


# Con la factura ya en firma, firmada o en una entrega no se quita: el trámite siguió con ella.
_ESTADOS_SIN_QUITAR_FACTURA = ("EN_FIRMA", "FIRMADO", "COMPLETO", "ENVIADO", "CONTABILIZADO", "CERRADO", "FINALIZADO")


def quitar_factura(con, id_expediente, version, con_sii=False):
    """Quita la factura cargada por error (y, si se pide, los datos del SII). No se puede si la factura ya está ingresada
    en SAP, si el expediente pasó a la firma o está en una entrega. Un CONTROLADO vuelve atrás (BORRADOR, o PARA_FACTURAR
    en un correctivo): sin factura no está controlado. El EX y los demás datos quedan."""
    version = _version(version)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        contenido = _datos_de(actual)
        if not contenido.get("factura") and not actual.get("factura"):
            raise ErrorNegocio("El expediente %s no tiene factura cargada." % actual["id"])
        tramite = contenido.get("tramite") or {}
        if tramite.get("factura_sap_doc"):
            raise ErrorNegocio("La factura ya está ingresada en SAP (documento %s): primero hay que anularla en SAP."
                               % tramite["factura_sap_doc"])
        if actual["estado"] in _ESTADOS_SIN_QUITAR_FACTURA or actual.get("entrega_id"):
            raise ErrorNegocio("El expediente %s ya está %s: la factura no se puede quitar." % (
                actual["id"], "en una entrega" if actual.get("entrega_id") else "en " + actual["estado"].replace("_", " ").lower()))
        contenido["factura"] = {}
        if con_sii:
            contenido["sii"] = {}
        tramite.pop("factura_sap", None)
        if tramite:
            contenido["tramite"] = tramite
        columnas = {"factura": "", "datos": contenido, "actualizado": db.ahora_utc()}
        if actual["estado"] == "CONTROLADO":
            columnas["estado"] = "PARA_FACTURAR" if actual["tipo"] == "CORRECTIVO" else "BORRADOR"
        contenido["historial"].append(_entrada_historial("QUITAR_FACTURA", columnas.get("estado", actual["estado"])))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, columnas)
    return obtener_expediente(con, id_expediente)


def listar_expedientes(con, estado=None, tipo=None, periodo=None, sap=None, entrega=None, efector=None):
    """Expedientes (sin `datos`) con la razón social del proveedor, filtrados por los parámetros dados."""
    sql = (
        "SELECT e.id, e.tipo, e.efector, e.oc, e.sap, p.razon_social, e.periodo, e.periodo_desde, e.periodo_hasta, "
        "e.factura, e.estado, e.motivo_pendiente, e.fecha_seguimiento, e.entrega_id, e.creado, e.actualizado, "
        "e.usuario, e.version, e.datos "
        "FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap"
    )
    condiciones, parametros = [], []
    for columna, valor in (("e.estado", estado), ("e.tipo", tipo), ("e.periodo", periodo), ("e.efector", efector)):
        if valor:
            condiciones.append("%s = ?" % columna)
            parametros.append(valor)
    if sap:
        condiciones.append("e.sap = ?")
        parametros.append(util.sap_sin_ceros(str(sap)))
    if entrega not in (None, ""):
        condiciones.append("e.entrega_id = ?")
        parametros.append(_entero(entrega, "entrega"))
    if not tipo:
        # Las validaciones centralizadas no son expedientes de pago: se ven en «Centralizadas» y en la ficha de la OC.
        condiciones.append("e.tipo <> 'CENTRALIZADA'")
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    sql += " ORDER BY e.periodo DESC, e.id DESC"
    pendientes = dict(con.execute("SELECT expediente_id, COUNT(*) FROM comunicacion WHERE estado = 'PENDIENTE' "
                                  "AND expediente_id IS NOT NULL GROUP BY expediente_id").fetchall())
    importantes = dict(con.execute("SELECT expediente_id, COUNT(*) FROM anotacion WHERE estado = 'ABIERTA' AND importante = 1 "
                                   "GROUP BY expediente_id").fetchall())
    filas = []
    for fila in con.execute(sql, parametros):
        dic = dict(fila)
        dic["razon_social"] = dic["razon_social"] or ""
        # Para la lista: avance del trámite (etapas hechas), instancia, importe y consultas pendientes.
        datos = _datos_de(dic)
        dic["datos"] = datos
        dic["avance"] = [e["hecha"] for e in etapas_del_expediente(dic)]
        dic["instancia"] = instancia_del_expediente(dic)
        centavos = (datos.get("factura") or {}).get("centavos")
        dic["importe_centavos"] = centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else None
        dic["comunicaciones_pendientes"] = pendientes.get(dic["id"], 0)
        dic["anotaciones_importantes"] = importantes.get(dic["id"], 0)
        del dic["datos"]
        filas.append(dic)
    return filas


# --- Consumo y saldo -------------------------------------------------------

SIN_PERIODO = "sin_periodo"
COLUMNA_UNICA = "unica"


def _cantidad(valor):
    """Texto/int/Decimal de cantidad → Decimal exacto; vacío o inválido → 0."""
    if valor is None or valor == "":
        return Decimal(0)
    try:
        return util.a_decimal(valor if isinstance(valor, (int, Decimal)) else str(valor), decimales=None)
    except (TypeError, ValueError):
        return Decimal(0)


SIN_ENTREGA_CV = "-"  # en el CV, cantidad y fecha de un renglón sin entregas


def _cantidad_texto(numero):
    """Decimal → texto sin ceros de más ni exponente: Decimal("8.000") → "8"."""
    if numero == 0:
        return "0"
    return format(numero.normalize(), "f")


def cantidades_del_expediente(exp):
    """Suma por posición de los ítems de los remitos que no son del equipo en comodato."""
    datos = exp.get("datos")
    if isinstance(datos, str):
        datos = _datos_de(exp)
    cantidades = _cantidades_de_remitos(datos or {})
    if cantidades:
        return cantidades
    # Meses ya facturados sin remitos cargados (p. ej. migrados): el consumo se carga a mano.
    manual = (datos or {}).get("consumo_manual")
    for pos, cantidad in (manual.items() if isinstance(manual, dict) else []):
        try:
            cantidades[int(pos)] = _cantidad(cantidad)
        except (TypeError, ValueError):
            continue
    return cantidades


def _renglones_del_remito(remito):
    """[{pos, cantidad}] de un remito, en el orden de los renglones; sin los ítems sin cantidad."""
    renglones = {}
    for item in remito.get("items") or []:
        try:
            pos, cantidad = int(item.get("pos")), _cantidad(item.get("cantidad"))
        except (TypeError, ValueError, ErrorValidacion):
            continue
        renglones[pos] = renglones.get(pos, Decimal(0)) + cantidad
    return [{"pos": pos, "cantidad": _cantidad_texto(c)} for pos, c in sorted(renglones.items()) if c]


def _cantidades_de_remitos(datos):
    cantidades = {}
    for remito in datos.get("remitos") or []:
        if remito.get("es_equipo_comodato"):
            continue
        for item in remito.get("items") or []:
            try:
                pos = int(item.get("pos"))
            except (TypeError, ValueError):
                continue
            cantidades[pos] = cantidades.get(pos, Decimal(0)) + _cantidad(item.get("cantidad"))
    return cantidades


def _fin_vigencia(oc):
    hasta = oc.get("vig_hasta")
    prorroga = oc.get("prorroga")
    try:
        if prorroga and (not hasta or util.fecha_desde_texto(prorroga) > util.fecha_desde_texto(hasta)):
            return prorroga
    except ValueError:
        pass
    return hasta


def periodos_de_vigencia(oc):
    """Períodos AAAA-MM de la vigencia de la OC (según su día de inicio); [] si falta el inicio o el fin."""
    desde, hasta = oc.get("vig_desde"), _fin_vigencia(oc)
    if not desde or not hasta:
        return []
    dia = int(oc.get("dia_inicio_periodo") or 1)
    primero = util.periodo_de_fecha(util.fecha_desde_texto(desde), dia).periodo
    ultimo = util.periodo_de_fecha(util.fecha_desde_texto(hasta), dia).periodo
    periodos = []
    anio, mes = (int(p) for p in primero.split("-"))
    while "%04d-%02d" % (anio, mes) <= ultimo:
        periodos.append("%04d-%02d" % (anio, mes))
        anio, mes = (anio + 1, 1) if mes == 12 else (anio, mes + 1)
    return periodos


def _validado_por_renglon(con, numero, efector=None):
    """{pos: {período: cantidad}} de los expedientes no anulados de la OC (de un efector, si se indica)."""
    resultado = {}
    sql = "SELECT periodo, datos FROM expediente WHERE oc = ? AND estado <> 'ANULADO'"
    valores = [numero]
    if efector:
        sql += " AND efector = ?"
        valores.append(efector)
    filas = con.execute(sql + " ORDER BY periodo, id", valores)
    for fila in filas:
        periodo = fila["periodo"] or SIN_PERIODO
        for pos, cantidad in cantidades_del_expediente({"datos": fila["datos"]}).items():
            por_periodo = resultado.setdefault(pos, {})
            por_periodo[periodo] = por_periodo.get(periodo, Decimal(0)) + cantidad
    return resultado


def _consumo(con, oc, efector=None):
    """Consumo por renglón; con `efector` (OC centralizada), solo sus validaciones y su cantidad de cada renglón."""
    renglones = [dict(f) for f in con.execute("SELECT * FROM renglon WHERE oc = ? ORDER BY pos", (oc["numero"],))]
    validados = _validado_por_renglon(con, oc["numero"], efector)
    umbral = Decimal(str(db.leer_parametros(con).get("umbral_por_agotarse_pct", 85)))
    meses_vigencia = len(periodos_de_vigencia(oc)) or 1
    filas = []
    for r in renglones:
        con_desglose = r.get("desglose_cantidad") not in (None, "")
        cantidad_oc = _cantidad(r["desglose_cantidad"] if con_desglose else r["cantidad"])
        if efector:
            cantidad_oc = cantidad_de_efector(r, efector, cantidad_oc)
            if cantidad_oc == 0 and not validados.get(r["pos"]):
                continue  # renglón de otro efector (por ejemplo, Líderes)
        unidad = (r.get("desglose_unidad") if con_desglose else r.get("unidad")) or ""
        previo = Decimal(0) if efector else _cantidad(r.get("consumo_previo"))
        por_periodo = validados.get(r["pos"], {})
        validado = sum(por_periodo.values(), Decimal(0))
        saldo = cantidad_oc - previo - validado
        if con_desglose and unidad == "MES":
            ideal = Decimal(1)
        else:
            ideal = (cantidad_oc / meses_vigencia).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if cantidad_oc > 0:
            pct = int(((previo + validado) * 100 / cantidad_oc).to_integral_value(rounding=ROUND_HALF_UP))
        else:
            pct = 0
        filas.append({
            "pos": r["pos"],
            "descripcion": r.get("descripcion") or "",
            "cantidad_oc": _cantidad_texto(cantidad_oc),
            "unidad": unidad,
            "consumo_previo": _cantidad_texto(previo),
            "validado": _cantidad_texto(validado),
            "saldo": _cantidad_texto(saldo),
            "ideal_mes": _cantidad_texto(ideal),
            "pct_consumido": pct,
            "por_agotarse": cantidad_oc > 0 and (saldo < ideal or pct >= umbral),
            "agotado": cantidad_oc > 0 and saldo <= 0,
            "por_periodo": {p: _cantidad_texto(c) for p, c in sorted(por_periodo.items())},
        })
    return filas


def disponible_por_renglon(con, exp):
    """{pos: cantidad} que el expediente puede consumir de cada renglón con cantidad: el saldo de la OC más lo que ya
    consume el propio expediente (en una centralizada, lo del efector)."""
    if not exp.get("oc") or exp.get("estado") == "ANULADO":
        return {}
    oc = db.leer_fila(con, "oc", {"numero": exp["oc"]})
    if oc is None:
        return {}
    efector = exp.get("efector") if exp.get("tipo") == "CENTRALIZADA" else None
    propias = cantidades_del_expediente(exp)
    return {f["pos"]: _cantidad(f["saldo"]) + propias.get(f["pos"], Decimal(0))
            for f in _consumo(con, oc, efector) if _cantidad(f["cantidad_oc"]) > 0}


def _controlar_excedente(con, actual, contenido):
    """No deja que el expediente consuma de un renglón más de lo que queda. Solo controla los renglones cuya cantidad sube:
    corregir hacia abajo siempre se puede (aunque el renglón ya esté excedido por datos viejos)."""
    antes = cantidades_del_expediente(actual)
    despues = cantidades_del_expediente({"datos": contenido})
    subas = {pos: c for pos, c in despues.items() if c > antes.get(pos, Decimal(0))}
    if not subas:
        return
    disponible = disponible_por_renglon(con, actual)
    descripciones = {f["pos"]: f["descripcion"] or "" for f in con.execute(
        "SELECT pos, descripcion FROM renglon WHERE oc = ?", (actual["oc"],))} if actual.get("oc") else {}
    excesos = []
    for pos, cantidad in sorted(subas.items()):
        if actual.get("oc") and pos not in descripciones:
            excesos.append("la OC %s no tiene el renglón %d" % (actual["oc"], pos))
        elif pos in disponible and cantidad > disponible[pos]:
            excesos.append("en el renglón %d (%s) el expediente sumaría %s y quedan %s" % (
                pos, descripciones[pos][:40], _cantidad_texto(cantidad), _cantidad_texto(max(disponible[pos], Decimal(0)))))
    if excesos:
        raise ErrorNegocio("No se puede guardar: %s. Revisá las cantidades del remito." % "; ".join(excesos))


def oc_cerrada(con, oc, efector=None):
    """La OC terminó: cerrada en SAP, o todos sus renglones con cantidad consumidos (saldo 0). Con `efector` (centralizada),
    lo de ese efector. Una OC cerrada no reclama meses sin validar ni avisa que vence o se agota."""
    if oc.get("cerrada_sap"):
        return True
    filas = [f for f in _consumo(con, oc, efector) if _cantidad(f["cantidad_oc"]) > 0]
    return bool(filas) and all(f["agotado"] for f in filas)


# Estados de un mes sin validación que dejan de reclamarse cuando la OC está cerrada.
_ESTADOS_QUE_RECLAMAN = ("atrasado", "pendiente_en_plazo", "pendiente", "sin_iniciar")


def consumo_por_renglon(con, oc):
    """Cantidad de la OC, consumo previo, validado, saldo, ideal por mes y alerta de agotamiento por renglón."""
    if not isinstance(oc, dict):
        oc = _leer_oc(con, oc)
    return _consumo(con, oc)


def _grilla_desde(oc, filas):
    periodos = periodos_de_vigencia(oc)
    if not periodos:
        columnas = [COLUMNA_UNICA]
    else:
        # un consumo fuera de la vigencia (o sin período) también se muestra, en su propia columna
        con_consumo = {p for f in filas for p in f["por_periodo"]}
        columnas = sorted((set(periodos) | con_consumo) - {SIN_PERIODO})
        if SIN_PERIODO in con_consumo:
            columnas.append(SIN_PERIODO)
    resultado = []
    for f in filas:
        if columnas == [COLUMNA_UNICA]:
            celdas = {COLUMNA_UNICA: f["validado"]}
        else:
            celdas = {p: f["por_periodo"].get(p, "0") for p in columnas}
        resultado.append({
            "pos": f["pos"], "descripcion": f["descripcion"], "cantidad_oc": f["cantidad_oc"], "unidad": f["unidad"],
            "celdas": celdas, "saldo": f["saldo"], "por_agotarse": f["por_agotarse"], "agotado": f["agotado"],
        })
    return {"periodos": columnas, "filas": resultado}


def grilla(con, oc):
    """Grilla renglón × período: una columna por período de la vigencia (sin fin de vigencia → una sola, "unica")."""
    if not isinstance(oc, dict):
        oc = _leer_oc(con, oc)
    return _grilla_desde(oc, _consumo(con, oc))


def consumo_oc(con, numero, efector=None):
    """Renglones con su consumo y la grilla, para GET /api/oc/<numero>/consumo (?efector= en las centralizadas)."""
    oc = _leer_oc(con, numero)
    efector = efector if efector in EFECTORES else None
    filas = _consumo(con, oc, efector)
    return {"renglones": filas, "grilla": _grilla_desde(oc, filas), "efector": efector}


# --- Contexto de controles -------------------------------------------------

def contexto_controles(con, id_expediente):
    """Todo lo que los controles necesitan, leído una sola vez (los controles no leen la base)."""
    expediente = obtener_expediente(con, id_expediente)
    oc = proveedor = None
    renglones, consumo, otros_oc = [], [], []
    if expediente.get("oc"):
        ficha = ficha_oc(con, expediente["oc"])
        oc, proveedor, renglones = ficha["oc"], ficha["proveedor"], ficha["renglones"]
        consumo = _consumo(con, oc)
        otros_oc = [
            dict(f) for f in con.execute(
                "SELECT id, estado, periodo, factura FROM expediente WHERE oc = ? AND id <> ? AND estado <> 'ANULADO' "
                "ORDER BY id", (oc["numero"], expediente["id"]),
            )
        ]
    otros_proveedor = []
    if expediente.get("sap"):
        otros_proveedor = [
            {"id": f["id"], "tipo": f["tipo"], "estado": f["estado"], "periodo": f["periodo"], "factura": f["factura"],
             "fecha_factura": (_datos_de(dict(f)).get("factura") or {}).get("fecha") or ""}
            for f in con.execute(
                "SELECT id, tipo, estado, periodo, factura, datos FROM expediente WHERE sap = ? AND id <> ? "
                "AND estado <> 'ANULADO' AND factura <> '' ORDER BY id", (expediente["sap"], expediente["id"]),
            )
        ]
    sii_portal = None
    if expediente.get("factura") and proveedor and proveedor.get("cuit"):
        sii_portal = buscar_sii_factura(con, proveedor["cuit"], expediente["factura"])
    return {
        "expediente": expediente,
        "oc": oc,
        "proveedor": proveedor,
        "renglones": renglones,
        "consumo": consumo,
        "parametros": db.leer_parametros(con),
        "otros_de_la_oc": otros_oc,
        "otros_del_proveedor": otros_proveedor,
        "sii_portal": sii_portal,
    }


controles.registrar_armador(contexto_controles)


# --- Notas aclaratorias ----------------------------------------------------

def guardar_nota(con, id_expediente, version, codigo, referencia, texto):
    """Agrega o reemplaza la nota aclaratoria de un control salvable (misma clave = código + referencia)."""
    version = _version(version)
    if codigo == "importe_factura":
        raise ErrorNegocio("Un error de importe no se salva con nota aclaratoria.")
    if codigo not in controles.NOTAS:
        raise ErrorNegocio("Ese control no admite nota aclaratoria.")
    if not isinstance(texto, str) or not texto.strip():
        raise ErrorValidacion("Escribí el texto de la nota aclaratoria.")
    if referencia is not None and not isinstance(referencia, (str, int)):
        raise ErrorValidacion("La referencia de la nota no es válida.")
    referencia = "" if referencia is None else str(referencia)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        contenido = _datos_de(actual)
        notas = [
            n for n in contenido["notas_aclaratorias"]
            if (n.get("codigo"), "" if n.get("referencia") is None else str(n.get("referencia"))) != (codigo, referencia)
        ]
        notas.append({
            "codigo": codigo, "referencia": referencia, "texto": texto.strip(),
            "usuario": db.usuario_actual(), "fecha": db.ahora_utc(),
        })
        contenido["notas_aclaratorias"] = notas
        contenido["historial"].append(_entrada_historial("NOTA_ACLARATORIA", actual["estado"]))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


# --- Textos del expediente -------------------------------------------------

def contexto_textos(con, id_expediente):
    """Datos que necesitan los generadores de `gestor.textos` (que son puros)."""
    exp = obtener_expediente(con, id_expediente)
    datos = exp["datos"]
    parametros = db.leer_parametros(con)
    oc = db.leer_fila(con, "oc", {"numero": exp["oc"]}) if exp.get("oc") else None
    remitos = datos.get("remitos") or []
    equipo = next((r["numero"] for r in remitos if r.get("es_equipo_comodato")), None)
    primera = True
    if oc is not None:
        fila = con.execute(
            "SELECT COUNT(*) FROM expediente WHERE oc = ? AND id <> ? AND estado IN (%s)"
            % ", ".join("?" * len(controles.ESTADOS_VALIDADOS)),
            (oc["numero"], exp["id"]) + controles.ESTADOS_VALIDADOS,
        ).fetchone()
        primera = fila[0] == 0
    factura = datos.get("factura") or {}
    return {
        "efector": exp["efector"],
        "parametros_efector": (parametros.get("efectores") or {}).get(exp["efector"], {}),
        "sigla": ((parametros.get("efectores") or {}).get(exp["efector"]) or {}).get("sigla") or exp["efector"],
        "limite_texto_sap": int(parametros.get("limite_texto_sap", 50)),
        "destino": ((parametros.get("efectores") or {}).get(exp["efector"]) or {}).get("destino", ""),
        "nota_comodato": parametros.get("nota_comodato", ""),
        "sap": exp["sap"],
        "razon": exp.get("razon_social") or "",
        "oc": exp.get("oc") or "",
        "factura": factura.get("numero") or "",
        "centavos": factura.get("centavos"),
        "periodo": exp.get("periodo"),
        "periodo_desde": exp.get("periodo_desde"),
        "periodo_hasta": exp.get("periodo_hasta"),
        "dia_inicio": (dia_inicio_centralizada(oc) if exp.get("tipo") == "CENTRALIZADA" else dia_inicio_de(oc)) if oc else 1,
        "remitos": [r["numero"] for r in remitos if not r.get("es_equipo_comodato")],
        "remitos_detalle": [
            {"numero": r["numero"], "fecha": r.get("fecha"),
             "renglones": _renglones_del_remito(r)}
            for r in remitos if not r.get("es_equipo_comodato")],
        "remito_equipo": equipo,
        "fecha_base_remitos": max(
            (fecha_base(r) for r in remitos if not r.get("es_equipo_comodato") and fecha_base(r)), default=None),
        "cantidades": [
            {"pos": pos, "cantidad": _cantidad_texto(cantidad)}
            for pos, cantidad in sorted(cantidades_del_expediente(exp).items())
        ],
        "orden_remito_equipo": (datos.get("gde") or {}).get("orden_remito_equipo") or None,
        "comodato": bool(oc["comodato"]) if oc else False,
        "primera_validacion": primera,
        "tipo_oc": oc["tipo"] if oc else "",
        "objeto": oc["objeto"] if oc else "",
        "articulo": oc["objeto_articulo"] if oc else "",
        "concepto_corto": oc["concepto_corto"] if oc else "",
        "expediente": (datos.get("gde") or {}).get("expediente") or "",
        "expediente_contratacion": oc["expediente_contratacion"] if oc else "",
        "ca": oc["ca"] if oc else "",
        "tipo_expediente": exp["tipo"],
        "procedimiento": (datos.get("correctivo") or {}).get("procedimiento") or "",
        "objeto_correctivo": (datos.get("correctivo") or {}).get("objeto_correctivo") or "",
        "presupuestos": (datos.get("correctivo") or {}).get("presupuestos") or [],
        "monto_convalidado": (datos.get("correctivo") or {}).get("monto_convalidado"),
        "importe_renglon_correctivo": _importe_renglon_correctivo(con, oc["numero"]) if oc else None,
        "leyenda_cv": (oc["leyenda_cv"] or "").strip() if oc else "",
        "doc_requerida_central": _lista_json(oc["doc_requerida_central"]) if oc else [],
        "fecha_factura": factura.get("fecha") or "",
        "fecha_ingreso_sii": (datos.get("sii") or {}).get("fecha_ingreso") or "",
        "eventual": _eventual_para_textos(con, exp, oc, remitos) if exp["tipo"] == "EVENTUAL" else {},
    }


def textos_del_expediente(con, id_expediente):
    """Carátula y referencias GDE (los pasos 17 y 19 agregan más claves)."""
    ctx = contexto_textos(con, id_expediente)
    if ctx["tipo_expediente"] == "EVENTUAL":
        # el eventual puede no tener OC ni remitos: carátula propia y referencias opcionales
        resultado = {"caratula": textos.caratula_eventual(ctx)}
        try:
            resultado["referencias"] = textos.referencias(ctx)
        except textos.TextoIncompleto as error:
            resultado["referencias"] = []
            resultado["referencias_error"] = str(error)
        try:
            resultado["solicitud_pago_eventual"] = textos.solicitud_pago_eventual(ctx)
        except textos.TextoIncompleto as error:
            resultado["solicitud_pago_eventual_error"] = str(error)
    else:
        resultado = {"caratula": textos.caratula(ctx), "referencias": textos.referencias(ctx)}
    try:
        resultado["autorizacion"] = textos.autorizacion(ctx)
    except textos.TextoIncompleto as error:
        resultado["autorizacion_error"] = str(error)
    try:
        resultado["sap"] = textos.textos_sap(ctx, ctx["limite_texto_sap"])
    except textos.TextoIncompleto as error:
        resultado["sap_error"] = str(error)
    if ctx["comodato"] and ctx["primera_validacion"] and ctx["remito_equipo"]:
        try:
            resultado["constancia_comodato"] = textos.constancia_comodato(ctx)
        except textos.TextoIncompleto as error:
            resultado["constancia_comodato_error"] = str(error)
    if ctx["tipo_expediente"] == "CENTRALIZADA":
        try:
            resultado["nota_central"] = textos.nota_central(ctx)
        except textos.TextoIncompleto as error:
            resultado["nota_central_error"] = str(error)
    if ctx["tipo_expediente"] == "CORRECTIVO":
        resultado["correctivo"] = _resumen_correctivo(con, ctx)
        for clave, generador in (("referencia_correctivo", textos.referencia_correctivo),
                                 ("informe_economico", textos.informe_economico)):
            try:
                resultado[clave] = generador(ctx)
            except textos.TextoIncompleto as error:
                resultado[clave + "_error"] = str(error)
    return resultado


# Datos para caratular en GDE (los mismos para HBI y CASPH); se editan en Configuración (parámetro `caratulacion`).
CARATULACION = {"codigo_tramite": "PAMI00058", "mail": "contablehbi@pami.org.ar", "numero": "37549700", "oficina": "contable"}
PARAMETROS_POR_DEFECTO = {"caratulacion": CARATULACION, "areas_responsables": AREAS_RESPONSABLES, "layouts_entrega": []}


def datos_caratulacion(parametros):
    guardados = parametros.get("caratulacion")
    return dict(CARATULACION, **(guardados if isinstance(guardados, dict) else {}))


def textos_del_tramite(con, id_expediente):
    """Lo que muestran los pasos del trámite (CV, ingreso en SAP, caratulación, GDE, factura en SAP, autorización).

    A diferencia de `textos_del_expediente`, no falla si falta algo: cada parte que todavía no se puede armar viene como
    `<clave>_error` con el motivo, porque los primeros pasos se hacen antes de tener la factura.
    """
    ctx = contexto_textos(con, id_expediente)
    resultado = {"caratulacion": datos_caratulacion(db.leer_parametros(con)), "referencias": []}
    generadores = [("referencia_cv", textos.referencia_cv), ("entrada_sap", textos.entrada_sap),
                   ("factura_sap", lambda c: textos.factura_sap(c, c["limite_texto_sap"])),
                   ("caratula", textos.caratula), ("referencias", textos.referencias), ("autorizacion", textos.autorizacion)]
    if ctx["comodato"] and ctx["primera_validacion"] and ctx["remito_equipo"]:
        generadores.append(("constancia_comodato", textos.constancia_comodato))
    for clave, generador in generadores:
        try:
            resultado[clave] = generador(ctx)
        except textos.TextoIncompleto as error:
            resultado[clave + "_error"] = str(error)
    return resultado


# --- Documentos Word -------------------------------------------------------

def _texto_periodo_cv(ctx):
    """"agosto 2026" (mes calendario) o "17/10/2026 al 16/11/2026" (período específico)."""
    if int(ctx.get("dia_inicio") or 1) == 1:
        anio, mes = (int(p) for p in ctx["periodo"].split("-"))
        return ("%s %04d" % (util.MESES[mes - 1], anio)).upper()  # en el CV el mes va en mayúsculas: «SEPTIEMBRE 2026»
    return "%s al %s" % (util.ddmmaaaa(util.fecha_desde_texto(ctx["periodo_desde"])),
                         util.ddmmaaaa(util.fecha_desde_texto(ctx["periodo_hasta"])))


def _consumido_antes(con, exp):
    """{pos: cantidad} de los expedientes de la misma OC anteriores a éste (por período; a igual período, por número)."""
    total = {}
    sql = "SELECT id, periodo, datos FROM expediente WHERE oc = ? AND id <> ? AND estado <> 'ANULADO'"
    valores = [exp["oc"], exp["id"]]
    if exp.get("tipo") == "CENTRALIZADA":
        sql += " AND efector = ?"  # cada efector consume lo suyo de la OC centralizada
        valores.append(exp["efector"])
    for fila in con.execute(sql, valores):
        if fila["periodo"] and exp.get("periodo"):
            anterior = (fila["periodo"], fila["id"]) < (exp["periodo"], exp["id"])
        else:
            anterior = fila["id"] < exp["id"]
        if not anterior:
            continue
        for pos, cantidad in cantidades_del_expediente({"datos": fila["datos"]}).items():
            total[pos] = total.get(pos, Decimal(0)) + cantidad
    return total


def _con_mayuscula(texto):
    """El objeto en el CV es una oración: primera letra en mayúscula (el resto queda como está)."""
    return texto[:1].upper() + texto[1:]


def _nombre_docx(referencia):
    return textos.nombre_archivo(referencia)[:-len(".pdf")] + ".docx"


def datos_cv(con, id_expediente):
    """Datos ya formateados para `docx_gen.generar_cv`, la plantilla del efector y el nombre del archivo."""
    ctx = contexto_textos(con, id_expediente)
    if not ctx["oc"]:
        raise textos.TextoIncompleto("El expediente no tiene OC: no se puede armar el certificado de validación.")
    if not (ctx["objeto"] or "").strip():
        raise textos.TextoIncompleto("Falta el objeto de la contratación en la OC %s" % ctx["oc"])
    if not ctx["periodo"]:
        raise textos.TextoIncompleto("Falta cargar el período validado.")
    if not ctx["remitos"]:
        raise textos.TextoIncompleto("Falta cargar al menos un remito.")
    exp = obtener_expediente(con, id_expediente)
    oc = _leer_oc(con, ctx["oc"])
    renglones = {int(r["pos"]): dict(r) for r in con.execute("SELECT * FROM renglon WHERE oc = ?", (oc["numero"],))}
    cantidades = cantidades_del_expediente(exp)
    # «Fecha de Entrega»: en un servicio, el último día del período validado (octubre → 31/10; del 9/10 al 8/11 → 8/11);
    # en bienes y provisiones, la fecha de firma del remito si la tiene y, si no, la del remito.
    fin_periodo = (util.ddmmaaaa(util.fecha_desde_texto(ctx["periodo_hasta"]))
                   if oc["tipo"] == "SERVICIO" and ctx.get("periodo_hasta") else None)
    # Con varios remitos va una sola fecha por renglón: la última en que se entregó.
    fechas = {}
    for remito in exp["datos"]["remitos"]:
        fecha_remito = remito.get("fecha_firma") or remito.get("fecha")
        if remito.get("es_equipo_comodato") or not (fecha_remito or fin_periodo):
            continue
        for item in remito.get("items") or []:
            try:
                pos = int(item.get("pos"))
            except (TypeError, ValueError):
                continue
            if item.get("cantidad") not in (None, "") and _cantidad(item.get("cantidad")) == 0:
                continue  # el renglón figura en el remito pero no se entregó
            fecha = util.fecha_desde_texto(fecha_remito) if fecha_remito else None
            if fecha is not None and (pos not in fechas or fecha > fechas[pos]):
                fechas[pos] = fecha
            fechas.setdefault(pos, None)
    previos = _consumido_antes(con, exp)
    # Centralizada: el certificado es del efector, con su cantidad de cada renglón (y sin los renglones de otro efector).
    del_efector = exp["efector"] if oc.get("centralizada") else None
    filas, completa = [], True
    for pos, renglon in sorted(renglones.items()):
        con_desglose = renglon.get("desglose_cantidad") not in (None, "")
        cantidad_oc = _cantidad(renglon["desglose_cantidad"] if con_desglose else renglon["cantidad"])
        entregada = cantidades.get(pos, Decimal(0))
        if del_efector:
            cantidad_oc = cantidad_de_efector(renglon, del_efector, cantidad_oc)
            if cantidad_oc == 0 and entregada == 0:
                continue
        if entregada != cantidad_oc:
            completa = False
        fecha = fin_periodo if (fin_periodo and pos in fechas) else (util.ddmmaaaa(fechas[pos]) if fechas.get(pos) else "")
        subrenglones = subrenglones_de(renglon)
        if subrenglones:
            # Con subrenglones (1-10, 1-20…) va uno por fila; lo entregado se asigna en orden: se completa el primero y
            # después el siguiente (por ejemplo 2026 en el 1-10 y 2027 en el 1-20).
            ya_usado = _cantidad(renglon.get("consumo_previo")) + previos.get(pos, Decimal(0))
            resto = entregada
            for k, sub in enumerate(subrenglones):
                capacidad = _cantidad(sub.get("cantidad"))
                libre = max(Decimal(0), capacidad - max(Decimal(0), ya_usado))
                ya_usado -= capacidad
                toma = min(libre, resto) if k < len(subrenglones) - 1 else resto
                resto -= toma
                filas.append({
                    "renglon": "%d-%s" % (pos, sub.get("pos")),
                    "descripcion": sub.get("descripcion") or renglon.get("descripcion") or "",
                    "cantidad_oc": _cantidad_texto(capacidad),
                    "cantidad_entregada": _cantidad_texto(toma) if toma else SIN_ENTREGA_CV,
                    "fecha_entrega": fecha if toma else SIN_ENTREGA_CV,
                })
            continue
        # Van todos los renglones de la OC, también los que no tuvieron entregas (con «-»); sin la unidad.
        filas.append({
            "renglon": str(pos),
            "descripcion": renglon.get("descripcion") or "",
            "cantidad_oc": _cantidad_texto(cantidad_oc),
            "cantidad_entregada": _cantidad_texto(entregada) if entregada else SIN_ENTREGA_CV,
            "fecha_entrega": fecha if entregada else SIN_ENTREGA_CV,
        })
    hasta = util.fecha_desde_texto(ctx["periodo_hasta"]) if ctx.get("periodo_hasta") else None
    hoy = util.fecha_desde_texto(db.ahora_utc()[:10])
    fin_vigencia = _fin_vigencia(oc)
    if oc["tipo"] == "BIEN":
        vigencia = "-"  # adquisición por única vez: la OC no tiene vigencia
    else:
        vigencia = "%s a %s" % (
            util.ddmmaaaa(util.fecha_desde_texto(oc["vig_desde"])) if oc.get("vig_desde") else "—",
            util.ddmmaaaa(util.fecha_desde_texto(fin_vigencia)) if fin_vigencia else "sin fin")
    if oc["tipo"] == "SERVICIO":
        entrega = "Mensual"
    else:
        entrega = "Total" if completa else "Parcial"  # Total: este remito entrega toda la OC
    referencia = textos.referencia_cv(ctx)
    datos = {
        "fecha": max(hoy, hasta) if hasta else hoy,
        "proveedor": ctx["razon"],
        "sap": ctx["sap"],
        "expediente": ctx["expediente_contratacion"],
        "ca": ctx["ca"],
        "oc": ctx["oc"],
        "vigencia": vigencia,
        "rubro": "Servicios" if oc["tipo"] == "SERVICIO" else "Bienes",
        "entrega": entrega,
        "periodo_texto": _texto_periodo_cv(ctx),
        "objeto": _con_mayuscula(ctx["objeto"].strip()),
        "renglones": filas,
        "observacion": ctx["leyenda_cv"] if ctx["tipo_expediente"] == "CENTRALIZADA" else "",
        "remitos": ctx["remitos"],
    }
    plantilla = (ctx["parametros_efector"] or {}).get("plantilla_cv")
    if not plantilla:
        raise textos.TextoIncompleto("Falta la plantilla del CV de %s en la configuración." % ctx["efector"])
    return {"datos": datos, "plantilla": plantilla, "archivo": _nombre_docx(referencia)}


def datos_autorizacion(con, id_expediente):
    """Referencia, cuerpo y nombre del archivo .docx de la autorización de pago."""
    autorizacion = textos.autorizacion(contexto_textos(con, id_expediente))
    autorizacion["archivo"] = _nombre_docx(autorizacion["referencia"])
    return autorizacion


# --- Estados ---------------------------------------------------------------

TRANSICIONES_COMUN = {
    "BORRADOR": ["CONTROLADO"],
    "CONTROLADO": ["EN_FIRMA", "BORRADOR"],
    "EN_FIRMA": ["FIRMADO", "CONTROLADO"],
    "FIRMADO": ["COMPLETO", "ENVIADO"],
    "COMPLETO": ["ENVIADO", "FIRMADO"],  # COMPLETO = con el pase al buzón de Contable; ENVIADO solo por la entrega
    "ENVIADO": ["CONTABILIZADO"],
    "CONTABILIZADO": ["CERRADO"],
}
# Correctivo: nace en RECIBIDO_MANTENIMIENTO y desde CONTROLADO sigue el flujo común (volver atrás va a PARA_FACTURAR).
TRANSICIONES_CORRECTIVO = {
    "RECIBIDO_MANTENIMIENTO": ["INFORME_ECONOMICO"],
    "INFORME_ECONOMICO": ["DEVUELTO"],
    "DEVUELTO": ["PARA_FACTURAR"],
    "PARA_FACTURAR": ["CONTROLADO"],
}
# Pago eventual: flujo propio, nace en ARMADO (la OC puede estar vencida o faltar).
TRANSICIONES_EVENTUAL = {
    "ARMADO": ["EN_DTO_ECONOMICO_CONTABLE"],
    "EN_DTO_ECONOMICO_CONTABLE": ["DEVUELTO"],
    "DEVUELTO": ["CONTABILIZADO"],
    "CONTABILIZADO": ["FINALIZADO"],
}
ESTADO_INICIAL = {"CORRECTIVO": "RECIBIDO_MANTENIMIENTO", "EVENTUAL": "ARMADO"}
ESTADOS_FINALES = ("CERRADO", "ANULADO", "FINALIZADO")


def _transiciones(tipo):
    """Flujo de estados del tipo de expediente."""
    if tipo == "EVENTUAL":
        return TRANSICIONES_EVENTUAL
    if tipo == "CORRECTIVO":
        flujo = dict(TRANSICIONES_COMUN)
        flujo["CONTROLADO"] = ["EN_FIRMA", "PARA_FACTURAR"]
        flujo.update(TRANSICIONES_CORRECTIVO)
        return flujo
    return TRANSICIONES_COMUN


def _estados_de(*flujos):
    return {e for flujo in flujos for origen, destinos in flujo.items() for e in [origen] + list(destinos)}


ESTADOS_CONOCIDOS = tuple(sorted(_estados_de(TRANSICIONES_COMUN, TRANSICIONES_CORRECTIVO, TRANSICIONES_EVENTUAL) | {"PENDIENTE", "ANULADO"}))


def _no_cumple_controlado(con, id_expediente):
    resumen = controles.controlar(con, id_expediente)["resumen"]
    sin_nota = resumen["salvable"] - resumen["salvable_con_nota"]
    if resumen["error"] or sin_nota:
        return "No se puede pasar a CONTROLADO: hay %d errores y %d salvables sin nota." % (resumen["error"], sin_nota)
    return None


def cambiar_estado(con, id_expediente, version, estado, motivo="", fecha_seguimiento=None):
    """Cambia el estado según el flujo del tipo; PENDIENTE pide motivo y fecha de seguimiento y recuerda el estado previo."""
    version = _version(version)
    if not isinstance(estado, str) or estado not in ESTADOS_CONOCIDOS:
        raise ErrorValidacion("Estado desconocido: %s." % estado)
    if estado == "ANULADO":
        raise ErrorNegocio("Para anular usá la opción Anular, que pide el motivo.")
    if estado == "ENVIADO":
        raise ErrorNegocio("Asigná el expediente a una entrega para marcarlo como enviado.")
    motivo = motivo.strip() if isinstance(motivo, str) else ""
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        previo = actual["estado"]
        cambios = {"estado": estado}
        extra = {}
        if estado == "PENDIENTE":
            if previo in ESTADOS_FINALES or previo == "PENDIENTE":
                raise ErrorNegocio("No se puede pasar de %s a PENDIENTE." % previo)
            if not motivo:
                raise ErrorValidacion("Indicá el motivo por el que queda pendiente.")
            seguimiento = _fecha(fecha_seguimiento, "de seguimiento", permitir_vacio=False)
            cambios.update(motivo_pendiente=motivo, fecha_seguimiento=seguimiento)
            extra = {"estado_previo": previo, "motivo": motivo, "fecha_seguimiento": seguimiento}
        else:
            if estado not in _transiciones(actual["tipo"]).get(previo, []):
                raise ErrorNegocio("No se puede pasar de %s a %s." % (previo, estado))
            if estado == "CONTROLADO":
                mensaje = _no_cumple_controlado(con, actual["id"])
                if mensaje:
                    raise ErrorNegocio(mensaje)
        contenido = _datos_de(actual)
        entrada = _entrada_historial("ESTADO", estado)
        entrada.update(extra)
        entrada.setdefault("desde", previo)
        contenido["historial"].append(entrada)
        cambios.update(datos=contenido, actualizado=db.ahora_utc())
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, cambios)
    return obtener_expediente(con, id_expediente)


def reanudar_expediente(con, id_expediente, version):
    """Sale de PENDIENTE y vuelve al estado que tenía antes."""
    version = _version(version)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        if actual["estado"] != "PENDIENTE":
            raise ErrorNegocio("El expediente no está pendiente.")
        contenido = _datos_de(actual)
        previo = next((h.get("estado_previo") for h in reversed(contenido["historial"]) if h.get("estado_previo")), None)
        if previo is None:
            raise ErrorNegocio("No se encontró el estado anterior al pendiente.")
        entrada = _entrada_historial("REANUDAR", previo)
        entrada["desde"] = "PENDIENTE"
        contenido["historial"].append(entrada)
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "estado": previo, "motivo_pendiente": "", "fecha_seguimiento": None,
            "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


# --- Números GDE -----------------------------------------------------------

CLAVES_GDE = ("expediente", "caratula", "factura", "sii", "oc_pdf", "remitos", "remito_equipo", "orden_remito_equipo",
              "cv", "vale_hoja", "autorizacion", "constancia", "contabilizacion", "aclaraciones")
MAX_ACLARACIONES = 5


def _aclaraciones(valor):
    """Aclaraciones de la carga en GDE: hasta MAX_ACLARACIONES números IF o PV (las vacías no se guardan)."""
    if valor is None:
        return []
    if not isinstance(valor, list):
        raise ErrorValidacion("Las aclaraciones deben ser una lista de números GDE.")
    numeros = [n for n in (_gde_valido(v) for v in valor) if n]
    if len(numeros) > MAX_ACLARACIONES:
        raise ErrorValidacion("Se pueden cargar hasta %d aclaraciones." % MAX_ACLARACIONES)
    otras = [n for n in numeros if not n.startswith(("IF-", "PV-"))]
    if otras:
        raise ErrorValidacion("Las aclaraciones son IF o PV (revisá %s)." % otras[0])
    return numeros


def _gde_valido(valor):
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return ""
    if not isinstance(valor, str):
        raise ErrorValidacion('El número GDE "%s" no tiene un formato válido.' % valor)
    normalizado = util.normalizar_gde(valor)
    if not util.validar_gde(normalizado):
        raise ErrorValidacion('El número GDE "%s" no tiene un formato válido.' % valor.strip())
    return normalizado


def guardar_gde(con, id_expediente, version, gde):
    """Reemplaza `datos.gde` con los números normalizados; `oc_pdf` vacío se toma de la OC."""
    version = _version(version)
    if not isinstance(gde, dict):
        raise ErrorValidacion("Faltan los números GDE.")
    desconocidas = [c for c in gde if c not in CLAVES_GDE]
    if desconocidas:
        raise ErrorValidacion("No se puede cargar: %s." % ", ".join(sorted(desconocidas)))
    limpio = {}
    for clave in CLAVES_GDE:
        valor = gde.get(clave)
        if clave == "remitos":
            if valor is None:
                valor = {}
            if not isinstance(valor, dict):
                raise ErrorValidacion("Los GDE de los remitos deben ser un objeto número → GDE.")
            limpio[clave] = {str(numero): _gde_valido(g) for numero, g in valor.items() if _gde_valido(g)}
        elif clave == "orden_remito_equipo":
            limpio[clave] = None if valor in (None, "") else _entero(valor, "orden del remito del equipo", minimo=1)
        elif clave == "aclaraciones":
            limpio[clave] = _aclaraciones(valor)
        else:
            limpio[clave] = _gde_valido(valor)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if not limpio["oc_pdf"] and actual.get("oc"):
            oc = db.leer_fila(con, "oc", {"numero": actual["oc"]})
            if oc is not None and oc.get("gde_pdf_oc"):
                limpio["oc_pdf"] = util.normalizar_gde(oc["gde_pdf_oc"])
        contenido = _datos_de(actual)
        contenido["gde"] = limpio
        contenido["historial"].append(_entrada_historial("GDE", actual["estado"]))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


# --- Trámite del expediente común (orden real) ------------------------------------

ACCIONES_TRAMITE = ("cv_en_firma", "cv_firmado", "ingreso_sap", "caratular", "gde", "factura_sap",
                    "autorizacion_en_firma", "autorizacion_firmada", "pase",
                    # desde la tramitación de la entrega
                    "gde_fila", "sin_pase", "factura_doc", "factura_estado",
                    # deshacer un N° GDE cargado por error: vuelve a «en proceso de firma»
                    "cv_sin_firma", "autorizacion_sin_firma")
# Lo que se tramita desde la entrega vale también para los correctivos (que después de facturar siguen el flujo común).
_ACCIONES_ENTREGA = ("gde_fila", "pase", "sin_pase", "factura_doc", "factura_estado")
ESTADOS_FACTURA_SAP = ("PRELIMINAR", "DEFINITIVA")
# IF que tiene que tener el expediente para dar el pase a Contable (en este orden se muestran los que faltan).
IF_DEL_PASE = (("factura", "factura"), ("sii", "carga en SII"), ("remitos", "remitos"), ("remito_equipo", "remito del equipo"),
               ("cv", "certificado de validación"), ("vale_hoja", "vale / hoja de entrada"),
               ("autorizacion", "autorización de pago"), ("contabilizacion", "constancia de contabilización"))


def faltan_if(datos):
    """Claves de `IF_DEL_PASE` que todavía no tienen su N° GDE (los remitos, uno por remito; el del equipo, si hay)."""
    gde = datos.get("gde") or {}
    remitos = datos.get("remitos") or []
    faltan = []
    for clave, _ in IF_DEL_PASE:
        if clave == "remitos":
            por_remito = gde.get("remitos") or {}
            if any(not por_remito.get(r["numero"]) for r in remitos if not r.get("es_equipo_comodato")):
                faltan.append(clave)
        elif clave == "remito_equipo":
            if any(r.get("es_equipo_comodato") for r in remitos) and not gde.get(clave):
                faltan.append(clave)
        elif not gde.get(clave):
            faltan.append(clave)
    return faltan
_MARCAS_TRAMITE = {"cv_en_firma": "cv_en_firma", "ingreso_sap": "ingreso_sap", "factura_sap": "factura_sap"}
_GDE_DE_ACCION = {"cv_firmado": "cv", "autorizacion_firmada": "autorizacion", "pase": "contabilizacion"}
_NOMBRE_GDE = {"cv": "del certificado de validación firmado", "autorizacion": "de la autorización de pago firmada",
               "contabilizacion": "de la constancia de contabilización"}


def _gde_parcial(gde):
    """Números GDE que se cargan en el paso «Carga en GDE»: solo las claves enviadas, normalizadas."""
    if not isinstance(gde, dict) or not gde:
        raise ErrorValidacion("Faltan los números GDE.")
    desconocidas = [c for c in gde if c not in CLAVES_GDE]
    if desconocidas:
        raise ErrorValidacion("No se puede cargar: %s." % ", ".join(sorted(desconocidas)))
    limpio = {}
    for clave, valor in gde.items():
        if clave == "remitos":
            if not isinstance(valor, dict):
                raise ErrorValidacion("Los GDE de los remitos deben ser un objeto número → GDE.")
            limpio[clave] = {str(numero): _gde_valido(g) for numero, g in valor.items() if _gde_valido(g)}
        elif clave == "orden_remito_equipo":
            limpio[clave] = None if valor in (None, "") else _entero(valor, "orden del remito del equipo", minimo=1)
        elif clave == "aclaraciones":
            limpio[clave] = _aclaraciones(valor)
        else:
            limpio[clave] = _gde_valido(valor)
    return limpio


def tramitar(con, id_expediente, version, accion, valores=None):
    """Un paso del trámite del expediente común, con su versión, su evento y el estado que corresponda.

    - `cv_en_firma`, `ingreso_sap`, `factura_sap`: marcas con fecha (`hecho` true/false) en `datos.tramite`.
    - `cv_firmado`: N° GDE del CV firmado.
    - `caratular`: N° de expediente (EX); desde BORRADOR pide los controles en orden y pasa a CONTROLADO.
    - `gde`: números de la carga en GDE (solo las claves enviadas; el resto queda como estaba).
    - `autorizacion_en_firma`: CONTROLADO → EN_FIRMA (pide el EX).
    - `autorizacion_firmada`: N° GDE de la autorización firmada → FIRMADO.
    - `pase`: N° GDE de la constancia de contabilización y pase al buzón de Contable → COMPLETO.
    """
    version = _version(version)
    valores = valores if isinstance(valores, dict) else {}
    if accion not in ACCIONES_TRAMITE:
        raise ErrorValidacion("Paso del trámite desconocido: %s." % accion)
    numero = None
    if accion in _GDE_DE_ACCION:
        numero = _gde_valido(valores.get("gde"))
        if not numero:
            raise ErrorValidacion("Cargá el N° GDE %s." % _NOMBRE_GDE[_GDE_DE_ACCION[accion]])
    elif accion == "caratular":
        numero = _gde_valido(valores.get("expediente"))
        if not numero or not numero.startswith("EX-"):
            raise ErrorValidacion("Cargá el N° de expediente (EX-…).")
    parcial = _gde_parcial(valores.get("gde")) if accion in ("gde", "gde_fila") else None
    documento = contable = None
    if accion == "factura_doc":
        documento = str(valores.get("documento") or "").strip()
        if not re.fullmatch(r"[0-9A-Za-z-]{1,20}", documento):
            raise ErrorValidacion("Cargá el N° de documento de compras de la factura en SAP (solo números).")
        contable = str(valores.get("documento_contable") or "").strip()
        if contable and not re.fullmatch(r"[0-9A-Za-z-]{1,20}", contable):
            raise ErrorValidacion("El N° de documento contable de la factura en SAP va solo con números.")
    if accion == "factura_estado" and valores.get("estado") not in ESTADOS_FACTURA_SAP:
        raise ErrorValidacion("El estado de la factura en SAP es PRELIMINAR o DEFINITIVA.")
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if actual["tipo"] != "COMUN" and not (actual["tipo"] == "CORRECTIVO" and accion in _ACCIONES_ENTREGA):
            raise ErrorNegocio("Este trámite es el de los expedientes comunes.")
        contenido = _datos_de(actual)
        tramite = contenido.setdefault("tramite", {})
        gde = contenido.setdefault("gde", {})
        previo = estado = actual["estado"]
        hoy = db.ahora_utc()[:10]
        if accion in _MARCAS_TRAMITE:
            tramite[_MARCAS_TRAMITE[accion]] = hoy if valores.get("hecho") else None
        elif accion == "cv_firmado":
            gde["cv"] = numero
        elif accion == "caratular":
            if estado == "BORRADOR":
                mensaje = _no_cumple_controlado(con, actual["id"])
                if mensaje:
                    raise ErrorNegocio(mensaje.replace("No se puede pasar a CONTROLADO", "Todavía no se puede caratular"))
                estado = "CONTROLADO"
            gde["expediente"] = numero
        elif accion in ("gde", "gde_fila"):
            if "remitos" in parcial:
                parcial["remitos"] = dict(gde.get("remitos") or {}, **parcial["remitos"])
            if "oc_pdf" in parcial and not parcial["oc_pdf"] and actual.get("oc"):
                oc = db.leer_fila(con, "oc", {"numero": actual["oc"]})
                if oc is not None and oc.get("gde_pdf_oc"):
                    parcial["oc_pdf"] = util.normalizar_gde(oc["gde_pdf_oc"])  # vacío = el PDF de la OC
            gde.update(parcial)
            if accion == "gde_fila" and gde.get("autorizacion") and estado in ("CONTROLADO", "EN_FIRMA"):
                estado = "FIRMADO"  # con el N° de la autorización firmada
        elif accion == "cv_sin_firma":
            gde["cv"] = ""
            tramite["cv_en_firma"] = tramite.get("cv_en_firma") or hoy
        elif accion == "autorizacion_sin_firma":
            if estado == "COMPLETO":
                raise ErrorNegocio("El expediente ya tiene el pase a Contable: primero quitá el pase.")
            gde["autorizacion"] = ""
            if estado == "FIRMADO":
                estado = "EN_FIRMA"
        elif accion == "sin_pase":
            if estado != "COMPLETO":
                raise ErrorNegocio("El expediente no tiene el pase dado.")
            tramite["pase"] = None
            estado = "FIRMADO"
        elif accion == "factura_doc":
            if tramite.get("factura_sap_doc") != documento:
                tramite["factura_sap_estado"] = "PRELIMINAR"
            tramite["factura_sap_doc"] = documento
            if "documento_contable" in valores:
                tramite["factura_sap_doc_contable"] = contable
            tramite["factura_sap"] = tramite.get("factura_sap") or hoy
        elif accion == "factura_estado":
            if not tramite.get("factura_sap_doc"):
                raise ErrorNegocio("Primero cargá el N° de documento de la factura en SAP.")
            tramite["factura_sap_estado"] = valores["estado"]
        elif accion == "autorizacion_en_firma":
            if not gde.get("expediente"):
                raise ErrorNegocio("Primero cargá el N° de expediente en la caratulación.")
            if estado != "CONTROLADO":
                raise ErrorNegocio("La autorización se pone en firma con el expediente caratulado (estado actual: %s)." % estado)
            estado = "EN_FIRMA"
        elif accion == "autorizacion_firmada":
            if estado not in ("CONTROLADO", "EN_FIRMA", "FIRMADO", "COMPLETO"):
                raise ErrorNegocio("Primero caratulá el expediente.")
            gde["autorizacion"] = numero
            if estado in ("CONTROLADO", "EN_FIRMA"):
                estado = "FIRMADO"
        elif accion == "pase":
            if estado not in ("FIRMADO", "COMPLETO"):
                raise ErrorNegocio("El pase se da con la autorización de pago firmada (estado actual: %s)." % estado)
            gde["contabilizacion"] = numero
            faltan = faltan_if(contenido)
            if faltan:
                nombres = dict(IF_DEL_PASE)
                raise ErrorNegocio("Para dar el pase faltan los N° GDE de: %s." % ", ".join(nombres[c] for c in faltan))
            tramite["pase"] = tramite.get("pase") or hoy
            estado = "COMPLETO"
        entrada = _entrada_historial(accion.upper(), estado)
        if estado != previo:
            entrada["desde"] = previo
        contenido["historial"].append(entrada)
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "estado": estado, "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


def guardar_carpeta(con, id_expediente, version, carpeta):
    """Ruta de la carpeta con la documentación del expediente (`datos.carpeta`); vacía la borra."""
    version = _version(version)
    if carpeta is not None and not isinstance(carpeta, str):
        raise ErrorValidacion("La carpeta debe ser una ruta.")
    ruta = (carpeta or "").strip().strip('"').strip()  # «Copiar como ruta» de Windows la trae entre comillas
    if len(ruta) > 500:
        raise ErrorValidacion("La ruta de la carpeta es demasiado larga.")
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        contenido = _datos_de(actual)
        contenido["carpeta"] = ruta
        contenido["historial"].append(_entrada_historial("CARPETA", actual["estado"]))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


def dentro_de_permitidas(ruta, permitidas):
    """En el modo servidor solo se leen carpetas dentro de las permitidas (`carpetas_permitidas` de servidor.json):
    así nadie puede pedirle al servidor que liste o lea otras carpetas del disco."""
    try:
        real = Path(ruta).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    for raiz in permitidas or ():
        try:
            real.relative_to(Path(raiz).resolve())
            return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False


def carpeta_para_abrir(con, id_expediente, permitidas=None):
    """Ruta guardada del expediente, si existe como carpeta en esta PC (si no, avisa por qué no se puede abrir).
    Con `permitidas` (modo servidor) tiene que estar dentro de alguna de esas carpetas."""
    ruta = (obtener_expediente(con, id_expediente)["datos"].get("carpeta") or "").strip()
    if not ruta:
        raise ErrorNegocio("El expediente no tiene cargada la carpeta de la documentación.")
    if permitidas is not None and not dentro_de_permitidas(ruta, permitidas):
        raise ErrorNegocio("En el servidor solo se leen las carpetas habilitadas por la administradora (%s); %s no está "
                           "entre ellas." % (", ".join(permitidas) or "ninguna todavía", ruta))
    if not Path(ruta).is_dir():
        raise ErrorNegocio("La carpeta %s no existe en esta PC (o no hay acceso a ella)." % ruta)
    return ruta


def pdfs_de_carpeta(con, id_expediente, permitidas=None):
    """PDF de la carpeta del expediente (y de sus subcarpetas directas), como rutas relativas, los más nuevos primero."""
    raiz = Path(carpeta_para_abrir(con, id_expediente, permitidas))
    encontrados = []
    for patron in ("*.pdf", "*/*.pdf"):
        for archivo in raiz.glob(patron):
            if archivo.is_file():
                encontrados.append((archivo.stat().st_mtime, archivo.relative_to(raiz).as_posix()))
    for patron in ("*.PDF", "*/*.PDF"):  # en Windows glob no distingue mayúsculas; en otros sistemas sí
        for archivo in raiz.glob(patron):
            nombre = archivo.relative_to(raiz).as_posix()
            if archivo.is_file() and all(nombre != n for _, n in encontrados):
                encontrados.append((archivo.stat().st_mtime, nombre))
    return [nombre for _, nombre in sorted(encontrados, key=lambda x: (-x[0], x[1]))]


def pdf_de_carpeta(con, id_expediente, nombre, permitidas=None):
    """Contenido de un PDF de la carpeta del expediente; solo uno de los que lista `pdfs_de_carpeta`."""
    if nombre not in pdfs_de_carpeta(con, id_expediente, permitidas):
        raise ErrorNegocio("El archivo %s no está en la carpeta del expediente." % nombre)
    return (Path(carpeta_para_abrir(con, id_expediente, permitidas)) / nombre).read_bytes()


def guardar_consumo_manual(con, id_expediente, version, cantidades):
    """Consumo de un mes ya facturado que no tiene remitos cargados: {pos: cantidad} por renglón de la OC.

    Solo para expedientes sin cantidades en sus remitos (si las tiene, el consumo sale de ahí). Cantidad vacía o 0 no se guarda.
    """
    version = _version(version)
    if not isinstance(cantidades, dict):
        raise ErrorValidacion("Faltan las cantidades consumidas por renglón.")
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if not actual.get("oc"):
            raise ErrorNegocio("El expediente %s no tiene OC: no hay renglones para cargarle consumo." % actual["id"])
        contenido = _datos_de(actual)
        if _cantidades_de_remitos(contenido):
            raise ErrorNegocio("El expediente %s ya tiene el consumo de sus remitos; se corrige desde el paso 2." % actual["id"])
        posiciones = {f["pos"] for f in con.execute("SELECT pos FROM renglon WHERE oc = ?", (actual["oc"],))}
        limpio = {}
        for pos, valor in cantidades.items():
            try:
                pos_int = int(pos)
            except (TypeError, ValueError):
                raise ErrorValidacion("Renglón inválido: %s." % pos) from None
            if pos_int not in posiciones:
                raise ErrorValidacion("La OC %s no tiene el renglón %s." % (actual["oc"], pos_int))
            texto = str(valor if valor is not None else "").strip()
            if not texto:
                continue
            try:
                cantidad = util.a_decimal(texto, decimales=None)
            except (TypeError, ValueError):
                raise ErrorValidacion("Revisá la cantidad del renglón %s: «%s» no es un número." % (pos_int, texto)) from None
            if cantidad < 0:
                raise ErrorValidacion("La cantidad del renglón %s no puede ser negativa." % pos_int)
            if cantidad:
                limpio[str(pos_int)] = str(cantidad)
        contenido["consumo_manual"] = limpio
        contenido["historial"].append(_entrada_historial("CONSUMO_MANUAL", actual["estado"]))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, {
            "datos": contenido, "actualizado": db.ahora_utc(),
        })
    return obtener_expediente(con, id_expediente)


_CAMPOS_FACTURA_REVISION = ("numero", "fecha", "centavos", "cae", "vto_cae", "destinatario", "domicilio",
                            "periodo_desde", "periodo_hasta", "menciona")


def revisar_comprobantes(con, id_expediente, factura=None, sii=None, cuit_emisor=None):
    """Controles de factura y SII sobre lo leído de los PDF (o lo cargado en el paso 3), sin guardar nada.

    Corre los mismos controles del paso 4 (ámbitos factura y sii) y suma lo que solo se ve con los PDF:
    CUIT del emisor y del SII contra el proveedor, y SAP del SII contra el expediente.
    """
    ctx = contexto_controles(con, id_expediente)
    datos = copy.deepcopy(ctx["expediente"].get("datos") or {})
    if isinstance(factura, dict):
        actual = dict(datos.get("factura") or {})
        actual.update({k: v for k, v in factura.items() if k in _CAMPOS_FACTURA_REVISION})
        datos["factura"] = actual
    if isinstance(sii, dict) and sii:
        datos["sii"] = sii
    # Un SII sin ningún dato es como no tenerlo: no se controla (evita «La OC del SII (None)…»).
    sii_cargado = any(v not in (None, "", []) for k, v in (datos.get("sii") or {}).items()
                      if k not in ("faltantes", "fecha_ingreso"))
    if not sii_cargado:
        datos["sii"] = {}
    ctx["expediente"] = dict(ctx["expediente"], datos=datos)
    resultados = [r for r in controles.evaluar(ctx)["resultados"]
                  if r["ambito"] == "factura" or (r["ambito"] == "sii" and sii_cargado)]
    proveedor = ctx.get("proveedor") or {}
    cuit_proveedor = re.sub(r"\D", "", proveedor.get("cuit") or "")

    def extra(codigo, ambito, mensaje):
        resultados.append({"codigo": codigo, "nivel": "error", "ambito": ambito, "mensaje": mensaje, "referencia": None})

    if cuit_emisor and cuit_proveedor and re.sub(r"\D", "", cuit_emisor) != cuit_proveedor:
        extra("cuit_factura", "factura", "El CUIT de la factura (%s) no es el del proveedor %s (%s)."
              % (cuit_emisor, proveedor.get("razon_social") or "", proveedor.get("cuit")))
    datos_sii = datos.get("sii") or {}
    if datos_sii:
        cuit_sii = re.sub(r"\D", "", datos_sii.get("cuit") or "")
        if cuit_sii and cuit_proveedor and cuit_sii != cuit_proveedor:
            extra("cuit_sii", "sii", "El CUIT cargado en el SII (%s) no es el del proveedor (%s)."
                  % (datos_sii.get("cuit"), proveedor.get("cuit")))
        sap = ctx["expediente"].get("sap")
        if datos_sii.get("sap") and sap and util.sap_sin_ceros(datos_sii["sap"]) != util.sap_sin_ceros(sap):
            extra("sap_sii", "sii", "El N° SAP del SII (%s) no es el del proveedor del expediente (%s)." % (datos_sii["sap"], sap))
        letra_factura = None
        try:
            letra_factura = util.normalizar_factura(datos.get("factura", {}).get("numero") or "")[1]
        except ValueError:
            pass
        if letra_factura and datos_sii.get("letra") and datos_sii["letra"] != letra_factura:
            extra("letra_sii", "sii", "En el SII el comprobante es %s y la factura es letra %s."
                  % (datos_sii.get("tipo_comprobante"), letra_factura))
    errores = sum(1 for r in resultados if r["nivel"] == "error")
    parametros = ctx.get("parametros") or {}
    destino = parametros.get("destinatario_factura") or {}
    sii_esperado = parametros.get("sii") or {}
    esperado = {
        "oc": (ctx.get("oc") or {}).get("numero"), "periodo": controles.periodo_sii_esperado(ctx["expediente"]),
        "sap": ctx["expediente"].get("sap"), "cuit": proveedor.get("cuit"), "razon_social": proveedor.get("razon_social"),
        "destinatario": destino.get("nombre", "INSSJP"), "domicilio": destino.get("domicilio", "PERU 169"),
        "area": sii_esperado.get("area"), "tipo_servicio": sii_esperado.get("tipo_servicio"), "concepto": sii_esperado.get("concepto"),
    }
    return {"resultados": resultados, "errores": errores, "esperado": esperado, "sii_cargado": sii_cargado}


# --- Calendario (paso 22) ---------------------------------------------------

# Letra de cada estado de la celda (siempre con letra, no solo color). «Validado» es lo ya enviado: el expediente salió en
# una entrega enviada o, en una centralizada, se mandó la nota. Firmado pero sin enviar es «F».
ESTADOS_CALENDARIO = {
    "fuera": "-", "validado": "V", "firmado": "F", "en_curso": "C", "pendiente_motivo": "P",
    "pendiente_en_plazo": "E", "atrasado": "R", "sin_iniciar": "·",
}
_ESTADO_POR_EXPEDIENTE = {
    "FIRMADO": "firmado", "COMPLETO": "firmado",
    # estados de cierre (migrados o de los circuitos viejos): ya salieron
    "ENVIADO": "validado", "CONTABILIZADO": "validado", "CERRADO": "validado", "FINALIZADO": "validado",
    "BORRADOR": "en_curso", "CONTROLADO": "en_curso", "EN_FIRMA": "en_curso",
    "PENDIENTE": "pendiente_motivo",
    # correctivo y pago eventual
    "RECIBIDO_MANTENIMIENTO": "en_curso", "INFORME_ECONOMICO": "en_curso", "DEVUELTO": "en_curso",
    "PARA_FACTURAR": "en_curso", "ARMADO": "en_curso", "EN_DTO_ECONOMICO_CONTABLE": "en_curso",
}
_PRIORIDAD_CALENDARIO = ("validado", "firmado", "en_curso", "pendiente_motivo")


def _estado_de_expediente_en_calendario(exp):
    """validado si salió en una entrega enviada o es una centralizada con la nota enviada; si no, según su estado."""
    if exp.get("estado_entrega") == "ENVIADA":
        return "validado"
    if exp.get("tipo") == "CENTRALIZADA" and centralizada_enviada(exp):
        return "validado"
    return _ESTADO_POR_EXPEDIENTE.get(exp["estado"], "en_curso")


def _fecha_hoy(hoy):
    if hoy in (None, ""):
        return datetime.now().date()
    try:
        return util.fecha_desde_texto(hoy)
    except ValueError:
        raise ErrorValidacion('La fecha "hoy" no es válida (se espera AAAA-MM-DD).') from None


def _expedientes_por_celda(con, desde, hasta):
    """{(oc, período): [filas]} de los expedientes no anulados de los períodos `desde`..`hasta` (AAAA-MM), con el estado
    de su entrega."""
    filas = con.execute(
        "SELECT e.id, e.tipo, e.oc, e.periodo, e.estado, e.datos, en.estado AS estado_entrega FROM expediente e "
        "LEFT JOIN entrega en ON en.id = e.entrega_id "
        "WHERE e.oc IS NOT NULL AND e.estado <> 'ANULADO' AND e.periodo >= ? AND e.periodo <= ? ORDER BY e.id",
        (desde, hasta),
    )
    celdas = {}
    for fila in filas:
        celdas.setdefault((fila["oc"], fila["periodo"]), []).append(dict(fila))
    return celdas


def _celda_calendario(periodo, vig_desde, vig_fin, expedientes, hoy, dias_gracia):
    celda = {"periodo": periodo.periodo, "desde": util.iso(periodo.desde), "hasta": util.iso(periodo.hasta),
             "expediente_id": None, "entrega_enviada": False, "centralizada_enviada": False}
    por_estado = {}
    for exp in expedientes:
        por_estado.setdefault(_estado_de_expediente_en_calendario(exp), exp)
    celda["entrega_enviada"] = any(e["estado_entrega"] == "ENVIADA" for e in expedientes)
    celda["centralizada_enviada"] = any(e["tipo"] == "CENTRALIZADA" and centralizada_enviada(e) for e in expedientes)
    elegido = next((por_estado[e] for e in _PRIORIDAD_CALENDARIO if e in por_estado), None)
    if periodo.hasta < vig_desde or periodo.desde > vig_fin:
        estado = "fuera"
    elif elegido is not None:
        estado = _estado_de_expediente_en_calendario(elegido)
    elif hoy < periodo.desde:
        estado = "sin_iniciar"
    elif hoy <= periodo.hasta + timedelta(days=dias_gracia):
        estado = "pendiente_en_plazo"
    else:
        estado = "atrasado"
    if elegido is not None:
        celda["expediente_id"] = elegido["id"]
    elif expedientes:
        celda["expediente_id"] = expedientes[0]["id"]
    celda.update(estado=estado, letra=ESTADOS_CALENDARIO[estado])
    return celda


MAX_MESES_CALENDARIO = 36


def _mes_calendario(valor, que):
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(valor or "").strip())
    if m is None or not 2000 <= int(m.group(1)) <= 2100 or not 1 <= int(m.group(2)) <= 12:
        raise ErrorValidacion("El mes %s del calendario no es válido (AAAA-MM)." % que)
    return int(m.group(1)), int(m.group(2))


def meses_del_calendario(anio=None, desde=None, hasta=None):
    """Períodos AAAA-MM que muestra el calendario: de `desde` a `hasta` o, si no vienen, los 12 meses de `anio`."""
    if desde or hasta:
        a1, m1 = _mes_calendario(desde or hasta, "desde")
        a2, m2 = _mes_calendario(hasta or desde, "hasta")
        if (a2, m2) < (a1, m1):
            raise ErrorValidacion("En el calendario, «hasta» tiene que ser igual o posterior a «desde».")
        meses = []
        while (a1, m1) <= (a2, m2):
            meses.append("%04d-%02d" % (a1, m1))
            a1, m1 = (a1 + 1, 1) if m1 == 12 else (a1, m1 + 1)
        if len(meses) > MAX_MESES_CALENDARIO:
            raise ErrorValidacion("El calendario muestra hasta %d meses: achicá el rango." % MAX_MESES_CALENDARIO)
        return meses
    try:
        anio = int(anio)
    except (TypeError, ValueError):
        raise ErrorValidacion("El año del calendario no es válido.") from None
    if not 2000 <= anio <= 2100:
        raise ErrorValidacion("El año del calendario no es válido.")
    return ["%04d-%02d" % (anio, mes) for mes in range(1, 13)]


def _coincide_proveedor(texto, oc):
    """Proveedor buscado por SAP (con o sin ceros adelante) o por parte de la razón social, sin tildes ni mayúsculas."""
    buscado = util.normalizar_texto(texto)
    if not buscado:
        return True
    if buscado.isdigit() and util.sap_sin_ceros(buscado) == util.sap_sin_ceros(oc["sap"]):
        return True
    return buscado in util.normalizar_texto(oc["razon_social"] or "") or buscado in str(oc["sap"])


def calendario(con, anio=None, efector=None, tipo=None, sap=None, hoy=None, desde=None, hasta=None, proveedor=None,
               area=None):
    """Una fila por OC no excluida con vigencia y una celda por mes (los 12 de `anio` o de `desde` a `hasta`) con su
    estado y letra. Filtros: efector, tipo, SAP, proveedor (SAP o razón social) y área a cargo («Sin área» = ninguna)."""
    meses = meses_del_calendario(anio, desde, hasta)
    anio = int(meses[0][:4])
    hoy = _fecha_hoy(hoy)
    parametros = db.leer_parametros(con)
    dias_gracia = int(parametros.get("dias_gracia", 10))
    dias_aviso = int(parametros.get("dias_aviso_vencimiento_oc", 60))
    sql = ("SELECT oc.*, p.razon_social FROM oc JOIN proveedor p ON p.sap = oc.sap "
           "WHERE oc.excluida = 0 AND oc.vig_desde IS NOT NULL")
    parametros_sql = []
    for columna, valor, validos in (("efector", efector, EFECTORES), ("tipo", tipo, TIPOS_OC), ("sap", sap, None)):
        if valor and (validos is None or valor in validos):
            sql += " AND oc.%s = ?" % columna
            parametros_sql.append(str(valor))
    expedientes = _expedientes_por_celda(con, meses[0], meses[-1])
    areas = areas_de_ocs(con)
    filas = []
    for oc in con.execute(sql + " ORDER BY p.razon_social, oc.numero", parametros_sql):
        oc = dict(oc)
        if proveedor and not _coincide_proveedor(proveedor, oc):
            continue
        area_oc = areas.get(oc["numero"], "")
        if area and (area_oc or SIN_AREA) != area:
            continue
        fin = _fin_vigencia(oc)
        if not fin:
            continue
        try:
            vig_desde, vig_fin = util.fecha_desde_texto(oc["vig_desde"]), util.fecha_desde_texto(fin)
        except ValueError:
            continue
        dia = int(oc.get("dia_inicio_periodo") or 1)
        celdas = [
            _celda_calendario(limites_de_periodo(periodo, dia), vig_desde, vig_fin,
                              expedientes.get((oc["numero"], periodo), []), hoy, dias_gracia)
            for periodo in meses
        ]
        if all(c["estado"] == "fuera" for c in celdas):
            continue
        cerrada = oc_cerrada(con, oc)
        if cerrada:  # consumida: los meses sin validar ya no hacen falta
            for c in celdas:
                if c["estado"] in _ESTADOS_QUE_RECLAMAN:
                    c.update(estado="fuera", letra=ESTADOS_CALENDARIO["fuera"])
        filas.append({
            "oc": oc["numero"], "efector": oc["efector"], "sap": oc["sap"], "razon_social": oc["razon_social"],
            "objeto": oc["objeto"], "tipo": oc["tipo"], "vig_desde": oc["vig_desde"], "vig_hasta": fin,
            "vence_pronto": not cerrada and 0 <= (vig_fin - hoy).days <= dias_aviso, "cerrada": cerrada,
            "centralizada": oc_es_centralizada(con, oc), "finalizada": cerrada or vig_fin < hoy, "area": area_oc,
            "celdas": celdas,
        })
    return {"anio": anio, "meses": meses, "desde": meses[0], "hasta": meses[-1], "hoy": util.iso(hoy),
            "estados": ESTADOS_CALENDARIO, "areas": sorted(responsables_por_area(db.leer_parametros(con))) + [SIN_AREA],
            "filas": filas}


# --- Alertas de Inicio (paso 23) ---------------------------------------------

MENSAJE_BASE_CON_ERRORES = ("La base de datos tiene errores de integridad. "
                            "Restaurá la última copia de seguridad desde Configuración.")
MENSAJE_INFORME_CORRECTIVOS = "Enviar a GESP el informe mensual de correctivos del mes anterior."


def _alerta(tipo, urgencia, mensaje, oc=None, expediente_id=None, fecha=""):
    return {"tipo": tipo, "urgencia": urgencia, "mensaje": mensaje, "oc": oc, "expediente_id": expediente_id,
            "fecha": fecha or ""}


def _enumerar(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " y " + items[-1]


def dia_habil_del_mes(fecha):
    """Número de día hábil (lunes a viernes) de `fecha` dentro de su mes; 0 si cae sábado o domingo."""
    if fecha.weekday() >= 5:
        return 0
    return sum(1 for dia in range(1, fecha.day + 1) if fecha.replace(day=dia).weekday() < 5)


def _oc_activas(con, hoy):
    """OC no excluidas cuya vigencia no terminó (o sin fin cargado)."""
    activas = []
    for fila in con.execute("SELECT oc.*, p.razon_social FROM oc JOIN proveedor p ON p.sap = oc.sap "
                            "WHERE oc.excluida = 0 ORDER BY oc.numero"):
        oc = dict(fila)
        fin = _fin_vigencia(oc)
        try:
            if fin and util.fecha_desde_texto(fin) < hoy:
                continue
        except ValueError:
            pass
        activas.append(oc)
    return activas


def _alertas_calendario(con, hoy):
    alertas = []
    atrasados = {}
    for anio in (hoy.year - 1, hoy.year):
        datos = calendario(con, anio, hoy=util.iso(hoy))
        for fila in datos["filas"]:
            periodos = [c for c in fila["celdas"] if c["estado"] == "atrasado"]
            if periodos:
                atrasados.setdefault(fila["oc"], (fila, []))[1].extend(periodos)
            if anio == hoy.year and fila["vence_pronto"]:
                dias = (util.fecha_desde_texto(fila["vig_hasta"]) - hoy).days
                alertas.append(_alerta(
                    "oc_por_vencer", 2,
                    "La OC %s (%s) vence el %s (en %d días)." % (
                        fila["oc"], fila["razon_social"], util.ddmmaaaa(util.fecha_desde_texto(fila["vig_hasta"])), dias),
                    oc=fila["oc"], fecha=fila["vig_hasta"]))
    for numero, (fila, celdas) in atrasados.items():
        alertas.append(_alerta(
            "periodo_atrasado", 1,
            "OC %s (%s): sin expediente para %s, ya pasaron los días de gracia." % (
                numero, fila["razon_social"], _enumerar(c["periodo"] for c in celdas)),
            oc=numero, fecha=celdas[0]["hasta"]))
    return alertas


def _alertas_oc(con, hoy):
    alertas = []
    for oc in _oc_activas(con, hoy):
        if oc_cerrada(con, oc):
            continue
        agotandose = [r for r in _consumo(con, oc) if r["por_agotarse"]]
        if agotandose:
            alertas.append(_alerta(
                "renglon_por_agotarse", 2,
                "OC %s (%s): %s por agotarse (%s)." % (
                    oc["numero"], oc["razon_social"], "el renglón" if len(agotandose) == 1 else "los renglones",
                    _enumerar("%d: saldo %s %s, %d%% consumido" % (r["pos"], r["saldo"], r["unidad"], r["pct_consumido"])
                              for r in agotandose)),
                oc=oc["numero"], fecha=_fin_vigencia(oc) or ""))
        if oc["comodato"]:
            con_equipo = False
            for fila in con.execute("SELECT datos FROM expediente WHERE oc = ? AND estado <> 'ANULADO'", (oc["numero"],)):
                remitos = _datos_de(dict(fila)).get("remitos") or []
                if any(isinstance(r, dict) and r.get("es_equipo_comodato") for r in remitos):
                    con_equipo = True
                    break
            if not con_equipo:
                alertas.append(_alerta(
                    "comodato_sin_equipo", 2,
                    "OC %s (%s) con equipo en comodato: todavía no hay ningún expediente con el remito del equipo." % (
                        oc["numero"], oc["razon_social"]),
                    oc=oc["numero"], fecha=oc["vig_desde"] or ""))
    return alertas


def _descripcion_expediente(fila):
    partes = ["Expediente %d" % fila["id"]]
    if fila["oc"]:
        partes.append("OC %s" % fila["oc"])
    if fila["razon_social"]:
        partes.append(fila["razon_social"])
    if fila["periodo"]:
        partes.append("período %s" % fila["periodo"])
    return partes[0] + (" (" + ", ".join(partes[1:]) + ")" if len(partes) > 1 else "")


def _alertas_expedientes(con, hoy):
    alertas = []
    filas = con.execute(
        "SELECT e.id, e.tipo, e.oc, e.periodo, e.estado, e.motivo_pendiente, e.fecha_seguimiento, e.entrega_id, "
        "e.actualizado, p.razon_social FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap "
        "WHERE e.estado IN ('PENDIENTE', 'FIRMADO', 'COMPLETO', 'INFORME_ECONOMICO', 'EN_DTO_ECONOMICO_CONTABLE') ORDER BY e.id"
    )
    for fila in filas:
        fila = dict(fila)
        nombre = _descripcion_expediente(fila)
        if fila["estado"] == "PENDIENTE" and fila["fecha_seguimiento"] and fila["fecha_seguimiento"] < util.iso(hoy):
            alertas.append(_alerta(
                "pendiente_vencido", 1,
                "%s pendiente: %s. El seguimiento era el %s." % (
                    nombre, fila["motivo_pendiente"] or "sin motivo",
                    util.ddmmaaaa(util.fecha_desde_texto(fila["fecha_seguimiento"]))),
                oc=fila["oc"], expediente_id=fila["id"], fecha=fila["fecha_seguimiento"]))
        elif fila["estado"] in ESTADOS_PARA_ENTREGA and fila["entrega_id"] is None:
            alertas.append(_alerta("listo_sin_entrega", 3, "%s firmado y sin entrega asignada." % nombre,
                                   oc=fila["oc"], expediente_id=fila["id"], fecha=fila["actualizado"][:10]))
        elif (fila["tipo"], fila["estado"]) in (("CORRECTIVO", "INFORME_ECONOMICO"), ("EVENTUAL", "EN_DTO_ECONOMICO_CONTABLE")):
            alertas.append(_alerta("esperando_devolucion", 2, "%s esperando la devolución del área económica." % nombre,
                                   oc=fila["oc"], expediente_id=fila["id"], fecha=fila["actualizado"][:10]))
    return alertas


def alertas(con, hoy=None, integridad_ok=True):
    """Alertas de la pantalla Inicio, ordenadas por urgencia (1 alta … 3 baja) y después por fecha."""
    hoy = _fecha_hoy(hoy)
    lista = []
    if not integridad_ok:
        lista.append(_alerta("base_con_errores", 1, MENSAJE_BASE_CON_ERRORES))
    lista.extend(_alertas_calendario(con, hoy))
    lista.extend(_alertas_oc(con, hoy))
    lista.extend(_alertas_expedientes(con, hoy))
    lista.extend(_alertas_comunicaciones(con, hoy))
    por_correo = cantidad_correo_oc(con)
    if por_correo:
        lista.append(_alerta("oc_por_correo", 2, "%d OC recibida%s por mail para revisar en Órdenes de compra."
                             % (por_correo, "" if por_correo == 1 else "s"), fecha=util.iso(hoy)))
    comunes = comunes_de_centralizadas(con)
    if comunes:
        lista.append(_alerta("comunes_de_centralizadas", 2,
                             "%d expediente%s de OC centralizadas %s como común: pasal%s a validación centralizada en Centralizadas."
                             % (len(comunes), "" if len(comunes) == 1 else "s", "está" if len(comunes) == 1 else "están",
                                "o" if len(comunes) == 1 else "os"), fecha=util.iso(hoy)))
    sin_expediente = clasificar_sii_facturas(con)["sin_expediente"]
    if sin_expediente:
        n = len(sin_expediente)
        lista.append(_alerta("sii_sin_expediente", 2,
                             "%d factura%s en el SII sin expediente de pago: revisal%s en Facturas en el SII."
                             % (n, "" if n == 1 else "s", "a" if n == 1 else "as"), fecha=util.iso(hoy)))
    if 1 <= dia_habil_del_mes(hoy) <= 5:
        lista.append(_alerta("informe_correctivos", 2, MENSAJE_INFORME_CORRECTIVOS, fecha=util.iso(hoy)))
    lista.sort(key=lambda a: (a["urgencia"], a["tipo"] != "base_con_errores", a["fecha"], a["oc"] or "",
                              a["expediente_id"] or 0))
    return lista


# --- Entregas (paso 24) -----------------------------------------------------

# Firmado (autorización firmada) o completo (con el pase): la entrega se envía cuando todos tienen el pase.
ESTADOS_PARA_ENTREGA = ("FIRMADO", "COMPLETO")
MENSAJE_ASIGNAR = ("Solo se agregan expedientes del mismo efector con remito, factura y N° de expediente (EX) "
                   "caratulado (o ya firmados).")
_ESTADOS_FUERA_DE_ENTREGA = ("ANULADO", "PENDIENTE", "ENVIADO", "CONTABILIZADO", "CERRADO", "FINALIZADO")
PREFIJO_ENTREGA_ANULADA = "ANULADA: "


def listo_para_entrega(exp):
    """Se puede agregar a una entrega: firmado, o con remito, factura y EX caratulado (común o correctivo)."""
    if exp["estado"] in ESTADOS_PARA_ENTREGA:
        return True
    if exp["estado"] in _ESTADOS_FUERA_DE_ENTREGA or exp["tipo"] not in ("COMUN", "CORRECTIVO"):
        return False
    datos = _datos_de(exp)
    return bool(datos.get("remitos")) and bool((datos.get("factura") or {}).get("numero")) \
        and bool((datos.get("gde") or {}).get("expediente"))


def _entrega_anulada(entrega):
    return (entrega.get("observaciones") or "").startswith(PREFIJO_ENTREGA_ANULADA)


def _leer_entrega(con, entrega_id):
    try:
        entrega_id = int(entrega_id)
    except (TypeError, ValueError):
        raise ErrorValidacion("El número de entrega no es válido.") from None
    fila = db.leer_fila(con, "entrega", {"id": entrega_id})
    if fila is None:
        raise NoEncontrado("No existe la entrega %d." % entrega_id)
    return fila


def _expedientes_de_entrega(con, entrega_id):
    filas = con.execute(
        "SELECT e.id, e.tipo, e.oc, e.sap, p.razon_social, e.periodo, e.factura, e.estado, e.version, e.datos "
        "FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap WHERE e.entrega_id = ? ORDER BY e.id", (entrega_id,),
    )
    resultado = []
    for fila in filas:
        fila = dict(fila)
        factura = _datos_de(fila).get("factura") or {}
        centavos = factura.get("centavos") if isinstance(factura, dict) else None
        if isinstance(factura, dict) and factura.get("numero"):
            fila["factura"] = numero_factura_tal_cual(factura["numero"])  # como figura en la FC, no el del SII
        fila.pop("datos", None)
        fila["importe_centavos"] = centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else None
        resultado.append(fila)
    return resultado


def obtener_entrega(con, entrega_id):
    entrega = _leer_entrega(con, entrega_id)
    entrega["expedientes"] = _expedientes_de_entrega(con, entrega["id"])
    entrega["anulada"] = _entrega_anulada(entrega)
    return entrega


def anular_entrega(con, entrega_id, version, motivo):
    """Una entrega abierta y vacía no se borra: queda anulada con su motivo (en `observaciones`) y deja de usarse."""
    version = _version(version)
    motivo = motivo.strip() if isinstance(motivo, str) else ""
    if not motivo:
        raise ErrorValidacion("Escribí el motivo de la anulación.")
    with db.transaccion(con):
        entrega = _leer_entrega(con, entrega_id)
        if entrega["estado"] != "ABIERTA" or _entrega_anulada(entrega):
            raise ErrorNegocio("Solo se anula una entrega abierta.")
        if _expedientes_de_entrega(con, entrega["id"]):
            raise ErrorNegocio("Para anular la entrega, primero quitale los expedientes.")
        db.actualizar_con_version(con, "entrega", {"id": entrega["id"]}, version,
                                  {"observaciones": PREFIJO_ENTREGA_ANULADA + motivo})
    return obtener_entrega(con, entrega_id)


def _gde_pdf_de_oc(con, numero):
    """N° GDE (IF) del PDF de la OC cargado en su ficha ("" si no hay)."""
    oc = db.leer_fila(con, "oc", {"numero": numero}) if numero else None
    return (oc or {}).get("gde_pdf_oc") or ""


def tramitacion_entrega(con, entrega_id):
    """La entrega con cada expediente listo para tramitar: IF cargados y faltantes, y los datos de la factura en SAP."""
    entrega = obtener_entrega(con, entrega_id)
    parametros = db.leer_parametros(con)
    limite = int(parametros.get("limite_texto_sap", 50))
    filas = []
    for resumen in entrega["expedientes"]:
        exp = obtener_expediente(con, resumen["id"])
        datos = exp["datos"]
        fila = dict(resumen, gde=datos.get("gde") or {}, tramite=datos.get("tramite") or {},
                    remitos=[r["numero"] for r in datos.get("remitos") or [] if not r.get("es_equipo_comodato")],
                    remito_equipo=next((r["numero"] for r in datos.get("remitos") or [] if r.get("es_equipo_comodato")), None),
                    faltan_if=faltan_if(datos), version=exp["version"],
                    if_oc=(datos.get("gde") or {}).get("oc_pdf") or _gde_pdf_de_oc(con, exp.get("oc")))
        if exp["estado"] == "ENVIADO" and not fila["tramite"].get("pase") and entrega.get("fecha_envio"):
            # Entregas enviadas antes de que el envío diera el pase: el pase es la fecha de envío.
            fila["tramite"] = dict(fila["tramite"], pase=entrega["fecha_envio"])
        try:
            fila["factura_sap"] = textos.factura_sap(contexto_textos(con, exp["id"]), limite)
        except textos.TextoIncompleto as error:
            fila["factura_sap_error"] = str(error)
        filas.append(fila)
    entrega["expedientes"] = filas
    return entrega


def crear_entrega(con, efector, nombre=""):
    """Alta de una entrega ABIERTA con el número correlativo siguiente del efector."""
    if efector not in EFECTORES:
        raise ErrorValidacion("Elegí el efector (HBI o CASPH).")
    nombre = _texto(nombre or "", "nombre").strip()
    with db.transaccion(con):
        fila = con.execute("SELECT COALESCE(MAX(numero), 0) AS ultimo FROM entrega WHERE efector = ?", (efector,)).fetchone()
        numero = int(fila["ultimo"]) + 1
        nuevo_id = db.insertar(con, "entrega", {
            "efector": efector, "numero": numero, "nombre": nombre or "Entrega %d" % numero, "estado": "ABIERTA",
        })
    return obtener_entrega(con, nuevo_id)


def listar_entregas(con, efector=None):
    sql = ("SELECT en.*, (SELECT COUNT(*) FROM expediente e WHERE e.entrega_id = en.id) AS expedientes "
           "FROM entrega en")
    parametros = []
    if efector in EFECTORES:
        sql += " WHERE en.efector = ?"
        parametros.append(efector)
    sql += " ORDER BY en.efector, en.numero DESC"
    return [dict(f, anulada=_entrega_anulada(dict(f))) for f in con.execute(sql, parametros)]


def firmados_sin_entrega(con, efector=None):
    """Expedientes sin entrega que ya se pueden agregar a una (`listo_para_entrega`): candidatos a asignar."""
    sql = ("SELECT e.id, e.tipo, e.efector, e.oc, e.sap, p.razon_social, e.periodo, e.factura, e.estado, e.version, e.datos "
           "FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap WHERE e.entrega_id IS NULL AND e.tipo <> 'CENTRALIZADA'")
    parametros = []
    if efector in EFECTORES:
        sql += " AND e.efector = ?"
        parametros.append(efector)
    resultado = []
    for fila in con.execute(sql + " ORDER BY e.id", parametros):
        fila = dict(fila)
        if listo_para_entrega(fila):
            fila.pop("datos")
            resultado.append(fila)
    return resultado


def _ids_expedientes(ids):
    if not isinstance(ids, list) or not ids:
        raise ErrorValidacion("Elegí al menos un expediente.")
    resultado = []
    for valor in ids:
        if isinstance(valor, bool):
            raise ErrorValidacion("Los expedientes se indican por número.")
        try:
            resultado.append(int(valor))
        except (TypeError, ValueError):
            raise ErrorValidacion("Los expedientes se indican por número.") from None
    return list(dict.fromkeys(resultado))


def _nombre_entrega(entrega):
    return "%s %d" % (entrega["efector"], entrega["numero"])


def asignar_a_entrega(con, entrega_id, version, ids):
    """Asigna expedientes FIRMADO del mismo efector a una entrega ABIERTA (cada uno con su versión y su evento)."""
    version = _version(version)
    ids = _ids_expedientes(ids)
    with db.transaccion(con):
        entrega = _leer_entrega(con, entrega_id)
        if entrega["estado"] != "ABIERTA":
            raise ErrorNegocio("La entrega %d ya se envió: no se le pueden agregar expedientes." % entrega["numero"])
        if _entrega_anulada(entrega):
            raise ErrorNegocio("La entrega %d está anulada." % entrega["numero"])
        db.actualizar_con_version(con, "entrega", {"id": entrega["id"]}, version, {"estado": "ABIERTA"})
        for id_expediente in ids:
            actual = _leer_expediente(con, id_expediente)
            if not listo_para_entrega(actual) or actual["efector"] != entrega["efector"]:
                raise ErrorNegocio(MENSAJE_ASIGNAR)
            if actual["entrega_id"] not in (None, entrega["id"]):
                raise ErrorNegocio("El expediente %d ya está en otra entrega." % actual["id"])
            if actual["entrega_id"] == entrega["id"]:
                continue
            contenido = _datos_de(actual)
            entrada = _entrada_historial("ENTREGA", actual["estado"])
            entrada["entrega"] = _nombre_entrega(entrega)
            contenido["historial"].append(entrada)
            db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, actual["version"], {
                "entrega_id": entrega["id"], "datos": contenido, "actualizado": db.ahora_utc(),
            })
    return obtener_entrega(con, entrega_id)


def quitar_de_entrega(con, entrega_id, version, ids):
    """Saca expedientes de una entrega que todavía no se envió."""
    version = _version(version)
    ids = _ids_expedientes(ids)
    with db.transaccion(con):
        entrega = _leer_entrega(con, entrega_id)
        if entrega["estado"] != "ABIERTA":
            raise ErrorNegocio("La entrega %d ya se envió: no se le pueden quitar expedientes." % entrega["numero"])
        db.actualizar_con_version(con, "entrega", {"id": entrega["id"]}, version, {"estado": "ABIERTA"})
        for id_expediente in ids:
            actual = _leer_expediente(con, id_expediente)
            if actual["entrega_id"] != entrega["id"]:
                raise ErrorNegocio("El expediente %d no está en esta entrega." % actual["id"])
            contenido = _datos_de(actual)
            entrada = _entrada_historial("QUITAR_DE_ENTREGA", actual["estado"])
            entrada["entrega"] = _nombre_entrega(entrega)
            contenido["historial"].append(entrada)
            db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, actual["version"], {
                "entrega_id": None, "datos": contenido, "actualizado": db.ahora_utc(),
            })
    return obtener_entrega(con, entrega_id)


def enviar_entrega(con, entrega_id, version, fecha):
    """Marca la entrega ENVIADA con su fecha y pasa cada expediente asignado a ENVIADO (única vía a ENVIADO)."""
    version = _version(version)
    fecha = _fecha(fecha, "de envío", permitir_vacio=False)
    with db.transaccion(con):
        entrega = _leer_entrega(con, entrega_id)
        if entrega["version"] != version:
            raise db.ConflictoVersion()
        if entrega["estado"] != "ABIERTA":
            raise ErrorNegocio("La entrega %d ya se envió." % entrega["numero"])
        expedientes = _expedientes_de_entrega(con, entrega["id"])
        if not expedientes:
            raise ErrorNegocio("La entrega no tiene expedientes asignados.")
        no_firmados = [str(e["id"]) for e in expedientes if e["estado"] not in ESTADOS_PARA_ENTREGA]
        if no_firmados:
            raise ErrorNegocio("Para enviar la entrega, todos sus expedientes tienen que estar FIRMADO (revisá: %s)."
                               % ", ".join(no_firmados))
        leidos = [_leer_expediente(con, e["id"]) for e in expedientes]
        # Enviar la entrega es dar el pase: cada expediente necesita todos sus IF (también la constancia).
        sin_pase = []
        for actual in leidos:
            faltan = faltan_if(_datos_de(actual))
            if faltan:
                sin_pase.append("%d (%s)" % (actual["id"], ", ".join(dict(IF_DEL_PASE)[c] for c in faltan)))
        if sin_pase:
            raise ErrorNegocio("Para enviar la entrega, todos sus expedientes tienen que poder tener el pase. Faltan N° GDE en: %s."
                               % "; ".join(sin_pase))
        db.actualizar_con_version(con, "entrega", {"id": entrega["id"]}, version,
                                  {"estado": "ENVIADA", "fecha_envio": fecha})
        for actual in leidos:
            contenido = _datos_de(actual)
            tramite = contenido.setdefault("tramite", {})
            entrada = _entrada_historial("ESTADO", "ENVIADO")
            entrada.update(desde=actual["estado"], entrega=_nombre_entrega(entrega), fecha_envio=fecha)
            if not tramite.get("pase"):
                tramite["pase"] = fecha  # sin pase dado: el de la fecha de envío (al deshacer el envío se quita)
                entrada["pase_por_envio"] = True
            contenido["historial"].append(entrada)
            db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, actual["version"], {
                "estado": "ENVIADO", "datos": contenido, "actualizado": db.ahora_utc(),
            })
    return obtener_entrega(con, entrega_id)


def deshacer_envio(con, entrega_id, version, motivo):
    """Vuelve una entrega ENVIADA a ABIERTA (sin fecha de envío) y cada expediente al estado que tenía antes del envío;
    el pase que dio el envío se quita. Lo controla el servidor con un permiso especial; acá solo las reglas."""
    version = _version(version)
    motivo = _texto(motivo or "", "motivo").strip()
    if not motivo:
        raise ErrorValidacion("Escribí el motivo para deshacer el envío.")
    with db.transaccion(con):
        entrega = _leer_entrega(con, entrega_id)
        if entrega["estado"] != "ENVIADA":
            raise ErrorNegocio("La entrega %d no está enviada." % entrega["numero"])
        expedientes = [_leer_expediente(con, e["id"]) for e in _expedientes_de_entrega(con, entrega["id"])]
        db.actualizar_con_version(con, "entrega", {"id": entrega["id"]}, version, {"estado": "ABIERTA", "fecha_envio": None})
        for actual in expedientes:
            if actual["estado"] != "ENVIADO":
                continue
            contenido = _datos_de(actual)
            envio = next((h for h in reversed(contenido["historial"])
                          if h.get("estado") == "ENVIADO" and h.get("desde")), {})
            previo = envio.get("desde") if envio.get("desde") in ESTADOS_PARA_ENTREGA else "FIRMADO"
            tramite = contenido.setdefault("tramite", {})
            if envio.get("pase_por_envio"):
                tramite["pase"] = None
            if previo == "COMPLETO" and not tramite.get("pase"):
                previo = "FIRMADO"
            entrada = _entrada_historial("DESHACER_ENVIO", previo)
            entrada.update(desde="ENVIADO", entrega=_nombre_entrega(entrega), motivo=motivo)
            contenido["historial"].append(entrada)
            db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, actual["version"], {
                "estado": previo, "datos": contenido, "actualizado": db.ahora_utc(),
            })
    return obtener_entrega(con, entrega_id)


# --- Pendientes (paso 25) ---------------------------------------------------

def pendientes(con, hoy=None):
    """Expedientes PENDIENTE con su demora (días desde la fecha de seguimiento, 0 si todavía no llegó), más demorados primero."""
    hoy = _fecha_hoy(hoy)
    filas = con.execute(
        "SELECT e.id, e.tipo, e.efector, e.oc, e.sap, p.razon_social, e.periodo, e.motivo_pendiente, e.fecha_seguimiento "
        "FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap WHERE e.estado = 'PENDIENTE'"
    )
    resultado = []
    for fila in filas:
        demora = 0
        if fila["fecha_seguimiento"]:
            try:
                demora = max(0, (hoy - util.fecha_desde_texto(fila["fecha_seguimiento"])).days)
            except ValueError:
                demora = 0
        resultado.append({
            "id": fila["id"], "tipo": fila["tipo"], "efector": fila["efector"],
            "proveedor": fila["razon_social"] or "", "sap": fila["sap"], "oc": fila["oc"], "periodo": fila["periodo"],
            "motivo": fila["motivo_pendiente"], "fecha_seguimiento": fila["fecha_seguimiento"], "dias_demora": demora,
        })
    resultado.sort(key=lambda f: (-f["dias_demora"], f["fecha_seguimiento"] or "", f["id"]))
    return resultado


# --- Centralizadas (paso 27) --------------------------------------------------

CLAVES_CENTRALIZADA = ("numero_cv", "numero_nota", "fecha_envio", "documentos")


def oc_es_centralizada(con, oc):
    """La OC es una compra de Nivel Central: marcada como centralizada o con algún renglón del centro 0010."""
    if oc is None:
        return False
    if oc.get("centralizada"):
        return True
    renglones = [dict(f) for f in con.execute("SELECT * FROM renglon WHERE oc = ?", (oc["numero"],))]
    return any(centro_de_renglon(r) in CENTROS_CENTRALES for r in renglones)


def restaurar_centralizadas_del_pdf(con):
    """Vuelve a marcar como centralizadas las OC a las que la carga del PDF les sacó la marca (antes el PDF con la UOC
    del hospital la ponía en 0, aunque fueran compras de otra organización, como INHAR Pyxis). Devuelve los números.

    Solo si después nadie la volvió a cambiar a mano. Se corre al arrancar; no hace nada si no hay casos.
    """
    candidatas = {}
    for ev in con.execute("SELECT id, fecha, clave, antes, despues FROM evento WHERE tabla = 'oc' "
                          "AND accion = 'MODIFICACION' AND antes LIKE ? ORDER BY id", ('%"centralizada": 1%',)):
        try:
            antes, despues = json.loads(ev["antes"] or "{}"), json.loads(ev["despues"] or "{}")
            numero = str(json.loads(ev["clave"]).get("numero"))
        except (ValueError, AttributeError):
            continue
        if antes.get("centralizada") != 1 or despues.get("centralizada") != 0:
            continue
        del_pdf = con.execute(
            "SELECT 1 FROM evento WHERE tabla = 'oc' AND accion = 'IMPORTACION' AND clave = ? AND despues LIKE ? "
            "AND id > ? AND id <= ? AND substr(fecha, 1, 16) = substr(?, 1, 16)",
            (ev["clave"], _PATRON_PDF, ev["id"], ev["id"] + 50, ev["fecha"])).fetchone()
        if del_pdf is not None:
            candidatas[numero] = ev["id"]
    restauradas = []
    for numero, id_evento in sorted(candidatas.items()):
        posteriores = con.execute(
            "SELECT despues FROM evento WHERE tabla = 'oc' AND accion = 'MODIFICACION' AND clave = ? AND id > ?",
            (json.dumps({"numero": numero}, ensure_ascii=False, sort_keys=True), id_evento)).fetchall()
        if any(json.loads(f["despues"] or "{}").get("centralizada") == 1 for f in posteriores):
            continue
        with db.transaccion(con):
            oc = db.leer_fila(con, "oc", {"numero": numero})
            if oc is None or oc.get("centralizada"):
                continue
            manuales = [c for c in json.loads(oc.get("campos_manuales") or "[]") if c != "centralizada"]
            db.actualizar_con_version(con, "oc", {"numero": numero}, oc["version"],
                                      {"centralizada": 1, "campos_manuales": manuales})
            restauradas.append(numero)
    return restauradas


def convertir_a_centralizada(con, id_expediente, version):
    """Un expediente común creado para una OC centralizada pasa a ser su validación (sin factura, SII ni autorización)."""
    version = _version(version)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        oc = db.leer_fila(con, "oc", {"numero": actual["oc"]}) if actual.get("oc") else None
        if actual["tipo"] != "COMUN" or not oc_es_centralizada(con, oc):
            raise ErrorNegocio("Solo un expediente común de una OC centralizada pasa a validación centralizada.")
        if actual.get("factura") or actual["estado"] not in ("BORRADOR", "CONTROLADO"):
            raise ErrorNegocio("El expediente ya tiene factura o está avanzado: anulalo y creá la validación desde Centralizadas.")
        contenido = _datos_de(actual)
        contenido["historial"].append(dict(_entrada_historial("A_CENTRALIZADA", "BORRADOR"), desde=actual["estado"]))
        columnas = {"tipo": "CENTRALIZADA", "estado": "BORRADOR", "datos": contenido, "actualizado": db.ahora_utc()}
        if actual.get("periodo"):
            desde, hasta = limites_centralizada(oc, actual["periodo"])
            columnas.update(periodo_desde=util.iso(desde), periodo_hasta=util.iso(hasta), periodo_manual=1)
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, columnas)
        if not oc.get("centralizada"):
            # Así la OC aparece en el tablero y en la lista de cada efector, y no se vuelve a crear como común.
            db.actualizar_con_version(con, "oc", {"numero": oc["numero"]}, oc["version"], {"centralizada": 1})
    return obtener_expediente(con, id_expediente)


def comunes_de_centralizadas(con, efector=None):
    """Expedientes comunes (no anulados) de OC centralizadas: deberían ser validaciones. `convertible` si no tienen factura."""
    sql = ("SELECT e.id, e.efector, e.oc, e.periodo, e.estado, e.factura, e.version, p.razon_social FROM expediente e "
           "LEFT JOIN proveedor p ON p.sap = e.sap WHERE e.tipo = 'COMUN' AND e.estado <> 'ANULADO' AND e.oc IS NOT NULL")
    valores = []
    if efector in EFECTORES:
        sql += " AND e.efector = ?"
        valores.append(efector)
    cache = {}
    resultado = []
    for fila in con.execute(sql + " ORDER BY e.oc, e.periodo, e.id", valores).fetchall():
        fila = dict(fila)
        if fila["oc"] not in cache:
            cache[fila["oc"]] = oc_es_centralizada(con, db.leer_fila(con, "oc", {"numero": fila["oc"]}))
        if cache[fila["oc"]]:
            fila["razon_social"] = fila["razon_social"] or ""
            fila["convertible"] = not fila["factura"] and fila["estado"] in ("BORRADOR", "CONTROLADO")
            resultado.append(fila)
    return resultado


def convertir_comunes_de_centralizadas(con, efector=None):
    """Pasa a validación centralizada todos los convertibles (cada uno con su versión y su evento)."""
    convertidos, pendientes = [], []
    for fila in comunes_de_centralizadas(con, efector):
        if not fila["convertible"]:
            pendientes.append(fila["id"])
            continue
        actual = _leer_expediente(con, fila["id"])
        convertir_a_centralizada(con, fila["id"], actual["version"])
        convertidos.append(fila["id"])
    return {"convertidos": len(convertidos), "ids": convertidos, "sin_convertir": pendientes}
# Estados de una validación centralizada: en curso (remitos y CV), CV firmado (IF cargado), validado (nota enviada).
ESTADOS_CENTRALIZADA = ("BORRADOR", "CONTROLADO", "EN_FIRMA", "FIRMADO", "ENVIADO")


def _lista_json(valor):
    if isinstance(valor, list):
        return valor
    try:
        lista = json.loads(valor or "[]")
    except ValueError:
        return []
    return lista if isinstance(lista, list) else []


def centralizada_enviada(fila):
    """True si la centralizada ya tiene N° de nota y fecha de envío (marca ◆ del calendario)."""
    central = _datos_de(fila).get("centralizada") or {}
    return bool(central.get("numero_nota") and central.get("fecha_envio"))


def guardar_centralizada(con, id_expediente, version, centralizada):
    """Guarda datos.centralizada = {numero_cv, numero_nota (GDE validados), fecha_envio} de un expediente CENTRALIZADA."""
    version = _version(version)
    if not isinstance(centralizada, dict):
        raise ErrorValidacion("Faltan los datos de la centralizada.")
    desconocidas = [c for c in centralizada if c not in CLAVES_CENTRALIZADA]
    if desconocidas:
        raise ErrorValidacion("Campos desconocidos: %s." % ", ".join(sorted(desconocidas)))
    nuevos = {
        "numero_cv": _gde_valido(centralizada.get("numero_cv")),
        "numero_nota": _gde_valido(centralizada.get("numero_nota")),
        "fecha_envio": _fecha(centralizada.get("fecha_envio"), "de envío") or "",
    }
    documentos = centralizada.get("documentos")
    if documentos is not None:
        if not isinstance(documentos, dict):
            raise ErrorValidacion("La documentación reunida debe ser documento → sí/no.")
        nuevos["documentos"] = {str(k).strip(): bool(v) for k, v in documentos.items() if str(k).strip()}
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if actual["tipo"] != "CENTRALIZADA":
            raise ErrorNegocio("El expediente %d no es una centralizada." % actual["id"])
        contenido = _datos_de(actual)
        anteriores = (contenido.get("centralizada") or {}).get("documentos")
        if "documentos" not in nuevos and anteriores:  # guardar el IF o la nota no borra la documentación ya marcada
            nuevos["documentos"] = anteriores
        if not nuevos.get("documentos"):
            nuevos.pop("documentos", None)
        contenido["centralizada"] = nuevos
        columnas = {"datos": contenido, "actualizado": db.ahora_utc()}
        # Circuito de la validación centralizada: IF del CV firmado → «CV firmado»; N° de nota y fecha de envío → «Validado».
        if actual["estado"] in ESTADOS_CENTRALIZADA:
            if nuevos["numero_nota"] and nuevos["fecha_envio"]:
                nuevo_estado = "ENVIADO"
            elif nuevos["numero_cv"]:
                nuevo_estado = "FIRMADO"
            else:
                nuevo_estado = "BORRADOR"
            if nuevo_estado != actual["estado"]:
                columnas["estado"] = nuevo_estado
                contenido["historial"].append(dict(_entrada_historial("ESTADO", nuevo_estado), desde=actual["estado"]))
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version, columnas)
    return obtener_expediente(con, id_expediente)


def centralizadas_por_periodo(con, anio, efector=None):
    """Expedientes CENTRALIZADA del año, ordenados por período, con su nota/CV y si ya se enviaron."""
    try:
        anio = int(anio)
    except (TypeError, ValueError):
        raise ErrorValidacion("El año no es válido.") from None
    sql = ("SELECT e.id, e.efector, e.oc, e.sap, p.razon_social, e.periodo, e.estado, e.datos, e.version, "
           "o.doc_requerida_central FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap "
           "LEFT JOIN oc o ON o.numero = e.oc WHERE e.tipo = 'CENTRALIZADA' AND e.estado <> 'ANULADO' AND e.periodo LIKE ?")
    valores = ["%04d-%%" % anio]
    if efector in EFECTORES:
        sql += " AND e.efector = ?"
        valores.append(efector)
    expedientes = []
    for fila in con.execute(sql + " ORDER BY e.periodo, e.oc, e.id", valores):
        fila = dict(fila)
        datos = _datos_de(fila)
        central = datos.get("centralizada") or {}
        expedientes.append({
            "id": fila["id"], "efector": fila["efector"], "oc": fila["oc"], "sap": fila["sap"],
            "razon_social": fila["razon_social"] or "", "periodo": fila["periodo"], "estado": fila["estado"],
            "version": fila["version"], "numero_cv": central.get("numero_cv") or "",
            "numero_nota": central.get("numero_nota") or "", "fecha_envio": central.get("fecha_envio") or "",
            "checklist": datos.get("checklist") or {}, "enviada": centralizada_enviada(fila),
            "documentos": _lista_json(fila["doc_requerida_central"]),
        })
    return {"anio": anio, "expedientes": expedientes}


ESTADO_TABLERO = {"BORRADOR": "en_curso", "CONTROLADO": "en_curso", "EN_FIRMA": "en_curso", "FIRMADO": "cv_firmado",
                  "ENVIADO": "validado"}


CLAVE_PERIODO_DIA_INICIO = "periodo_dia_inicio"  # en oc.extras_cv: la centralizada se valida del día de inicio al anterior


def dia_inicio_centralizada(oc):
    """Día en que arranca cada período de una centralizada: 1 (mes calendario, lo de siempre: Líderes, Aqualine…) salvo
    que la OC tenga tildado «períodos desde el día de inicio» (TECME: del 21 al 20, nombrado por el mes en que termina;
    Praxair, que arranca el 29: del 29 al 28)."""
    extras = oc.get("extras_cv") or {}
    if isinstance(extras, str):
        try:
            extras = json.loads(extras or "{}")
        except ValueError:
            extras = {}
    if not isinstance(extras, dict) or not extras.get(CLAVE_PERIODO_DIA_INICIO):
        return 1
    dia = dia_inicio_de(oc)
    if dia == 1 and oc.get("vig_desde"):
        # La OC guarda días de 1 a 28 (del 29 al 31 queda 1); la centralizada usa el día real del inicio (Praxair: 29).
        dia_vigencia = int(str(oc["vig_desde"])[8:10] or 1)
        if dia_vigencia > 28:
            dia = dia_vigencia
    return dia


def limites_centralizada(oc, periodo):
    """Las centralizadas se validan por mes calendario (o desde el día de inicio de la OC, si lo tiene tildado);
    el primero y el último se recortan a la vigencia (por ejemplo «FEBRERO (14/02/26 al 28/02/26)»)."""
    limites = limites_de_periodo(periodo, dia_inicio_centralizada(oc))
    desde, hasta = limites.desde, limites.hasta
    if oc.get("vig_desde"):
        desde = max(desde, util.fecha_desde_texto(oc["vig_desde"]))
    fin = _fin_vigencia(oc)
    if fin:
        hasta = min(hasta, util.fecha_desde_texto(fin))
    return desde, hasta


def periodos_centralizada(oc):
    """Períodos (AAAA-MM) de la vigencia de una OC centralizada (meses calendario o desde su día de inicio)."""
    return periodos_de_vigencia(dict(oc, dia_inicio_periodo=dia_inicio_centralizada(oc)))


def tablero_centralizadas(con, anio, efector=None, hoy=None):
    """Una fila por OC centralizada y efector que la valida, con el estado de la validación de cada mes del año."""
    try:
        anio = int(anio)
    except (TypeError, ValueError):
        raise ErrorValidacion("El año no es válido.") from None
    hoy = hoy or util.fecha_desde_texto(db.ahora_utc()[:10])
    dias_gracia = int(db.leer_parametros(con).get("dias_gracia", 10))
    validaciones = {}
    for fila in con.execute("SELECT id, oc, efector, periodo, estado, datos FROM expediente "
                            "WHERE tipo = 'CENTRALIZADA' AND estado <> 'ANULADO' ORDER BY id"):
        clave = (fila["oc"], fila["efector"], fila["periodo"])
        validaciones.setdefault(clave, dict(fila))
    filas = []
    for oc in con.execute("SELECT o.*, p.razon_social FROM oc o LEFT JOIN proveedor p ON p.sap = o.sap "
                          "WHERE o.centralizada = 1 AND o.excluida = 0 ORDER BY p.razon_social, o.numero"):
        oc = dict(oc)
        periodos = [p for p in periodos_centralizada(oc) if p.startswith("%04d-" % anio)]
        sueltas = [k for k in validaciones if k[0] == oc["numero"] and (k[2] or "").startswith("%04d-" % anio)]
        if not periodos and not sueltas:
            continue
        for ef in efectores_de_oc(con, oc):
            if efector in EFECTORES and ef != efector:
                continue
            celdas = []
            cerrada = oc_cerrada(con, oc, ef)
            for mes in range(1, 13):
                periodo = "%04d-%02d" % (anio, mes)
                exp = validaciones.get((oc["numero"], ef, periodo))
                if exp is not None:
                    estado = ESTADO_TABLERO.get(exp["estado"], "en_curso")
                elif periodo not in periodos:
                    estado = "fuera"
                else:
                    # Los remitos llegan los primeros días del mes siguiente: hasta `dias_gracia` (10) después del fin
                    # del mes está pendiente, no atrasada (noviembre: pendiente hasta el 10/12).
                    desde, hasta = limites_centralizada(oc, periodo)
                    if hoy < desde:
                        estado = "sin_iniciar"
                    elif hoy <= hasta + timedelta(days=dias_gracia):
                        estado = "pendiente"
                    else:
                        estado = "atrasado"
                central = (_datos_de(exp).get("centralizada") or {}) if exp else {}
                if cerrada and estado in _ESTADOS_QUE_RECLAMAN:
                    estado = "fuera"  # la parte del efector ya se consumió: no hace falta validar más meses
                celdas.append({"periodo": periodo, "estado": estado, "expediente_id": exp["id"] if exp else None,
                               "numero_cv": central.get("numero_cv") or "", "numero_nota": central.get("numero_nota") or "",
                               "fecha_envio": central.get("fecha_envio") or ""})
            filas.append({"oc": oc["numero"], "efector": ef, "razon_social": oc.get("razon_social") or "",
                          "objeto": oc.get("objeto") or "", "celdas": celdas, "cerrada": cerrada})
    return {"anio": anio, "filas": filas}


def nota_central_del_expediente(con, id_expediente):
    """Texto de la Nota a Central de una validación centralizada (para copiar)."""
    ctx = contexto_textos(con, id_expediente)
    return textos.nota_central(ctx)


# --- Mantenimiento correctivo (paso 28) -------------------------------------------

CLAVES_CORRECTIVO = ("procedimiento", "objeto_correctivo", "presupuestos", "informes", "monto_convalidado")


def _importe_renglon_correctivo(con, numero_oc):
    """Importe (centavos) de los renglones de la OC marcados es_correctivo; None si no hay ninguno."""
    fila = con.execute("SELECT COUNT(*) AS n, COALESCE(SUM(importe_centavos), 0) AS total FROM renglon "
                       "WHERE oc = ? AND es_correctivo = 1", (numero_oc,)).fetchone()
    return int(fila["total"]) if fila["n"] else None


def porcentaje_convalidado(monto_convalidado, importe_renglon):
    """monto_convalidado / importe del renglón de correctivo × 100, entero half-up (None si falta un dato)."""
    if monto_convalidado in (None, "") or not importe_renglon:
        return None
    return util.porcentaje_entero(int(monto_convalidado), int(importe_renglon))


def _resumen_correctivo(con, ctx):
    importe = ctx["importe_renglon_correctivo"]
    return {
        "importe_renglon": importe,
        "monto_convalidado": ctx["monto_convalidado"],
        "porcentaje_convalidado": porcentaje_convalidado(ctx["monto_convalidado"], importe),
    }


def _centavos_validos(valor, nombre):
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        raise ErrorValidacion("%s debe ser un importe en centavos (número entero, sin decimales)." % nombre)
    return valor


def _validar_correctivo(correctivo):
    if not isinstance(correctivo, dict):
        raise ErrorValidacion("Faltan los datos del correctivo.")
    desconocidas = [c for c in correctivo if c not in CLAVES_CORRECTIVO]
    if desconocidas:
        raise ErrorValidacion("Campos desconocidos: %s." % ", ".join(sorted(desconocidas)))
    presupuestos = correctivo.get("presupuestos") or []
    if not isinstance(presupuestos, list):
        raise ErrorValidacion("Los presupuestos deben ser una lista.")
    limpios = []
    for i, p in enumerate(presupuestos, start=1):
        if not isinstance(p, dict):
            raise ErrorValidacion("El presupuesto %d no es válido." % i)
        limpios.append({"proveedor": _texto(p.get("proveedor") or "", "proveedor del presupuesto").strip(),
                        "centavos": _centavos_validos(p.get("centavos"), "El presupuesto %d" % i)})
    informes = correctivo.get("informes") or []
    if not isinstance(informes, list):
        raise ErrorValidacion("Los informes deben ser una lista de números GDE.")
    monto = correctivo.get("monto_convalidado")
    return {
        "procedimiento": _texto(correctivo.get("procedimiento") or "", "procedimiento").strip(),
        "objeto_correctivo": _texto(correctivo.get("objeto_correctivo") or "", "objeto del correctivo").strip(),
        "presupuestos": limpios,
        "informes": [g for g in (_gde_valido(i) for i in informes) if g],
        "monto_convalidado": None if monto in (None, "") else _centavos_validos(monto, "El monto a convalidar"),
    }


def guardar_correctivo(con, id_expediente, version, correctivo):
    """Guarda datos.correctivo de un expediente CORRECTIVO (presupuestos e importes en centavos, informes GDE)."""
    version = _version(version)
    nuevos = _validar_correctivo(correctivo)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if actual["tipo"] != "CORRECTIVO":
            raise ErrorNegocio("El expediente %d no es un mantenimiento correctivo." % actual["id"])
        contenido = _datos_de(actual)
        contenido["correctivo"] = nuevos
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version,
                                  {"datos": contenido, "actualizado": db.ahora_utc()})
    return obtener_expediente(con, id_expediente)


def informe_mensual_correctivos(con, mes):
    """Correctivos (no anulados) del período `mes` para el informe mensual a GESP."""
    mes = _periodo(mes)
    filas = con.execute(
        "SELECT e.id, e.oc, e.datos, p.razon_social FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap "
        "WHERE e.tipo = 'CORRECTIVO' AND e.estado <> 'ANULADO' AND e.periodo = ? ORDER BY e.oc, e.id", (mes,),
    )
    resultado = []
    for fila in filas:
        fila = dict(fila)
        datos = _datos_de(fila)
        correctivo = datos.get("correctivo") or {}
        resultado.append({
            "id": fila["id"],
            "expediente": (datos.get("gde") or {}).get("expediente") or "",
            "oc": fila["oc"] or "",
            "procedimiento": correctivo.get("procedimiento") or "",
            "adjudicatario": fila["razon_social"] or "",
            "detalle": correctivo.get("objeto_correctivo") or "",
            "monto": correctivo.get("monto_convalidado"),
        })
    return resultado


# --- Pago eventual (paso 29) ------------------------------------------------------

CLAVES_EVENTUAL = (
    "tipo_factura", "establecimiento", "establecimiento_detallado", "tipo_servicio", "docfi", "orden_docfi",
    "remito", "documento_remito", "orden_remito", "providencia_informe", "orden_informe", "cargo_responsable",
    "responsable", "cuit", "orden_compra", "vencimiento_oc", "expediente_anterior", "providencia_prorroga",
    "orden_prorroga", "gerencia", "nota_autorizacion", "orden_autorizacion",
)


def _validar_eventual(eventual):
    if not isinstance(eventual, dict):
        raise ErrorValidacion("Faltan los datos de la solicitud de pago eventual.")
    desconocidas = [c for c in eventual if c not in CLAVES_EVENTUAL]
    if desconocidas:
        raise ErrorValidacion("Campos desconocidos: %s." % ", ".join(sorted(desconocidas)))
    limpio = {}
    for clave in CLAVES_EVENTUAL:
        valor = eventual.get(clave)
        if isinstance(valor, int) and not isinstance(valor, bool):
            valor = str(valor)
        limpio[clave] = _texto(valor or "", clave).strip()
    limpio["tipo_factura"] = limpio["tipo_factura"].upper()
    if limpio["tipo_factura"] not in ("", "B", "C"):
        raise ErrorValidacion('El tipo de factura del pago eventual debe ser "B" o "C".')
    if limpio["orden_compra"]:
        limpio["orden_compra"] = util.sap_sin_ceros(limpio["orden_compra"])
    limpio["vencimiento_oc"] = _fecha(limpio["vencimiento_oc"], "de vencimiento de la OC") or ""
    return limpio


def guardar_eventual(con, id_expediente, version, eventual):
    """Guarda datos.eventual (campos de la solicitud de pago eventual) de un expediente EVENTUAL."""
    version = _version(version)
    nuevos = _validar_eventual(eventual)
    with db.transaccion(con):
        actual = _leer_expediente(con, id_expediente)
        _no_anulado(actual)
        if actual["tipo"] != "EVENTUAL":
            raise ErrorNegocio("El expediente %d no es un pago eventual." % actual["id"])
        contenido = _datos_de(actual)
        contenido["eventual"] = nuevos
        db.actualizar_con_version(con, "expediente", {"id": actual["id"]}, version,
                                  {"datos": contenido, "actualizado": db.ahora_utc()})
    return obtener_expediente(con, id_expediente)


def _eventual_para_textos(con, exp, oc, remitos):
    """datos.eventual con valores por defecto tomados de la OC, el proveedor y los remitos cuando falta un campo."""
    proveedor = db.leer_fila(con, "proveedor", {"sap": exp["sap"]}) if exp.get("sap") else None
    primero = next((r["numero"] for r in remitos if not r.get("es_equipo_comodato")), "")
    valores = {
        "remito": primero,
        "cuit": proveedor["cuit"] if proveedor else "",
        "orden_compra": exp.get("oc") or "",
        "vencimiento_oc": (oc["vig_hasta"] or "") if oc else "",
    }
    guardado = exp["datos"].get("eventual") or {}
    valores.update({k: v for k, v in guardado.items() if v not in (None, "")})
    return valores


# --- Servicios del CASPH: AySA y Edenor (paso 30) -----------------------------------

EMPRESAS_SERVICIO_CASPH = ("AYSA", "EDENOR")


def texto_servicio_casph(datos):
    """Valida el pedido de POST /api/textos/servicio-casph y devuelve {"parrafos": [2 strings]}."""
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos de la autorización.")
    empresa = datos.get("empresa")
    if empresa not in EMPRESAS_SERVICIO_CASPH:
        raise ErrorValidacion("Elegí la empresa: AYSA o EDENOR.")
    factura = _texto(datos.get("factura"), "factura")
    if not factura:
        raise ErrorValidacion("Falta el N° de factura.")
    centavos = _centavos_validos(datos.get("centavos"), "El importe")
    mes = _texto(datos.get("mes"), "mes").lower()
    if mes not in util.MESES:
        raise ErrorValidacion("El mes no es válido (se espera el nombre del mes, por ejemplo agosto).")
    anio = datos.get("anio")
    if isinstance(anio, str) and anio.strip().isdigit():
        anio = int(anio)
    if isinstance(anio, bool) or not isinstance(anio, int) or not 2000 <= anio <= 2100:
        raise ErrorValidacion("El año no es válido.")
    expediente = _gde_valido(datos.get("expediente"))
    if not expediente:
        raise ErrorValidacion("Falta el N° de expediente.")
    return {"parrafos": textos.autorizacion_servicio_casph(empresa, factura, centavos, mes, anio, expediente)}


# --- Resumen del expediente (ficha estilo registro) ---------------------------------------

ETAPAS = (("remitos", "Remitos"), ("cv", "Certificado"), ("ingreso_sap", "Ingreso SAP"), ("factura", "Factura y SII"),
          ("caratulacion", "Caratulación"), ("gde", "Carga en GDE"), ("factura_sap", "Factura SAP"), ("cierre", "Cierre"))
_ESTADOS_TERMINADOS = ("COMPLETO", "ENVIADO", "CONTABILIZADO", "CERRADO", "FINALIZADO")


def etapas_del_expediente(exp):
    """Las 8 etapas del trámite con `hecha` y un detalle corto (lo ya tramitado o migrado cuenta como hecho)."""
    datos = exp["datos"] if isinstance(exp.get("datos"), dict) else _datos_de(exp)
    gde = datos.get("gde") or {}
    tramite = datos.get("tramite") or {}
    remitos = [r for r in datos.get("remitos") or [] if not r.get("es_equipo_comodato")]
    terminado = exp["estado"] in _ESTADOS_TERMINADOS
    faltan = faltan_if(datos)
    hechas = {
        "remitos": bool(remitos),
        "cv": bool(gde.get("cv")),
        "ingreso_sap": bool(tramite.get("ingreso_sap")),
        "factura": bool((datos.get("factura") or {}).get("numero")),
        "caratulacion": bool(gde.get("expediente")),
        "gde": not [c for c in faltan if c != "contabilizacion"],
        "factura_sap": bool(tramite.get("factura_sap") or tramite.get("factura_sap_doc")),
        "cierre": bool(tramite.get("pase")) or terminado,
    }
    detalles = {
        "remitos": "%d cargado%s" % (len(remitos), "" if len(remitos) == 1 else "s") if remitos else "Falta cargar",
        "cv": "Firmado" if gde.get("cv") else ("A la firma" if tramite.get("cv_en_firma") else "Sin enviar a firma"),
        "ingreso_sap": "Ingresado" if tramite.get("ingreso_sap") else "Sin marcar",
        "factura": (datos.get("factura") or {}).get("numero") or "Falta la factura",
        "caratulacion": "EX cargado" if gde.get("expediente") else "Falta el EX",
        "gde": "Completa" if hechas["gde"] else "Falta " + ", ".join(dict(IF_DEL_PASE)[c] for c in faltan[:2] if c != "contabilizacion"),
        "factura_sap": {"DEFINITIVA": "Definitiva", "PRELIMINAR": "Preliminar"}.get(tramite.get("factura_sap_estado"),
                                                                                    "Ingresada" if hechas["factura_sap"] else "Sin ingresar"),
        "cierre": "Pase dado" if tramite.get("pase") else ("Terminado" if terminado else "Sin pase"),
    }
    return [{"clave": clave, "nombre": nombre, "hecha": terminado or hechas[clave], "detalle": detalles[clave]}
            for clave, nombre in ETAPAS]


def instancia_del_expediente(exp):
    """En qué anda el expediente, en palabras: {texto, tono, detalle} (para la pastilla y la tarjeta del resumen)."""
    datos = exp["datos"] if isinstance(exp.get("datos"), dict) else _datos_de(exp)
    gde = datos.get("gde") or {}
    tramite = datos.get("tramite") or {}
    estado = exp["estado"]
    fijas = {"ANULADO": ("Anulado", "error"), "PENDIENTE": ("Pendiente", "aviso"), "COMPLETO": ("Completo", "exito"),
             "ENVIADO": ("Enviado", "info"), "CONTABILIZADO": ("Cerrado", "exito"), "CERRADO": ("Cerrado", "exito"),
             "FINALIZADO": ("Finalizado", "exito"), "FIRMADO": ("Firmado", "violeta"), "EN_FIRMA": ("A la firma", "violeta")}
    if estado in fijas:
        texto, tono = fijas[estado]
        detalle = {"EN_FIRMA": "Autorización de pago", "FIRMADO": "Autorización firmada · falta el pase",
                   "PENDIENTE": exp.get("motivo_pendiente") or "", "COMPLETO": "Pase a Contable dado"}.get(estado, "")
    elif tramite.get("cv_en_firma") and not gde.get("cv"):
        texto, tono, detalle = "A la firma", "violeta", "Certificado de validación"
    elif estado == "CONTROLADO":
        texto, tono, detalle = "Controlado", "info", "Caratulado · en carga a GDE"
    else:
        texto, tono, detalle = "En proceso", "neutra", ""
    return {"texto": texto, "tono": tono, "detalle": detalle}


# --- Comunicaciones y contactos (seguimiento estilo CRM) ------------------------------------

VIAS_COMUNICACION = ("Mail", "Teléfono", "Nota GDE", "En persona", "WhatsApp", "Otra")
SENTIDOS_COMUNICACION = ("ENVIADA", "RECIBIDA")
MAX_PLAZO_DIAS = 90


def _leer_comunicacion(con, id_comunicacion):
    fila = db.leer_fila(con, "comunicacion", {"id": _entero(id_comunicacion, "comunicación")})
    if fila is None:
        raise NoEncontrado("No existe la comunicación %s." % id_comunicacion)
    return fila


def _con_nombres(con, fila):
    """La comunicación con el proveedor y el expediente para mostrar, y los días desde su fecha."""
    proveedor = db.leer_fila(con, "proveedor", {"sap": fila["sap"]}) if fila.get("sap") else None
    fila["razon_social"] = proveedor["razon_social"] if proveedor else ""
    return fila


def _campos_comunicacion(datos):
    """Valida los campos que se cargan o se editan de una comunicación."""
    fecha = _fecha(datos.get("fecha"), "de la comunicación", permitir_vacio=False)
    via = datos.get("via")
    if via not in VIAS_COMUNICACION:
        raise ErrorValidacion("Elegí la vía: %s." % ", ".join(VIAS_COMUNICACION))
    sentido = datos.get("sentido")
    if sentido not in SENTIDOS_COMUNICACION:
        raise ErrorValidacion("Indicá si la comunicación fue enviada o recibida.")
    asunto = _texto(datos.get("asunto"), "asunto")
    if not asunto:
        raise ErrorValidacion("Escribí el asunto de la comunicación.")
    plazo = _entero(datos.get("plazo_dias") if datos.get("plazo_dias") not in (None, "") else 3, "plazo", minimo=0)
    if plazo > MAX_PLAZO_DIAS:
        raise ErrorValidacion("El plazo para el recordatorio es de hasta %d días." % MAX_PLAZO_DIAS)
    return {"fecha": fecha, "via": via, "sentido": sentido, "con_quien": _texto(datos.get("con_quien"), "con quién"),
            "asunto": asunto, "detalle": _texto(datos.get("detalle"), "detalle"),
            "requiere_respuesta": 1 if datos.get("requiere_respuesta") else 0, "plazo_dias": plazo,
            "urgente": 1 if datos.get("urgente") else 0}


def crear_comunicacion(con, datos):
    """Alta de una comunicación (de un expediente o general de un proveedor). Si queda pendiente de respuesta, a los
    `plazo_dias` aparece en Inicio hasta que se resuelve o se anula. Con `mail` (leído de Gmail por el servidor) queda
    vinculado a ese mail."""
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos de la comunicación.")
    campos = _campos_comunicacion(datos)
    mail = _datos_mail(datos["mail"]) if datos.get("mail") else None
    expediente_id = datos.get("expediente_id")
    sap = util.sap_sin_ceros(_texto(datos.get("sap"), "proveedor")) or None
    with db.transaccion(con):
        if expediente_id not in (None, ""):
            expediente = _leer_expediente(con, expediente_id)
            expediente_id = expediente["id"]
            sap = sap or expediente["sap"]
        else:
            expediente_id = None
        if sap and db.leer_fila(con, "proveedor", {"sap": sap}) is None:
            raise ErrorValidacion("No existe el proveedor SAP %s." % sap)
        nuevo = db.insertar(con, "comunicacion", dict(
            campos, expediente_id=expediente_id, sap=sap, estado="PENDIENTE" if campos["requiere_respuesta"] else "REGISTRADA",
            usuario=db.usuario_actual(), creado=db.ahora_utc()))
        if mail:
            _insertar_mail(con, nuevo, None, mail)
    return _con_nombres(con, _leer_comunicacion(con, nuevo))


def editar_comunicacion(con, id_comunicacion, version, cambios):
    """Corrige fecha, vía, sentido, con quién, asunto, detalle, si espera respuesta, el plazo y si es urgente. Una registrada o pendiente
    pasa a pendiente o registrada según «espera respuesta»; una resuelta sigue resuelta; una anulada no se edita."""
    version = _version(version)
    if not isinstance(cambios, dict) or not cambios:
        raise ErrorValidacion("No hay cambios para guardar.")
    with db.transaccion(con):
        actual = _leer_comunicacion(con, id_comunicacion)
        if actual["estado"] == "ANULADA":
            raise ErrorNegocio("Una comunicación anulada no se edita.")
        base = {c: actual[c] for c in ("fecha", "via", "sentido", "con_quien", "asunto", "detalle", "requiere_respuesta",
                                       "plazo_dias", "urgente")}
        base.update({c: v for c, v in cambios.items() if c in base})
        nuevos = _campos_comunicacion(base)
        if actual["estado"] in ("REGISTRADA", "PENDIENTE"):
            nuevos["estado"] = "PENDIENTE" if nuevos["requiere_respuesta"] else "REGISTRADA"
        nuevos = {c: v for c, v in nuevos.items() if actual.get(c) != v}
        if nuevos:
            db.actualizar_con_version(con, "comunicacion", {"id": actual["id"]}, version, nuevos)
        elif actual["version"] != version:
            raise db.ConflictoVersion()
    return _con_nombres(con, _leer_comunicacion(con, id_comunicacion))


SENTIDOS_ACTUALIZACION = ("ENVIADA", "RECIBIDA", "NOTA")


def _leer_actualizacion(con, id_actualizacion):
    fila = db.leer_fila(con, "comunicacion_actualizacion", {"id": _entero(id_actualizacion, "actualización")})
    if fila is None:
        raise NoEncontrado("No existe la actualización %s." % id_actualizacion)
    return fila


def _campos_actualizacion(datos):
    fecha = _fecha(datos.get("fecha"), "de la actualización", permitir_vacio=False)
    sentido = datos.get("sentido")
    if sentido not in SENTIDOS_ACTUALIZACION:
        raise ErrorValidacion("Indicá si la actualización es enviada, recibida o una nota interna.")
    via = datos.get("via") or ""
    if sentido == "NOTA":
        via = ""
    elif via not in VIAS_COMUNICACION:
        raise ErrorValidacion("Elegí la vía: %s." % ", ".join(VIAS_COMUNICACION))
    texto = _texto(datos.get("texto"), "texto")
    if not texto:
        raise ErrorValidacion("Escribí la actualización.")
    return {"fecha": fecha, "sentido": sentido, "via": via, "con_quien": _texto(datos.get("con_quien"), "con quién"),
            "texto": texto}


def agregar_actualizacion(con, id_comunicacion, version, datos):
    """Suma una actualización al hilo de la comunicación. Con `estado` RESUELTA la resuelve (la resolución es el texto) y
    con PENDIENTE la deja (o la vuelve a dejar) esperando respuesta; el recordatorio cuenta desde la última actualización."""
    version = _version(version)
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos de la actualización.")
    campos = _campos_actualizacion(datos)
    estado = datos.get("estado") or ""
    if estado not in ("", "PENDIENTE", "RESUELTA"):
        raise ErrorValidacion("La actualización puede dejar la comunicación pendiente o resuelta.")
    with db.transaccion(con):
        actual = _leer_comunicacion(con, id_comunicacion)
        if actual["estado"] == "ANULADA":
            raise ErrorNegocio("La comunicación está anulada: no se le agregan actualizaciones.")
        if estado == "RESUELTA" and actual["estado"] != "RESUELTA":
            cambios = {"estado": "RESUELTA", "resolucion": campos["texto"], "fecha_resuelta": campos["fecha"]}
        elif estado == "PENDIENTE" and actual["estado"] != "PENDIENTE":
            cambios = {"estado": "PENDIENTE", "requiere_respuesta": 1, "fecha_resuelta": None}
        else:
            cambios = {}
        if cambios:
            db.actualizar_con_version(con, "comunicacion", {"id": actual["id"]}, version, cambios)
        elif actual["version"] != version:
            raise db.ConflictoVersion()
        db.insertar(con, "comunicacion_actualizacion", dict(campos, comunicacion_id=actual["id"], usuario=db.usuario_actual(),
                                                           creado=db.ahora_utc()))
    return _con_nombres(con, _leer_comunicacion(con, id_comunicacion))


def editar_actualizacion(con, id_actualizacion, version, cambios):
    version = _version(version)
    if not isinstance(cambios, dict) or not cambios:
        raise ErrorValidacion("No hay cambios para guardar.")
    with db.transaccion(con):
        actual = _leer_actualizacion(con, id_actualizacion)
        if actual["anulada"]:
            raise ErrorNegocio("Una actualización anulada no se edita.")
        base = {c: actual[c] for c in ("fecha", "sentido", "via", "con_quien", "texto")}
        base.update({c: v for c, v in cambios.items() if c in base})
        nuevos = {c: v for c, v in _campos_actualizacion(base).items() if actual.get(c) != v}
        if nuevos:
            db.actualizar_con_version(con, "comunicacion_actualizacion", {"id": actual["id"]}, version, nuevos)
        elif actual["version"] != version:
            raise db.ConflictoVersion()
    return _leer_actualizacion(con, id_actualizacion)


def anular_actualizacion(con, id_actualizacion, version, motivo):
    """No se borra: queda anulada (tachada en el hilo) con su motivo."""
    version = _version(version)
    motivo = _texto(motivo, "motivo")
    if not motivo:
        raise ErrorValidacion("Escribí el motivo de la anulación.")
    with db.transaccion(con):
        actual = _leer_actualizacion(con, id_actualizacion)
        if actual["anulada"]:
            raise ErrorNegocio("La actualización ya está anulada.")
        db.actualizar_con_version(con, "comunicacion_actualizacion", {"id": actual["id"]}, version,
                                  {"anulada": 1, "motivo_anulacion": motivo}, accion="ANULACION")
        for vinculo in con.execute("SELECT id, version FROM comunicacion_mail WHERE actualizacion_id = ? AND anulado = 0",
                                   (actual["id"],)).fetchall():  # el mail de esa actualización deja de estar vinculado
            db.actualizar_con_version(con, "comunicacion_mail", {"id": vinculo["id"]}, vinculo["version"], {"anulado": 1},
                                      accion="ANULACION")
    return _leer_actualizacion(con, id_actualizacion)


def _actualizaciones_de(con, ids):
    """Actualizaciones de cada comunicación, en orden (fecha y alta)."""
    hilos = {i: [] for i in ids}
    for i in range(0, len(ids), 500):
        tanda = ids[i:i + 500]
        for fila in con.execute("SELECT * FROM comunicacion_actualizacion WHERE comunicacion_id IN (%s) ORDER BY fecha, id"
                                % ",".join("?" * len(tanda)), tanda):
            hilos[fila["comunicacion_id"]].append(dict(fila))
    return hilos


def resolver_comunicacion(con, id_comunicacion, version, resolucion=""):
    """Una comunicación pendiente queda resuelta (con cómo se resolvió, si se escribe) y deja de recordarse."""
    version = _version(version)
    with db.transaccion(con):
        actual = _leer_comunicacion(con, id_comunicacion)
        if actual["estado"] != "PENDIENTE":
            raise ErrorNegocio("Solo se resuelve una comunicación pendiente.")
        db.actualizar_con_version(con, "comunicacion", {"id": actual["id"]}, version, {
            "estado": "RESUELTA", "resolucion": _texto(resolucion, "resolución"), "fecha_resuelta": db.ahora_utc()[:10]})
    return _con_nombres(con, _leer_comunicacion(con, id_comunicacion))


def anular_comunicacion(con, id_comunicacion, version, motivo):
    """No se borra: queda ANULADA con su motivo (y su evento ANULACION)."""
    version = _version(version)
    motivo = _texto(motivo, "motivo")
    if not motivo:
        raise ErrorValidacion("Escribí el motivo de la anulación.")
    with db.transaccion(con):
        actual = _leer_comunicacion(con, id_comunicacion)
        if actual["estado"] == "ANULADA":
            raise ErrorNegocio("La comunicación ya está anulada.")
        db.actualizar_con_version(con, "comunicacion", {"id": actual["id"]}, version,
                                  {"estado": "ANULADA", "motivo_anulacion": motivo}, accion="ANULACION")
    return _con_nombres(con, _leer_comunicacion(con, id_comunicacion))


def listar_comunicaciones(con, expediente_id=None, sap=None, estado=None, efector=None, hoy=None):
    """Comunicaciones (las más nuevas primero) con proveedor, expediente, días desde su fecha y si el recordatorio venció."""
    hoy = _fecha_hoy(hoy)
    sql = ("SELECT c.*, p.razon_social, e.oc AS expediente_oc, e.periodo AS expediente_periodo FROM comunicacion c "
           "LEFT JOIN proveedor p ON p.sap = c.sap LEFT JOIN expediente e ON e.id = c.expediente_id")
    condiciones, valores = [], []
    if expediente_id not in (None, ""):
        condiciones.append("c.expediente_id = ?")
        valores.append(_entero(expediente_id, "expediente"))
    if sap:
        condiciones.append("c.sap = ?")
        valores.append(util.sap_sin_ceros(str(sap)))
    if estado:
        condiciones.append("c.estado = ?")
        valores.append(estado)
    if efector in EFECTORES:
        condiciones.append("(e.efector = ? OR c.expediente_id IS NULL)")
        valores.append(efector)
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    filas = [dict(fila) for fila in con.execute(sql, valores)]
    hilos = _actualizaciones_de(con, [f["id"] for f in filas])
    mails = _mails_de(con, [f["id"] for f in filas])
    for fila in filas:
        fila["razon_social"] = fila["razon_social"] or ""
        fila["actualizaciones"] = hilos[fila["id"]]
        fila["mails"] = mails[fila["id"]]
        por_actualizacion = {m["actualizacion_id"]: m for m in fila["mails"] if m["actualizacion_id"]}
        for a in fila["actualizaciones"]:
            a["mail"] = por_actualizacion.get(a["id"])
        fila["ultima_actividad"] = max([fila["fecha"]] + [a["fecha"] for a in fila["actualizaciones"] if not a["anulada"]])
        dias = (hoy - util.fecha_desde_texto(fila["ultima_actividad"])).days
        fila["dias"] = dias
        fila["vencida"] = fila["estado"] == "PENDIENTE" and dias >= fila["plazo_dias"]
    filas.sort(key=lambda f: (f["ultima_actividad"], f["id"]), reverse=True)
    # Las urgentes que siguen abiertas van primero.
    filas.sort(key=lambda f: not (f["urgente"] and f["estado"] in ("REGISTRADA", "PENDIENTE")))
    return filas


def _alertas_comunicaciones(con, hoy):
    alertas = []
    for c in listar_comunicaciones(con, estado="PENDIENTE", hoy=hoy):
        quien = c["razon_social"] or c["con_quien"] or "sin proveedor"
        if c["urgente"] and not c["vencida"]:  # urgente: se recuerda desde el primer día
            alertas.append(_alerta("comunicacion_urgente", 1, "Urgente sin responder (%s) — %s: %s" % (
                hace_dias(c["dias"]), quien, c["asunto"]), oc=c["expediente_oc"], expediente_id=c["expediente_id"],
                fecha=c["fecha"]))
            alertas[-1]["comunicacion_id"] = c["id"]
            continue
        if not c["vencida"]:
            continue
        alertas.append(_alerta(
            "comunicacion_sin_responder", 1 if c["urgente"] or c["dias"] >= 2 * max(c["plazo_dias"], 1) else 2,
            "%s%s sin responder hace %d día%s — %s: %s" % ("Urgente: " if c["urgente"] else "",
                                                         "Consulta" if c["sentido"] == "RECIBIDA" else "Comunicación",
                                                         c["dias"], "" if c["dias"] == 1 else "s", quien, c["asunto"]),
            oc=c["expediente_oc"], expediente_id=c["expediente_id"], fecha=c["fecha"]))
        alertas[-1]["comunicacion_id"] = c["id"]
    return alertas


def hace_dias(dias):
    return "hoy" if dias <= 0 else "hace 1 día" if dias == 1 else "hace %d días" % dias


# --- Mails de Gmail vinculados a comunicaciones -------------------------------------------------------------------
# El servidor lee el mail (red, fuera de la transacción) con `correo.leer_mail` y pasa sus datos acá. En la base solo
# queda la referencia (Message-ID, de, para, asunto, fecha, adjuntos); el texto va a la actualización del hilo.

MAX_ADJUNTOS_MAIL = 30


def enlace_gmail(message_id):
    """Abre el mail en Gmail buscándolo por su Message-ID (sirve aunque cambie de carpeta)."""
    valor = str(message_id or "").strip().strip("<>")
    return "https://mail.google.com/mail/#search/rfc822msgid%3A" + quote(valor, safe="@.-_+") if valor else ""


def _datos_mail(mail):
    if not isinstance(mail, dict) or not str(mail.get("message_id") or "").strip():
        raise ErrorValidacion("Falta el mail para vincular.")
    adjuntos = [str(a)[:200] for a in (mail.get("adjuntos") or []) if str(a).strip()][:MAX_ADJUNTOS_MAIL]
    fecha = str(mail.get("fecha") or "")
    return {"message_id": str(mail["message_id"]).strip()[:500], "de": _texto(mail.get("de"), "remitente")[:500],
            "para": _texto(mail.get("para"), "destinatarios")[:2000], "asunto": _texto(mail.get("asunto"), "asunto")[:500],
            "fecha_mail": fecha if re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha) else "",
            "adjuntos": json.dumps(adjuntos, ensure_ascii=False, sort_keys=True)}


def _insertar_mail(con, id_comunicacion, id_actualizacion, mail):
    repetido = con.execute("SELECT 1 FROM comunicacion_mail WHERE comunicacion_id = ? AND message_id = ? AND anulado = 0",
                           (id_comunicacion, mail["message_id"])).fetchone()
    if repetido is not None:
        raise ErrorNegocio("Ese mail ya está vinculado a esta comunicación.")
    return db.insertar(con, "comunicacion_mail", dict(mail, comunicacion_id=id_comunicacion,
                                                       actualizacion_id=id_actualizacion, usuario=db.usuario_actual(),
                                                       creado=db.ahora_utc()))


def _asunto_sin_prefijos(asunto):
    return re.sub(r"^(\s*(re|rv|fw|fwd|tr)\s*:\s*)+", "", util.normalizar_texto(asunto or "")).strip()


def vincular_mail(con, id_comunicacion, version, mail, estado=""):
    """Suma el mail al hilo de la comunicación como actualización (enviada o recibida, por Mail, con su texto) y deja
    la referencia para abrirlo en Gmail. `estado` como en `agregar_actualizacion` (resolver o dejar pendiente)."""
    if not isinstance(mail, dict):
        raise ErrorValidacion("Falta el mail para vincular.")
    datos = _datos_mail(mail)
    with db.transaccion(con):
        comunicacion = _leer_comunicacion(con, id_comunicacion)
        # El asunto va al hilo solo si no es el de la comunicación (con o sin «RE:», «RV:»…).
        mismo = _asunto_sin_prefijos(datos["asunto"]) == _asunto_sin_prefijos(comunicacion["asunto"])
        texto = "\n\n".join(x for x in ("" if mismo or not datos["asunto"] else "Asunto: " + datos["asunto"],
                                           str(mail.get("texto") or "").strip()) if x) or "(mail sin texto)"
        if con.execute("SELECT 1 FROM comunicacion_mail WHERE comunicacion_id = ? AND message_id = ? AND anulado = 0",
                       (comunicacion["id"], datos["message_id"])).fetchone() is not None:
            raise ErrorNegocio("Ese mail ya está vinculado a esta comunicación.")
        agregar_actualizacion(con, comunicacion["id"], version, {
            "fecha": datos["fecha_mail"] or util.iso(_fecha_hoy(None)),
            "sentido": "ENVIADA" if mail.get("sentido") == "ENVIADA" else "RECIBIDA", "via": "Mail",
            "con_quien": datos["de"] if mail.get("sentido") != "ENVIADA" else datos["para"], "texto": texto,
            "estado": estado})
        id_actualizacion = con.execute("SELECT MAX(id) FROM comunicacion_actualizacion WHERE comunicacion_id = ?",
                                       (comunicacion["id"],)).fetchone()[0]
        _insertar_mail(con, comunicacion["id"], id_actualizacion, datos)
    return _con_nombres(con, _leer_comunicacion(con, id_comunicacion))


def desvincular_mail(con, id_vinculo, version):
    """Saca el mail de la comunicación (no se borra: queda anulado). La actualización del hilo, si la hay, se anula
    aparte."""
    version = _version(version)
    with db.transaccion(con):
        fila = db.leer_fila(con, "comunicacion_mail", {"id": _entero(id_vinculo, "mail")})
        if fila is None:
            raise NoEncontrado("No existe ese mail vinculado.")
        if fila["anulado"]:
            raise ErrorNegocio("Ese mail ya no está vinculado.")
        db.actualizar_con_version(con, "comunicacion_mail", {"id": fila["id"]}, version, {"anulado": 1},
                                  accion="ANULACION")
    return _con_nombres(con, _leer_comunicacion(con, fila["comunicacion_id"]))


def _mails_de(con, ids):
    mails = {i: [] for i in ids}
    for i in range(0, len(ids), 500):
        tanda = ids[i:i + 500]
        for fila in con.execute("SELECT * FROM comunicacion_mail WHERE anulado = 0 AND comunicacion_id IN (%s) "
                                "ORDER BY fecha_mail, id" % ",".join("?" * len(tanda)), tanda):
            m = dict(fila)
            m["adjuntos"] = json.loads(m["adjuntos"] or "[]")
            m["enlace"] = enlace_gmail(m["message_id"])
            mails[m["comunicacion_id"]].append(m)
    return mails


def direcciones_de_proveedor(con, sap):
    """Mails del proveedor y de sus contactos activos (para buscar en Gmail lo que se habló con él)."""
    sap = util.sap_sin_ceros(str(sap or ""))
    textos_mail = [f[0] for f in con.execute("SELECT email FROM proveedor WHERE sap = ?", (sap,))]
    textos_mail += [f[0] for f in con.execute("SELECT email FROM contacto WHERE sap = ? AND activo = 1", (sap,))]
    direcciones = []
    for texto in textos_mail:
        for d in re.findall(r"[^\s,;<>()\"]+@[^\s,;<>()\"]+", texto or ""):
            if d.lower() not in direcciones:
                direcciones.append(d.lower())
    return direcciones


# --- Anotaciones del expediente (pendientes y recordatorios internos) -------------------------

MAX_ANOTACION = 2000


def _leer_anotacion(con, id_anotacion):
    fila = db.leer_fila(con, "anotacion", {"id": _entero(id_anotacion, "anotación")})
    if fila is None:
        raise NoEncontrado("No existe la anotación %s." % id_anotacion)
    return fila


def _texto_anotacion(valor):
    texto = _texto(valor, "anotación")
    if not texto:
        raise ErrorValidacion("Escribí la anotación.")
    if len(texto) > MAX_ANOTACION:
        raise ErrorValidacion("La anotación es muy larga (hasta %d caracteres)." % MAX_ANOTACION)
    return texto


def listar_anotaciones(con, expediente_id):
    """Anotaciones del expediente: abiertas primero (las importantes arriba), después resueltas y anuladas."""
    _leer_expediente(con, expediente_id)
    orden = {"ABIERTA": 0, "RESUELTA": 1, "ANULADA": 2}
    filas = [dict(f) for f in con.execute("SELECT * FROM anotacion WHERE expediente_id = ?", (int(expediente_id),))]
    filas.sort(key=lambda a: (orden[a["estado"]], -a["importante"], a["creado"]), reverse=False)
    return filas


def crear_anotacion(con, expediente_id, datos):
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos de la anotación.")
    texto = _texto_anotacion(datos.get("texto"))
    with db.transaccion(con):
        expediente = _leer_expediente(con, expediente_id)
        nuevo = db.insertar(con, "anotacion", {
            "expediente_id": expediente["id"], "texto": texto, "importante": 1 if datos.get("importante") else 0,
            "estado": "ABIERTA", "usuario": db.usuario_actual(), "creado": db.ahora_utc()})
    return _leer_anotacion(con, nuevo)


def editar_anotacion(con, id_anotacion, version, cambios):
    """Cambia el texto, si es importante, o la marca resuelta (`resuelta`: true) o la reabre (false)."""
    version = _version(version)
    if not isinstance(cambios, dict) or not cambios:
        raise ErrorValidacion("No hay cambios para guardar.")
    with db.transaccion(con):
        actual = _leer_anotacion(con, id_anotacion)
        if actual["estado"] == "ANULADA":
            raise ErrorNegocio("Una anotación anulada no se edita.")
        nuevos = {}
        if "texto" in cambios:
            nuevos["texto"] = _texto_anotacion(cambios["texto"])
        if "importante" in cambios:
            nuevos["importante"] = 1 if cambios["importante"] else 0
        if "resuelta" in cambios:
            if cambios["resuelta"]:
                nuevos.update(estado="RESUELTA", fecha_resuelta=actual["fecha_resuelta"] or db.ahora_utc()[:10])
            else:
                nuevos.update(estado="ABIERTA", fecha_resuelta=None)
        nuevos = {c: v for c, v in nuevos.items() if actual.get(c) != v}
        if nuevos:
            db.actualizar_con_version(con, "anotacion", {"id": actual["id"]}, version, nuevos)
        elif actual["version"] != version:
            raise db.ConflictoVersion()
    return _leer_anotacion(con, id_anotacion)


def anular_anotacion(con, id_anotacion, version):
    """No se borra: queda ANULADA (tachada) y deja de contar."""
    version = _version(version)
    with db.transaccion(con):
        actual = _leer_anotacion(con, id_anotacion)
        if actual["estado"] == "ANULADA":
            raise ErrorNegocio("La anotación ya está anulada.")
        db.actualizar_con_version(con, "anotacion", {"id": actual["id"]}, version, {"estado": "ANULADA"}, accion="ANULACION")
    return _leer_anotacion(con, id_anotacion)


def _leer_contacto(con, id_contacto):
    fila = db.leer_fila(con, "contacto", {"id": _entero(id_contacto, "contacto")})
    if fila is None:
        raise NoEncontrado("No existe el contacto %s." % id_contacto)
    return fila


_CAMPOS_CONTACTO = ("nombre", "cargo", "email", "telefono")


def crear_contacto(con, sap, datos):
    if not isinstance(datos, dict):
        raise ErrorValidacion("Faltan los datos del contacto.")
    limpio = {c: _texto(datos.get(c), c) for c in _CAMPOS_CONTACTO}
    if not limpio["nombre"]:
        raise ErrorValidacion("Escribí el nombre del contacto.")
    sap = util.sap_sin_ceros(str(sap or ""))
    with db.transaccion(con):
        if db.leer_fila(con, "proveedor", {"sap": sap}) is None:
            raise NoEncontrado("No existe el proveedor SAP %s." % sap)
        nuevo = db.insertar(con, "contacto", dict(limpio, sap=sap, activo=1))
    return _leer_contacto(con, nuevo)


def editar_contacto(con, id_contacto, version, cambios):
    """Edita nombre, cargo, mail o teléfono; `activo: false` lo da de baja (no se borra)."""
    version = _version(version)
    if not isinstance(cambios, dict):
        raise ErrorValidacion("Faltan los cambios del contacto.")
    limpio = {c: _texto(cambios[c], c) for c in _CAMPOS_CONTACTO if c in cambios}
    if "nombre" in limpio and not limpio["nombre"]:
        raise ErrorValidacion("El contacto tiene que tener nombre.")
    if "activo" in cambios:
        limpio["activo"] = 1 if cambios["activo"] else 0
    if not limpio:
        raise ErrorValidacion("No hay cambios para guardar.")
    with db.transaccion(con):
        actual = _leer_contacto(con, id_contacto)
        db.actualizar_con_version(con, "contacto", {"id": actual["id"]}, version, limpio)
    return _leer_contacto(con, id_contacto)


def listar_proveedores(con, buscar=""):
    """Proveedores con cuántas OC, expedientes en curso y comunicaciones pendientes tienen."""
    sql = ("SELECT p.*, "
           "(SELECT COUNT(*) FROM oc WHERE oc.sap = p.sap) AS ocs, "
           "(SELECT COUNT(*) FROM expediente e WHERE e.sap = p.sap AND e.tipo <> 'CENTRALIZADA' AND e.estado NOT IN "
           "('ANULADO', 'COMPLETO', 'ENVIADO', 'CONTABILIZADO', 'CERRADO', 'FINALIZADO')) AS expedientes_en_curso, "
           "(SELECT COUNT(*) FROM comunicacion c WHERE c.sap = p.sap AND c.estado = 'PENDIENTE') AS pendientes "
           "FROM proveedor p")
    valores = []
    buscar = (buscar or "").strip()
    if buscar:
        sql += " WHERE p.razon_social LIKE ? OR p.sap LIKE ? OR p.cuit LIKE ?"
        valores = ["%" + buscar + "%"] * 3
    return [dict(f) for f in con.execute(sql + " ORDER BY p.razon_social", valores)]


def ficha_proveedor(con, sap):
    """El proveedor con sus contactos, OC, expedientes y comunicaciones."""
    sap = util.sap_sin_ceros(str(sap or ""))
    proveedor = db.leer_fila(con, "proveedor", {"sap": sap})
    if proveedor is None:
        raise NoEncontrado("No existe el proveedor SAP %s." % sap)
    contactos = [dict(f) for f in con.execute("SELECT * FROM contacto WHERE sap = ? ORDER BY activo DESC, nombre", (sap,))]
    ocs = [dict(f) for f in con.execute(
        "SELECT numero, efector, objeto, tipo, vig_desde, vig_hasta, centralizada FROM oc WHERE sap = ? "
        "ORDER BY vig_hasta DESC, numero DESC", (sap,))]
    return {"proveedor": proveedor, "contactos": contactos, "ocs": ocs,
            "expedientes": listar_expedientes(con, sap=sap), "comunicaciones": listar_comunicaciones(con, sap=sap)}


def editar_proveedor(con, sap, version, cambios):
    """Datos que se cargan a mano del proveedor: CUIT, mail y notas (la razón social viene de SAP)."""
    version = _version(version)
    if not isinstance(cambios, dict):
        raise ErrorValidacion("Faltan los cambios del proveedor.")
    limpio = {c: _texto(cambios[c], c) for c in ("cuit", "email", "notas") if c in cambios}
    if not limpio:
        raise ErrorValidacion("No hay cambios para guardar.")
    sap = util.sap_sin_ceros(str(sap or ""))
    with db.transaccion(con):
        if db.leer_fila(con, "proveedor", {"sap": sap}) is None:
            raise NoEncontrado("No existe el proveedor SAP %s." % sap)
        db.actualizar_con_version(con, "proveedor", {"sap": sap}, version, limpio)
    return db.leer_fila(con, "proveedor", {"sap": sap})
