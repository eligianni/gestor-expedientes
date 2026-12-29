"""Exportes tabulares: CSV NUMERACIÓN (paso 24) y los seis exportes en Excel, CSV e imprimible (paso 26)."""
import csv
import html
import io
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from gestor import controles, db, negocio, textos, util, xlsx_escritor

ENCABEZADOS_NUMERACION = (
    "REMITO", "SII", "PERIODO", "SAP", "OC", "FACTURA", "IMPORTE", "TEXTO SAP", "TXT CABECERA", "EXPEDIENTE",
    "GDE CARATULA", "GDE FACTURA", "GDE SII", "GDE OC", "GDE REMITOS", "GDE CV", "GDE VALE/HOJA", "GDE AUTORIZACION",
    "GDE CONTABILIZACION",
)

SEPARADOR_LISTA = " / "


def _periodo_mm_aa(periodo):
    """"2026-08" → "08-26"."""
    if not periodo or len(periodo) != 7:
        return ""
    return "%s-%s" % (periodo[5:7], periodo[2:4])


def _textos_sap(con, id_expediente):
    try:
        ctx = negocio.contexto_textos(con, id_expediente)
        return textos.textos_sap(ctx, ctx["limite_texto_sap"])
    except textos.TextoIncompleto:
        return None


def _fila_numeracion(con, id_expediente):
    exp = negocio.obtener_expediente(con, id_expediente)
    datos = exp["datos"]
    remitos = [r for r in datos.get("remitos") or [] if isinstance(r, dict)]
    comunes = [r["numero"] for r in remitos if not r.get("es_equipo_comodato")]
    equipo = [r["numero"] for r in remitos if r.get("es_equipo_comodato")]
    factura = datos.get("factura") or {}
    sii = datos.get("sii") or {}
    gde = datos.get("gde") or {}
    gde_remitos = gde.get("remitos") or {}
    rm = list(dict.fromkeys(gde_remitos[n] for n in comunes if gde_remitos.get(n)))  # todos los remitos van en un solo RM
    if gde.get("remito_equipo"):
        rm.append(gde["remito_equipo"])
    sap = _textos_sap(con, exp["id"]) or {}
    centavos = factura.get("centavos")
    return [
        SEPARADOR_LISTA.join(comunes + equipo),
        sii.get("cod_tramite") or "",
        _periodo_mm_aa(exp.get("periodo")),
        exp.get("sap") or "",
        exp.get("oc") or "",
        negocio.numero_factura_de(exp),
        util.formato_pesos(centavos) if centavos not in (None, "") else "",
        (sap.get("ingreso") or {}).get("texto", ""),
        (sap.get("contabilizada") or {}).get("txt_cabecera", ""),
        gde.get("expediente") or "",
        gde.get("caratula") or "",
        gde.get("factura") or "",
        gde.get("sii") or "",
        gde.get("oc_pdf") or "",
        SEPARADOR_LISTA.join(rm),
        gde.get("cv") or "",
        gde.get("vale_hoja") or "",
        gde.get("autorizacion") or "",
        gde.get("contabilizacion") or "",
    ]


# Solapa «IF» del Excel de la entrega: la NUMERACIÓN con la razón social, sin la carátula y con las aclaraciones al final.
ENCABEZADOS_IF = (
    "REMITO", "SII", "PERIODO", "PROVEEDOR (SAP)", "RAZON SOCIAL", "OC", "FACTURA", "IMPORTE", "TEXTO SAP", "TXT CABECERA",
    "EXPEDIENTE", "GDE FACTURA", "GDE SII", "GDE OC", "GDE REMITOS", "GDE CV", "GDE VALE/HOJA", "GDE AUTORIZACION",
    "GDE CONTABILIZACION", "ACLARACIONES",
)


def ex_planilla(numero):
    """EX como va en las planillas: tres espacios entre los guiones del medio (EX-2025-113999771-   -INSSJP-GESP#INSSJP)."""
    return re.sub(r"-\s*-", "-   -", numero or "", count=1) if (numero or "").startswith("EX-") else (numero or "")


def _centavos_de_factura(exp):
    """Importe de la factura en centavos (o "" si no hay): en el Excel va como número, para poder sumarlo."""
    centavos = (exp["datos"].get("factura") or {}).get("centavos")
    return centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else ""


def _fila_if(con, id_expediente):
    exp = negocio.obtener_expediente(con, id_expediente)
    fila = _fila_numeracion(con, id_expediente)
    numeracion = dict(zip(ENCABEZADOS_NUMERACION, fila))
    numeracion["PROVEEDOR (SAP)"] = numeracion["SAP"]
    numeracion["RAZON SOCIAL"] = exp.get("razon_social") or ""
    numeracion["EXPEDIENTE"] = ex_planilla(numeracion["EXPEDIENTE"])
    numeracion["IMPORTE"] = _centavos_de_factura(exp)
    aclaraciones = (exp["datos"].get("gde") or {}).get("aclaraciones") or []
    if isinstance(aclaraciones, str):
        aclaraciones = [aclaraciones]
    numeracion["ACLARACIONES"] = SEPARADOR_LISTA.join(a for a in aclaraciones if isinstance(a, str) and a)
    return [numeracion[clave] for clave in ENCABEZADOS_IF]


def filas_if(con, entrega_id):
    """Una fila de la solapa «IF» por expediente de la entrega."""
    entrega = negocio.obtener_entrega(con, entrega_id)
    return [_fila_if(con, e["id"]) for e in entrega["expedientes"]]


def filas_numeracion(con, entrega_id):
    """Una fila NUMERACIÓN por expediente de la entrega, en el orden de los encabezados."""
    entrega = negocio.obtener_entrega(con, entrega_id)
    return [_fila_numeracion(con, e["id"]) for e in entrega["expedientes"]]


def a_csv(encabezados, filas):
    """CSV para Excel en español: UTF-8 con BOM, separador `;`, fin de línea CRLF."""
    salida = io.StringIO(newline="")
    escritor = csv.writer(salida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(list(encabezados))
    for fila in filas:
        escritor.writerow(["" if valor is None else str(valor) for valor in fila])
    return ("\ufeff" + salida.getvalue()).encode("utf-8")


def nombre_csv_numeracion(entrega):
    return "NUMERACION %s %d.csv" % (entrega["efector"], entrega["numero"])


# --- Seis exportes (paso 26) ---------------------------------------------------
# Cada exporte devuelve (titulo, encabezados, filas, columnas_moneda); las columnas de moneda llevan centavos int.

class ExporteDesconocido(Exception):
    """No existe un exporte con ese nombre."""


def _cantidad(texto):
    try:
        return util.a_decimal(str(texto or "0"), decimales=None)
    except (TypeError, ValueError):
        return Decimal(0)


def _texto_cantidad(numero):
    return "0" if numero == 0 else format(numero.normalize(), "f")


def _sin_ceros(valor):
    return util.sap_sin_ceros(str(valor or "").strip())


def _centavos_por(cantidad, precio_centavos):
    return int((cantidad * Decimal(int(precio_centavos or 0))).to_integral_value(rounding=ROUND_HALF_UP))


def exporte_consumo_oc(con, parametros):
    numero = _sin_ceros(parametros.get("oc"))
    if not numero:
        raise negocio.ErrorValidacion("Indicá la OC (?oc=) para exportar su consumo.")
    ficha = negocio.ficha_oc(con, numero)
    oc, proveedor = ficha["oc"], ficha["proveedor"] or {}
    efector = parametros.get("efector") if parametros.get("efector") in negocio.EFECTORES else None
    consumo = negocio.consumo_oc(con, numero, efector)
    periodos = [p for p in consumo["grilla"]["periodos"]]
    precios = {}
    for r in ficha["renglones"]:
        con_desglose = r.get("desglose_cantidad") not in (None, "")
        precios[r["pos"]] = int((r.get("desglose_precio_centavos") if con_desglose else r.get("precio_centavos")) or 0)
    expedientes_por_pos = {}
    for resumen in ficha["expedientes"]:
        if resumen["estado"] == "ANULADO" or (efector and resumen.get("efector") != efector):
            continue
        exp = negocio.obtener_expediente(con, resumen["id"])
        for pos in negocio.cantidades_del_expediente(exp):
            expedientes_por_pos.setdefault(pos, []).append(str(resumen["id"]))
    nombres_periodo = {negocio.COLUMNA_UNICA: "Consumido", negocio.SIN_PERIODO: "Sin período"}
    encabezados = (["Pos", "Descripción", "Cantidad OC", "Unidad", "Precio unitario", "Consumo previo"]
                   + ["Consumido %s" % nombres_periodo.get(p, p) for p in periodos]
                   + ["Total consumido", "Importe consumido", "Saldo", "% consumido", "Expedientes"])
    celdas = {f["pos"]: f["celdas"] for f in consumo["grilla"]["filas"]}
    filas = []
    for r in consumo["renglones"]:
        total = _cantidad(r["consumo_previo"]) + _cantidad(r["validado"])
        filas.append(
            [r["pos"], r["descripcion"], r["cantidad_oc"], r["unidad"], precios.get(r["pos"], 0), r["consumo_previo"]]
            + [celdas.get(r["pos"], {}).get(p, "0") for p in periodos]
            + [_texto_cantidad(total), _centavos_por(total, precios.get(r["pos"], 0)), r["saldo"], r["pct_consumido"],
               ", ".join(expedientes_por_pos.get(r["pos"], []))])
    vigencia = "%s a %s" % (oc.get("vig_desde") or "?", negocio._fin_vigencia(oc) or "?")
    titulo = "Consumo de la OC %s — %s — %s — vigencia %s" % (
        oc["numero"], proveedor.get("razon_social") or "", oc.get("objeto") or "sin objeto", vigencia)
    return titulo, encabezados, filas, ("Precio unitario", "Importe consumido")


def _estado_oc(oc, hoy, dias_aviso):
    if oc.get("excluida"):
        return "Excluida"
    fin = negocio._fin_vigencia(oc)
    if not oc.get("vig_desde") or not fin:
        return "Sin vigencia"
    try:
        fin = util.fecha_desde_texto(fin)
    except ValueError:
        return "Sin vigencia"
    if fin < hoy:
        estado = "Vencida"
    elif (fin - hoy).days <= dias_aviso:
        estado = "Por vencer"
    else:
        estado = "Vigente"
    return estado + (" (cerrada en SAP)" if oc.get("cerrada_sap") else "")


def exporte_seguimiento_oc(con, parametros):
    hoy = date.today()
    dias_aviso = int(db.leer_parametros(con).get("dias_aviso_vencimiento_oc", 60))
    efector = parametros.get("efector") or None
    if efector == "Ambos":
        efector = None
    lista = negocio.listar_oc(con, efector=efector, texto=parametros.get("q") or "")
    encabezados = ["OC", "Efector", "SAP", "Proveedor", "Objeto", "Vigencia desde", "Vigencia hasta", "Estado",
                   "Importe OC", "Importe consumido", "% consumido", "Renglones por agotarse", "Último período validado"]
    filas = []
    for resumen in lista:
        ficha = negocio.ficha_oc(con, resumen["numero"])
        oc = ficha["oc"]
        renglones = {r["pos"]: r for r in ficha["renglones"]}
        consumo = negocio.consumo_por_renglon(con, oc)
        consumido = 0
        for r in consumo:
            fila_r = renglones.get(r["pos"]) or {}
            con_desglose = fila_r.get("desglose_cantidad") not in (None, "")
            precio = (fila_r.get("desglose_precio_centavos") if con_desglose else fila_r.get("precio_centavos")) or 0
            consumido += _centavos_por(_cantidad(r["consumo_previo"]) + _cantidad(r["validado"]), precio)
        importe = int(resumen["importe_centavos"] or 0)
        pct = int((Decimal(consumido) * 100 / importe).to_integral_value(rounding=ROUND_HALF_UP)) if importe else 0
        ultimo = con.execute(
            "SELECT MAX(periodo) FROM expediente WHERE oc = ? AND estado IN (%s)"
            % ", ".join("?" * len(controles.ESTADOS_VALIDADOS)), (oc["numero"],) + controles.ESTADOS_VALIDADOS,
        ).fetchone()[0]
        filas.append([
            oc["numero"], oc["efector"], oc["sap"], resumen["razon_social"], oc.get("objeto") or "",
            oc.get("vig_desde") or "", negocio._fin_vigencia(oc) or "", _estado_oc(oc, hoy, dias_aviso),
            importe, consumido, pct, ", ".join(str(r["pos"]) for r in consumo if r["por_agotarse"]), ultimo or "",
        ])
    titulo = "Seguimiento de OC" + (" — %s" % efector if efector else "") + (
        " — búsqueda \"%s\"" % parametros["q"] if parametros.get("q") else "")
    return titulo, encabezados, filas, ("Importe OC", "Importe consumido")


def exporte_pendientes(con, parametros):
    encabezados = ["Expediente", "Efector", "Proveedor", "OC", "Período", "Motivo", "Seguimiento", "Días de demora"]
    filas = [[p["id"], p["efector"], p["proveedor"], p["oc"] or "", p["periodo"] or "", p["motivo"],
              p["fecha_seguimiento"] or "", p["dias_demora"]] for p in negocio.pendientes(con)]
    return "Expedientes pendientes", encabezados, filas, ()


def exporte_entrega(con, parametros):
    entrega_id = parametros.get("id")
    if not entrega_id:
        raise negocio.ErrorValidacion("Indicá la entrega (?id=) para exportarla.")
    entrega = negocio.obtener_entrega(con, entrega_id)
    titulo = "Entrega %s %d — %s%s" % (entrega["efector"], entrega["numero"], entrega["nombre"],
                                      " — enviada el %s" % entrega["fecha_envio"] if entrega["fecha_envio"] else "")
    return titulo, list(ENCABEZADOS_IF), filas_if(con, entrega["id"]), ("IMPORTE",)


def exporte_calendario(con, parametros):
    anio = parametros.get("anio") or date.today().year
    efector = parametros.get("efector") or None
    datos = negocio.calendario(con, anio, efector=None if efector == "Ambos" else efector,
                               tipo=parametros.get("tipo") or None, sap=parametros.get("sap") or None,
                               desde=parametros.get("desde") or None, hasta=parametros.get("hasta") or None,
                               proveedor=parametros.get("proveedor") or None, area=parametros.get("area") or None)
    un_anio = datos["meses"][0][:4] == datos["meses"][-1][:4] and len(datos["meses"]) == 12
    meses = [util.MESES[int(p[5:]) - 1].capitalize() + ("" if un_anio else " " + p[:4]) for p in datos["meses"]]
    encabezados = ["OC", "Proveedor", "Objeto", "Área"] + meses + ["Por vencer"]
    filas = []
    for fila in datos["filas"]:
        celdas = [c["letra"] for c in fila["celdas"]]
        filas.append([fila["oc"], fila["razon_social"], fila["objeto"] or "", fila["area"]] + celdas
                     + ["Sí" if fila["vence_pronto"] else ""])
    referencias = ", ".join("%s %s" % (letra, estado.replace("_", " ")) for estado, letra in datos["estados"].items())
    rango = str(datos["anio"]) if un_anio else "%s a %s" % (datos["desde"], datos["hasta"])
    return "Calendario %s (%s)" % (rango, referencias), encabezados, filas, ()


def exporte_centralizadas(con, parametros):
    sql = ("SELECT e.id FROM expediente e WHERE e.tipo = 'CENTRALIZADA' AND e.estado <> 'ANULADO'")
    valores = []
    if parametros.get("periodo"):
        sql += " AND e.periodo = ?"
        valores.append(parametros["periodo"])
    encabezados = ["OC", "Proveedor", "Período", "Remito", "N° de CV", "N° de nota", "Fecha de envío", "Estado", "Expediente"]
    filas = []
    for (id_expediente,) in con.execute(sql + " ORDER BY e.periodo, e.oc, e.id", valores).fetchall():
        exp = negocio.obtener_expediente(con, id_expediente)
        central = exp["datos"].get("centralizada") or {}
        remitos = [r["numero"] for r in exp["datos"].get("remitos") or [] if isinstance(r, dict)]
        filas.append([exp.get("oc") or "", exp.get("razon_social") or "", exp.get("periodo") or "",
                      SEPARADOR_LISTA.join(remitos), central.get("numero_cv") or "", central.get("numero_nota") or "",
                      central.get("fecha_envio") or "", exp["estado"], exp["id"]])
    titulo = "Centralizadas" + (" — período %s" % parametros["periodo"] if parametros.get("periodo") else "")
    return titulo, encabezados, filas, ()


# Hoja «Factura SAP» del Excel de la entrega: las columnas en el orden de la planilla de carga en SAP.
# «TXT CABECERA» ocupa dos columnas: lo que va al ingresar (ceros) y lo que va después. BP, vía de pago y división son
# siempre iguales; DOC COMPRAS y DOC CONTABLE son los números de documento de la factura ya ingresada en SAP.
ENCABEZADOS_FACTURA_SAP = (
    "OC", "BP", "VIA DE PAGO", "PROVEEDOR", "N° PROVEEDOR", "FECHA DOC", "N° FACTURA", "FECHA CONTAB.", "IMPORTE SAP",
    "TXT DATOS BÁSICOS", "ASIGNACIÓN/OC", "TXT CABECERA", "", "TIPO DOC", "DIVISION", "EE", "DOC COMPRAS", "DOC CONTABLE",
)
TIPO_DOC_SAP = "KE"
BP_SAP = "2"
VIA_DE_PAGO_SAP = "5"
DIVISION_SAP = "9900"


def filas_factura_sap(con, entrega_id):
    """Por expediente de la entrega, los datos para ingresar la factura en SAP (lo que falte queda vacío)."""
    filas = []
    for x in negocio.tramitacion_entrega(con, entrega_id)["expedientes"]:
        f = x.get("factura_sap") or {}
        tramite = x.get("tramite") or {}
        oc = x.get("oc") or ""
        filas.append([
            oc, BP_SAP, VIA_DE_PAGO_SAP, x.get("razon_social") or "", x.get("sap") or "", f.get("fecha_documento", ""),
            x.get("factura") or "", f.get("fecha_contabilizacion", ""), x.get("importe_centavos") or "",
            f.get("texto", ""), f.get("asignacion") or ("OC %s" % oc if oc else ""),
            f.get("txt_cabecera_ingreso") or textos.TXT_CABECERA_INGRESO, f.get("txt_cabecera", ""),
            TIPO_DOC_SAP, DIVISION_SAP, ex_planilla(f.get("expediente", "")),
            tramite.get("factura_sap_doc") or "", tramite.get("factura_sap_doc_contable") or "",
        ])
    return filas


ENCABEZADOS_ENTREGA = ("OC", "PROVEEDOR (SAP)", "RAZON SOCIAL", "REMITO", "PERIODO", "FACTURA", "IMPORTE",
                       "CODIGO DE TRAMITE (SII)", "EXPEDIENTE", "FECHA DE ENVIO")


def filas_entrega(con, entrega):
    """Una fila por expediente de la entrega: OC, proveedor, remitos, período, factura, trámite del SII, EX y envío."""
    envio = util.ddmmaaaa(util.fecha_desde_texto(entrega["fecha_envio"])) if entrega.get("fecha_envio") else ""
    filas = []
    for resumen in entrega["expedientes"]:
        exp = negocio.obtener_expediente(con, resumen["id"])
        datos = exp["datos"]
        remitos = [r["numero"] for r in datos.get("remitos") or [] if isinstance(r, dict) and not r.get("es_equipo_comodato")]
        filas.append([exp.get("oc") or "", exp.get("sap") or "", exp.get("razon_social") or "", SEPARADOR_LISTA.join(remitos),
                      _periodo_mm_aa(exp.get("periodo")), negocio.numero_factura_de(exp), _centavos_de_factura(exp),
                      (datos.get("sii") or {}).get("cod_tramite") or "",
                      ex_planilla((datos.get("gde") or {}).get("expediente") or ""), envio])
    return filas


def hojas_extra_entrega(con, parametros):
    """La entrega en Excel: antes de la NUMERACIÓN (IF), la hoja «Entrega» con sus datos; después, los datos para SAP."""
    entrega = negocio.obtener_entrega(con, parametros.get("id"))
    nombre = "Entrega %s %d" % (entrega["efector"], entrega["numero"])
    titulo = nombre if entrega["nombre"] in ("", "Entrega %d" % entrega["numero"]) else nombre + " — " + entrega["nombre"]
    antes = [("Entrega", xlsx_escritor.titulo_con_fecha(titulo), list(ENCABEZADOS_ENTREGA),
              filas_entrega(con, entrega), ("IMPORTE",), {"totales": ("IMPORTE",)})]
    despues = [("Factura SAP", xlsx_escritor.titulo_con_fecha("Factura SAP — " + nombre), list(ENCABEZADOS_FACTURA_SAP),
                filas_factura_sap(con, entrega["id"]), ("IMPORTE SAP",),
                {"totales": ("IMPORTE SAP",), "sin_miles": ("IMPORTE SAP",)})]
    return antes, despues


# Exportes que en Excel llevan más solapas (solo xlsx; CSV e imprimir siguen con la primera).
HOJAS_EXTRA_XLSX = {"entrega": hojas_extra_entrega}


# --- Entrega con columnas a elección (layout tipo SAP) -------------------------
# Catálogo de columnas disponibles: (clave estable, título, es_monto). El orden acá es el orden por defecto.
CAMPOS_ENTREGA = (
    ("oc", "OC", False),
    ("proveedor_sap", "Proveedor (SAP)", False),
    ("razon_social", "Razón social", False),
    ("remitos", "Remitos", False),
    ("periodo", "Período", False),
    ("factura", "Factura", False),
    ("importe", "Importe", True),
    ("cod_tramite", "Código de trámite (SII)", False),
    ("ex", "EX", False),
    ("fecha_envio", "Fecha de envío", False),
    ("estado", "Estado", False),
    ("gde_factura", "GDE Factura", False),
    ("gde_sii", "GDE SII", False),
    ("gde_oc", "GDE OC", False),
    ("gde_remitos", "GDE Remitos (RM)", False),
    ("gde_cv", "GDE CV", False),
    ("gde_vale_hoja", "GDE Vale/Hoja", False),
    ("gde_autorizacion", "GDE Autorización", False),
    ("gde_contabilizacion", "GDE Contabilización", False),
    ("gde_caratula", "GDE Carátula", False),
    ("aclaraciones", "Aclaraciones", False),
    ("bp", "BP", False),
    ("via_pago", "Vía de pago", False),
    ("fecha_doc", "Fecha doc.", False),
    ("fecha_contab", "Fecha contab.", False),
    ("importe_sap", "Importe SAP", True),
    ("txt_datos_basicos", "Txt datos básicos", False),
    ("asignacion", "Asignación/OC", False),
    ("txt_cabecera", "Txt cabecera", False),
    ("tipo_doc", "Tipo doc.", False),
    ("division", "División", False),
    ("doc_compras", "Doc. compras", False),
    ("doc_contable", "Doc. contable", False),
)
_CAMPOS_ENTREGA_TITULO = {clave: titulo for clave, titulo, _ in CAMPOS_ENTREGA}
_CAMPOS_ENTREGA_MONEDA = {clave for clave, _, moneda in CAMPOS_ENTREGA if moneda}
# Columnas del layout «general» por defecto (las que se ven de entrada en el editor).
CAMPOS_ENTREGA_DEFECTO = ("oc", "proveedor_sap", "razon_social", "remitos", "periodo", "factura", "importe",
                          "cod_tramite", "ex", "fecha_envio", "estado")
MAX_LAYOUTS_ENTREGA = 30


def catalogo_campos_entrega():
    """[{clave, titulo, moneda}] para que la interfaz arme el selector de columnas."""
    return [{"clave": c, "titulo": t, "moneda": m} for c, t, m in CAMPOS_ENTREGA]


def _registros_entrega(con, entrega_id):
    """(entrega, [registro por expediente]) con TODAS las columnas del catálogo, para el export a elección."""
    entrega = negocio.obtener_entrega(con, entrega_id)
    sap = {x["id"]: x for x in negocio.tramitacion_entrega(con, entrega["id"])["expedientes"]}
    envio = util.ddmmaaaa(util.fecha_desde_texto(entrega["fecha_envio"])) if entrega.get("fecha_envio") else ""
    registros = []
    for resumen in entrega["expedientes"]:
        exp = negocio.obtener_expediente(con, resumen["id"])
        datos = exp["datos"]
        factura, sii, gde = datos.get("factura") or {}, datos.get("sii") or {}, datos.get("gde") or {}
        comunes = [r["numero"] for r in datos.get("remitos") or [] if isinstance(r, dict) and not r.get("es_equipo_comodato")]
        gde_remitos = gde.get("remitos") or {}
        rm = list(dict.fromkeys(gde_remitos[n] for n in comunes if gde_remitos.get(n)))
        if gde.get("remito_equipo"):
            rm.append(gde["remito_equipo"])
        aclaraciones = gde.get("aclaraciones") or []
        if isinstance(aclaraciones, str):
            aclaraciones = [aclaraciones]
        x = sap.get(resumen["id"], {})
        f = x.get("factura_sap") or {}
        tramite = x.get("tramite") or {}
        oc = exp.get("oc") or ""
        centavos = factura.get("centavos")
        centavos = centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else ""
        registros.append({
            "oc": oc, "proveedor_sap": exp.get("sap") or "", "razon_social": exp.get("razon_social") or "",
            "remitos": SEPARADOR_LISTA.join(comunes), "periodo": _periodo_mm_aa(exp.get("periodo")),
            "factura": negocio.numero_factura_de(exp), "importe": centavos,
            "cod_tramite": sii.get("cod_tramite") or "", "ex": ex_planilla(gde.get("expediente") or ""),
            "fecha_envio": envio, "estado": exp["estado"],
            "gde_factura": gde.get("factura") or "", "gde_sii": gde.get("sii") or "", "gde_oc": gde.get("oc_pdf") or "",
            "gde_remitos": SEPARADOR_LISTA.join(rm), "gde_cv": gde.get("cv") or "", "gde_vale_hoja": gde.get("vale_hoja") or "",
            "gde_autorizacion": gde.get("autorizacion") or "", "gde_contabilizacion": gde.get("contabilizacion") or "",
            "gde_caratula": gde.get("caratula") or "",
            "aclaraciones": SEPARADOR_LISTA.join(a for a in aclaraciones if isinstance(a, str) and a),
            "bp": BP_SAP, "via_pago": VIA_DE_PAGO_SAP, "fecha_doc": f.get("fecha_documento", ""),
            "fecha_contab": f.get("fecha_contabilizacion", ""), "importe_sap": centavos,
            "txt_datos_basicos": f.get("texto", ""), "asignacion": f.get("asignacion") or ("OC %s" % oc if oc else ""),
            "txt_cabecera": f.get("txt_cabecera", ""), "tipo_doc": TIPO_DOC_SAP, "division": DIVISION_SAP,
            "doc_compras": tramite.get("factura_sap_doc") or "", "doc_contable": tramite.get("factura_sap_doc_contable") or "",
        })
    return entrega, registros


def campos_entrega_pedidos(campos):
    """Lista de claves válidas del texto `campos` (separadas por coma), sin repetir y en orden; vacío → layout por defecto."""
    pedidos = []
    for clave in (campos or "").split(","):
        clave = clave.strip()
        if clave in _CAMPOS_ENTREGA_TITULO and clave not in pedidos:
            pedidos.append(clave)
    return pedidos or list(CAMPOS_ENTREGA_DEFECTO)


def exporte_entrega_campos(con, parametros):
    """La entrega con solo las columnas elegidas (`campos`), en ese orden (una sola solapa)."""
    entrega_id = parametros.get("id")
    if not entrega_id:
        raise negocio.ErrorValidacion("Indicá la entrega (?id=) para exportarla.")
    pedidos = campos_entrega_pedidos(parametros.get("campos"))
    entrega, registros = _registros_entrega(con, entrega_id)
    encabezados = [_CAMPOS_ENTREGA_TITULO[c] for c in pedidos]
    filas = [[r.get(c, "") for c in pedidos] for r in registros]
    moneda = tuple(_CAMPOS_ENTREGA_TITULO[c] for c in pedidos if c in _CAMPOS_ENTREGA_MONEDA)
    nombre = "Entrega %s %d" % (entrega["efector"], entrega["numero"])
    titulo = nombre if entrega["nombre"] in ("", "Entrega %d" % entrega["numero"]) else nombre + " — " + entrega["nombre"]
    return titulo, encabezados, filas, moneda


def validar_layouts_entrega(layouts):
    """Deja la lista de vistas guardadas lista para guardar: [{nombre, campos}] con claves válidas; errores con ErrorValidacion."""
    if not isinstance(layouts, list):
        raise negocio.ErrorValidacion("Las vistas guardadas tienen que ser una lista.")
    if len(layouts) > MAX_LAYOUTS_ENTREGA:
        raise negocio.ErrorValidacion("No se pueden guardar más de %d vistas." % MAX_LAYOUTS_ENTREGA)
    limpias, nombres = [], set()
    for vista in layouts:
        if not isinstance(vista, dict):
            raise negocio.ErrorValidacion("Cada vista tiene que tener nombre y columnas.")
        nombre = (vista.get("nombre") or "").strip()
        if not nombre:
            raise negocio.ErrorValidacion("Cada vista guardada necesita un nombre.")
        if nombre.lower() in nombres:
            raise negocio.ErrorValidacion("Hay dos vistas con el nombre «%s»." % nombre)
        nombres.add(nombre.lower())
        campos = [c for c in (vista.get("campos") or []) if c in _CAMPOS_ENTREGA_TITULO]
        if not campos:
            raise negocio.ErrorValidacion("La vista «%s» no tiene columnas válidas." % nombre)
        limpias.append({"nombre": nombre[:60], "campos": list(dict.fromkeys(campos))})
    return limpias

def _etiquetas_entrega(con):
    """{id de entrega: «HBI 12» o «HBI 12 — nombre»} para la columna «Entrega»."""
    etiquetas = {}
    for fila in con.execute("SELECT id, efector, numero, nombre FROM entrega").fetchall():
        base = "%s %d" % (fila["efector"], fila["numero"])
        nombre = (fila["nombre"] or "").strip()
        etiquetas[fila["id"]] = base if not nombre or nombre == ("Entrega %d" % fila["numero"]) else "%s — %s" % (base, nombre)
    return etiquetas


def _carga_sii(sii):
    """La carga en el SII, en palabras: el código de trámite si está, si no «Cargada»/«» según haya datos."""
    if not sii:
        return ""
    if sii.get("cod_tramite"):
        return sii["cod_tramite"]
    return "Cargada" if any(sii.get(c) for c in ("nro_comprobante", "cae", "periodo", "fecha_ingreso")) else ""


def _avance_en_palabras(etapas):
    """Hasta qué parte del trámite se avanzó: el nombre de la última etapa hecha y su detalle."""
    hechas = [e for e in etapas if e["hecha"]]
    if not hechas:
        return "Sin avanzar"
    ultima = hechas[-1]
    return "%s · %s" % (ultima["nombre"], ultima["detalle"]) if ultima.get("detalle") else ultima["nombre"]


def exporte_expedientes(con, parametros):
    """Todos los expedientes de pago como en la lista, con el avance en palabras, la carga en el SII y la entrega."""
    estado = parametros.get("estado") or None
    efector = parametros.get("efector") or None
    if efector in ("", "Ambos"):
        efector = None
    sql = ("SELECT e.id, e.efector, e.oc, e.sap, p.razon_social, e.periodo, e.factura, e.estado, e.motivo_pendiente, "
           "e.entrega_id, e.datos FROM expediente e LEFT JOIN proveedor p ON p.sap = e.sap WHERE e.tipo <> 'CENTRALIZADA'")
    valores = []
    for columna, valor in (("e.estado", estado), ("e.efector", efector), ("e.periodo", parametros.get("periodo") or None)):
        if valor:
            sql += " AND %s = ?" % columna
            valores.append(valor)
    if parametros.get("sap"):
        sql += " AND e.sap = ?"
        valores.append(util.sap_sin_ceros(str(parametros["sap"])))
    sql += " ORDER BY e.periodo DESC, e.id DESC"
    etiquetas = _etiquetas_entrega(con)
    encabezados = ["N°", "Efector", "Proveedor", "OC", "Período", "Remito", "Factura", "Importe", "Carga en SII",
                   "Instancia", "Avance", "EX (GDE)", "Entrega"]
    filas = []
    for fila in con.execute(sql, valores).fetchall():
        exp = dict(fila)
        exp["datos"] = negocio._datos_de(exp)
        sii = exp["datos"].get("sii") or {}
        gde = exp["datos"].get("gde") or {}
        centavos = (exp["datos"].get("factura") or {}).get("centavos")
        remitos = [r["numero"] for r in exp["datos"].get("remitos") or [] if isinstance(r, dict) and r.get("numero")]
        instancia = negocio.instancia_del_expediente(exp)
        instancia_texto = instancia["texto"] + (" · " + instancia["detalle"] if instancia.get("detalle") else "")
        filas.append([
            exp["id"], exp.get("efector") or "", exp.get("razon_social") or "", exp.get("oc") or "",
            exp.get("periodo") or "", SEPARADOR_LISTA.join(remitos), negocio.numero_factura_de(exp),
            centavos if isinstance(centavos, int) and not isinstance(centavos, bool) else "",
            _carga_sii(sii), instancia_texto, _avance_en_palabras(negocio.etapas_del_expediente(exp)),
            gde.get("expediente") or "", etiquetas.get(exp.get("entrega_id"), ""),
        ])
    titulo = "Expedientes" + (" — %s" % efector if efector else "") + (" — %s" % estado if estado else "")
    return titulo, encabezados, filas, ("Importe",)


EXPORTES = {
    "consumo-oc": exporte_consumo_oc,
    "seguimiento-oc": exporte_seguimiento_oc,
    "pendientes": exporte_pendientes,
    "entrega": exporte_entrega,
    "calendario": exporte_calendario,
    "centralizadas": exporte_centralizadas,
    "expedientes": exporte_expedientes,
    "entrega-campos": exporte_entrega_campos,
}
FORMATOS = ("xlsx", "csv", "html")


def exportar(con, nombre, parametros):
    """(titulo con fecha de emisión, encabezados, filas, columnas_moneda) del exporte `nombre`."""
    if nombre not in EXPORTES:
        raise ExporteDesconocido("No existe el exporte %s." % nombre)
    titulo, encabezados, filas, moneda = EXPORTES[nombre](con, parametros or {})
    return xlsx_escritor.titulo_con_fecha(titulo), list(encabezados), filas, tuple(moneda)


def _texto_celda(valor, moneda):
    if valor is None:
        return ""
    if moneda and isinstance(valor, int) and not isinstance(valor, bool):
        return util.formato_pesos(valor)
    return str(valor)


def filas_como_texto(encabezados, filas, columnas_moneda=()):
    moneda = set(columnas_moneda)
    return [[_texto_celda(v, i < len(encabezados) and encabezados[i] in moneda) for i, v in enumerate(fila)] for fila in filas]


def a_html(titulo, encabezados, filas, columnas_moneda=()):
    """Página imprimible (bytes UTF-8): tabla con estilos propios y @media print sin la barra de acciones."""
    moneda = set(columnas_moneda)
    e = html.escape
    cabeza = "".join("<th scope=\"col\">%s</th>" % e(str(x)) for x in encabezados)
    cuerpo = []
    for fila in filas:
        celdas = []
        for i, valor in enumerate(fila):
            es_moneda = i < len(encabezados) and encabezados[i] in moneda
            es_numero = es_moneda or (isinstance(valor, int) and not isinstance(valor, bool))
            celdas.append("<td%s>%s</td>" % (' class="numero"' if es_numero else "", e(_texto_celda(valor, es_moneda))))
        cuerpo.append("<tr>%s</tr>" % "".join(celdas))
    if not cuerpo:
        cuerpo.append('<tr><td colspan="%d">Sin datos.</td></tr>' % max(1, len(encabezados)))
    pagina = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(titulo)s</title>
<style>
body { margin: 24px; font: 14px/1.4 "Segoe UI", system-ui, sans-serif; color: #1B2430; background: #FFFFFF; }
h1 { font-size: 20px; font-weight: 600; margin: 0 0 16px; }
.acciones { margin: 0 0 16px; }
button { min-height: 44px; padding: 8px 16px; border: 1px solid #1F4E8C; border-radius: 4px; background: #1F4E8C;
  color: #FFFFFF; font: inherit; font-weight: 600; cursor: pointer; }
button:focus { outline: 3px solid #1F4E8C; outline-offset: 2px; }
table { border-collapse: collapse; width: 100%%; }
th, td { padding: 6px 8px; border: 1px solid #D0D7DE; text-align: left; vertical-align: top; }
th { background: #F6F8FA; font-weight: 600; }
.numero { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
@media print {
  body { margin: 0; font-size: 11px; }
  .acciones { display: none; }
  th, td { padding: 3px 4px; }
  thead { display: table-header-group; }
  tr { break-inside: avoid; }
}
</style>
</head>
<body>
<div class="acciones"><button type="button" onclick="window.print()">Imprimir</button></div>
<h1>%(titulo)s</h1>
<table>
<thead><tr>%(cabeza)s</tr></thead>
<tbody>
%(cuerpo)s
</tbody>
</table>
</body>
</html>
""" % {"titulo": e(titulo), "cabeza": cabeza, "cuerpo": "\n".join(cuerpo)}
    return pagina.encode("utf-8")


def generar(con, nombre, formato, parametros):
    """(contenido bytes, tipo MIME, nombre de archivo, en_linea) del exporte en el formato pedido."""
    if formato not in FORMATOS:
        raise ExporteDesconocido("No existe el formato %s." % formato)
    titulo, encabezados, filas, moneda = exportar(con, nombre, parametros)
    archivo = "%s-%s.%s" % (nombre, date.today().strftime("%Y%m%d"), formato)
    if formato == "xlsx":
        hoja = "IF" if nombre in HOJAS_EXTRA_XLSX else nombre.replace("-", " ").capitalize()
        hojas = [(hoja, titulo, encabezados, filas, moneda)]
        if nombre in HOJAS_EXTRA_XLSX:
            hojas = [(hoja, titulo, encabezados, filas, moneda, {"totales": moneda})]
            antes, despues = HOJAS_EXTRA_XLSX[nombre](con, parametros or {})
            hojas = antes + hojas + despues
        return xlsx_escritor.contenido_xlsx_hojas(hojas), xlsx_escritor.TIPO_XLSX, archivo, False
    if formato == "csv":
        return a_csv(encabezados, filas_como_texto(encabezados, filas, moneda)), "text/csv; charset=utf-8", archivo, False
    return a_html(titulo, encabezados, filas, moneda), "text/html; charset=utf-8", archivo, True
