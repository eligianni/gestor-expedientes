"""Gmail (IMAP, solo lectura): baja los PDF adjuntos de los mails «NOTIFICACION OC» y los deja en la bandeja.

Nunca borra, mueve ni marca como leído nada del correo (carpeta abierta en solo lectura y `BODY.PEEK`). La clave es una
«contraseña de aplicación» de Google y vive en correo.json, al lado del config.json de esta PC (fuera de git), nunca
en la base compartida. Los PDF
se guardan en la carpeta `correo_oc` al lado de la base (la ven las dos PC); la bandeja es la tabla `correo_adjunto`.
"""
import email
import email.policy
import hashlib
import imaplib
import re
import threading
from datetime import date, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from gestor import config, db, negocio, oc_pdf, pdf_texto, util

SERVIDOR_POR_DEFECTO = "imap.gmail.com"
ASUNTO_POR_DEFECTO = "NOTIFICACION OC"
MINUTOS_POR_DEFECTO = 15
DIAS_ATRAS_POR_DEFECTO = 30
TANDA_ENCABEZADOS = 500
CARPETA_POR_DEFECTO = "INBOX"
_MESES_IMAP = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class ErrorCorreo(Exception):
    """No se pudo leer el correo (falta configurarlo, clave rechazada, sin conexión…). Mensaje para la usuaria."""


def configuracion(cfg):
    """Datos del correo de esta PC (correo.json al lado del config.json; `cfg["correo"]` si viene, como en las pruebas)
    con valores por defecto. `activo` si tiene usuario y clave."""
    datos = cfg.get("correo") if isinstance(cfg.get("correo"), dict) else config.cargar_correo(cfg)

    def entero(clave, defecto, minimo):
        try:
            return max(minimo, int(datos.get(clave, defecto)))
        except (TypeError, ValueError):
            return defecto

    usuario = str(datos.get("usuario") or "").strip()
    clave = str(datos.get("clave_aplicacion") or "").replace(" ", "")
    return {
        "servidor": str(datos.get("servidor") or SERVIDOR_POR_DEFECTO).strip(),
        "usuario": usuario,
        "clave": clave,
        "asunto": str(datos.get("asunto") or ASUNTO_POR_DEFECTO).strip(),
        "carpeta": str(datos.get("carpeta") or CARPETA_POR_DEFECTO).strip(),
        "minutos": entero("minutos", MINUTOS_POR_DEFECTO, 5),
        "dias_atras": entero("dias_atras", DIAS_ATRAS_POR_DEFECTO, 1),
        "revisar_solo": datos.get("revisar_solo", True) is not False,
        "activo": bool(usuario and clave),
    }


def carpeta_adjuntos(cfg):
    """Carpeta de los PDF bajados del correo: `correo_oc` al lado de la base (así la ven las dos PC)."""
    return config.ruta(cfg, "base_datos").parent / "correo_oc"


def ruta_adjunto(cfg, fila):
    """Ruta del PDF guardado de una fila de la bandeja (solo nombres simples: nada fuera de la carpeta)."""
    nombre = Path(fila["ruta"] or "").name
    if not nombre or nombre != fila["ruta"]:
        raise ErrorCorreo("El adjunto no tiene un archivo guardado.")
    return carpeta_adjuntos(cfg) / nombre


def _fecha_imap(dia):
    return "%02d-%s-%d" % (dia.day, _MESES_IMAP[dia.month - 1], dia.year)


def _ok(respuesta, que):
    estado, datos = respuesta
    if estado != "OK":
        raise ErrorCorreo("El servidor de correo rechazó %s." % que)
    return datos


def _uid_de(encabezado):
    m = re.search(rb"UID (\d+)", encabezado or b"")
    return m.group(1).decode("ascii") if m is not None else ""


def _partes(datos):
    """[(uid, contenido)] de una respuesta FETCH de imaplib."""
    return [(_uid_de(item[0]), item[1]) for item in datos or [] if isinstance(item, tuple) and len(item) >= 2]


def _id_mensaje(mensaje, uid, carpeta):
    valor = str(mensaje.get("Message-ID") or "").strip()
    return valor or "sin-id:%s:%s" % (carpeta, uid)


# Palabras que no cuentan al comparar el asunto («NOTIFICACIÓN DE OC N° 4500…» empieza con «NOTIFICACION OC») y prefijos
# de respuesta o reenvío que se saltean al principio.
PALABRAS_DE_RELLENO = {"de", "del", "la", "el", "n", "nro", "no", "num"}
PREFIJOS_RESPUESTA = {"re", "rv", "fw", "fwd", "tr", "reenviar", "reenviado"}


def _palabras(texto):
    texto = re.sub(r"\bo\s*\.\s*c\b\.?", "oc", util.normalizar_texto(texto or ""))  # «O.C.» = «OC»
    return [p for p in re.findall(r"[a-z0-9]+", texto) if p not in PALABRAS_DE_RELLENO]


def _asunto_coincide(asunto, buscado):
    """El asunto EMPIEZA con lo buscado, sin mayúsculas ni tildes y sin contar «de», «N°»…: «NOTIFICACIÓN DE OC N°
    4500605585 – Adquisición…» y «RV: Notificacion OC 4500…» coinciden con «NOTIFICACION OC»."""
    esperado = _palabras(buscado)
    if not esperado:
        return False
    texto = util.normalizar_texto(asunto or "")
    while True:  # «RE:», «RV:», «FW:»… al principio
        m = re.match(r"\s*([a-z]+)\s*:\s*", texto)
        if not m or m.group(1) not in PREFIJOS_RESPUESTA:
            break
        texto = texto[m.end():]
    return _palabras(texto)[:len(esperado)] == esperado


def _adjuntos_pdf(mensaje):
    adjuntos = []
    for parte in mensaje.walk():
        if parte.is_multipart():
            continue
        nombre = parte.get_filename() or ""
        tipo = parte.get_content_type()
        if tipo == "application/pdf" or nombre.lower().endswith(".pdf"):
            contenido = parte.get_payload(decode=True) or b""
            if contenido:
                adjuntos.append((Path(nombre).name or "adjunto.pdf", contenido))
    return adjuntos


def _fecha_mail(mensaje):
    try:
        return parsedate_to_datetime(str(mensaje.get("Date"))).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def buscar_mensajes(conf, conocidos, hoy=None, fabrica=None):
    """Mails con el asunto buscado de los últimos `dias_atras` días que no están en `conocidos` (Message-ID).

    Devuelve [{message_id, asunto, remitente, fecha_mail, adjuntos: [(nombre, bytes)]}]. Solo lee.
    """
    if not conf["activo"]:
        raise ErrorCorreo("Falta configurar el correo (usuario y contraseña de aplicación) en Configuración.")
    fabrica = fabrica or (lambda servidor: imaplib.IMAP4_SSL(servidor, 993, timeout=60))
    desde = (hoy or date.today()) - timedelta(days=conf["dias_atras"])
    try:
        cliente = fabrica(conf["servidor"])
    except OSError as error:
        raise ErrorCorreo("No se pudo conectar con %s. Revisá la conexión a internet o si la red del trabajo bloquea el "
                          "correo (detalle: %s)." % (conf["servidor"], error)) from None
    try:
        try:
            cliente.login(conf["usuario"], conf["clave"])
        except imaplib.IMAP4.error:
            raise ErrorCorreo("Gmail rechazó el usuario o la contraseña de aplicación. Revisalos en Configuración.") from None
        _ok(cliente.select('"%s"' % conf["carpeta"], readonly=True), "abrir la carpeta %s" % conf["carpeta"])
        # Gmail busca por palabras enteras y con tildes («NOTIFICACIÓN DE OC N°…» no coincide con «NOTIFICACION OC»):
        # se piden los mails de los últimos días y el asunto se compara acá (solo encabezados, en tandas).
        datos = _ok(cliente.uid("SEARCH", None, "SINCE", _fecha_imap(desde)), "la búsqueda")
        uids = [u.decode("ascii") for u in (datos[0] or b"").split()] if datos else []
        if not uids:
            return []
        encabezados = []
        for i in range(0, len(uids), TANDA_ENCABEZADOS):
            encabezados.extend(_partes(_ok(cliente.uid("FETCH", ",".join(uids[i:i + TANDA_ENCABEZADOS]),
                                                       "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID SUBJECT)])"),
                                           "leer los encabezados")))
        nuevos = []
        for uid, contenido in encabezados:
            cabecera = email.message_from_bytes(contenido or b"", policy=email.policy.default)
            if _id_mensaje(cabecera, uid, conf["carpeta"]) in conocidos:
                continue
            if not _asunto_coincide(str(cabecera.get("Subject") or ""), conf["asunto"]):
                continue
            nuevos.append(uid)
        mensajes = []
        for uid in nuevos:
            for _, contenido in _partes(_ok(cliente.uid("FETCH", uid, "(BODY.PEEK[])"), "leer un mail")):
                mensaje = email.message_from_bytes(contenido or b"", policy=email.policy.default)
                mensajes.append({
                    "message_id": _id_mensaje(mensaje, uid, conf["carpeta"]),
                    "asunto": str(mensaje.get("Subject") or "").strip(),
                    "remitente": parseaddr(str(mensaje.get("From") or ""))[1] or str(mensaje.get("From") or ""),
                    "fecha_mail": _fecha_mail(mensaje),
                    "adjuntos": _adjuntos_pdf(mensaje),
                })
        return mensajes
    except (imaplib.IMAP4.error, OSError) as error:
        raise ErrorCorreo("Error al leer el correo: %s" % error) from None
    finally:
        try:
            cliente.logout()
        except Exception:  # noqa: BLE001 — cerrar no debe tapar el error de verdad
            pass


def numero_de_pdf(contenido):
    """(número de OC, detalle del error) leyendo el PDF con el mismo lector de «Nueva OC»."""
    try:
        leido = oc_pdf.leer_oc(pdf_texto.texto_de_pdf(contenido))
    except (pdf_texto.PdfError, oc_pdf.OcIlegible) as error:
        return "", str(error)
    if not leido.get("numero"):
        return "", "No se encontró el número de la OC en el PDF."
    return leido["numero"], ""


def guardar_adjuntos(mensajes, carpeta):
    """Guarda cada PDF en la carpeta (nombre = huella del contenido: el mismo PDF no se duplica) y arma las filas
    para la bandeja. Un mail sin PDF queda registrado igual (así no se vuelve a bajar)."""
    carpeta = Path(carpeta)
    filas = []
    for m in mensajes:
        base = {k: m[k] for k in ("message_id", "asunto", "remitente", "fecha_mail")}
        if not m["adjuntos"]:
            filas.append(dict(base, archivo="", ruta="", sha256="", numero_oc="", estado="ILEGIBLE",
                              detalle="El mail no trae un PDF adjunto."))
            continue
        del_mail = []
        for nombre, contenido in m["adjuntos"]:
            huella = hashlib.sha256(contenido).hexdigest()
            ruta = "%s.pdf" % huella[:24]
            carpeta.mkdir(parents=True, exist_ok=True)
            destino = carpeta / ruta
            if not destino.exists():
                temporal = destino.with_suffix(".tmp")
                temporal.write_bytes(contenido)
                temporal.replace(destino)
            numero, detalle = numero_de_pdf(contenido)
            del_mail.append(dict(base, archivo=nombre, ruta=ruta, sha256=huella, numero_oc=numero,
                                 estado="NUEVO" if numero else "ILEGIBLE", detalle=detalle))
        filas.extend(_un_pdf_por_oc(del_mail))
    return filas


def _un_pdf_por_oc(adjuntos):
    """Un mail trae la OC y otros PDF (la disposición «DI-…», anexos): si alguno es una OC, los que no lo son quedan
    descartados y, si dos dicen la misma OC, se revisa uno solo (el que se llama «OC…»)."""
    if not any(a["numero_oc"] for a in adjuntos):
        return adjuntos
    elegidos = {}
    for a in adjuntos:
        if a["numero_oc"]:
            actual = elegidos.get(a["numero_oc"])
            if actual is None or (_nombre_de_oc(a["archivo"]) and not _nombre_de_oc(actual["archivo"])):
                elegidos[a["numero_oc"]] = a
    resultado = []
    for a in adjuntos:
        if not a["numero_oc"]:
            a = dict(a, estado="DESCARTADO", detalle="No es el PDF de una OC (vino en el mismo mail que la OC).")
        elif elegidos[a["numero_oc"]] is not a:
            a = dict(a, estado="DESCARTADO", detalle="Otro PDF de la misma OC en el mismo mail.")
        resultado.append(a)
    return resultado


def _nombre_de_oc(nombre):
    return bool(re.match(r"\s*oc\b", util.normalizar_texto(nombre or "")))


# Último resultado de esta PC (se muestra en Configuración y en la bandeja). Lo comparten los threads del servidor.
_ESTADO = {"ultima_revision": "", "error": "", "nuevos": 0}
_CANDADO = threading.Lock()
_REVISANDO = threading.Lock()


def ultimo_estado():
    with _CANDADO:
        return dict(_ESTADO)


def revisar(cfg, abrir_conexion, hoy=None, fabrica=None):
    """Busca mails nuevos, guarda sus PDF y los registra en la bandeja. Devuelve {nuevos, mensajes}.

    `abrir_conexion()` da una conexión nueva a la base (se usa dos veces y se cierra: nada de red dentro de una
    transacción). Un solo control a la vez por PC.
    """
    if not _REVISANDO.acquire(blocking=False):
        raise ErrorCorreo("Ya se está revisando el correo. Esperá un momento.")
    try:
        conf = configuracion(cfg)
        con = abrir_conexion()
        try:
            conocidos = negocio.mensajes_de_correo_conocidos(con)
        finally:
            con.close()
        mensajes = buscar_mensajes(conf, conocidos, hoy=hoy, fabrica=fabrica)
        filas = guardar_adjuntos(mensajes, carpeta_adjuntos(cfg))
        con = abrir_conexion()
        try:
            nuevos = negocio.registrar_adjuntos_correo(con, filas)
        finally:
            con.close()
        _anotar(error="", nuevos=nuevos)
        return {"nuevos": nuevos, "mensajes": len(mensajes)}
    except ErrorCorreo as error:
        _anotar(error=str(error), nuevos=0)
        raise
    finally:
        _REVISANDO.release()


def _anotar(error, nuevos):
    with _CANDADO:
        _ESTADO.update(ultima_revision=db.ahora_utc(), error=error, nuevos=nuevos)
