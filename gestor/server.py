"""Servidor HTTP local del gestor: ThreadingHTTPServer en 127.0.0.1 y despacho por la lista RUTAS."""
import email.parser
import email.policy
import getpass
import http.server
import io
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import unicodedata
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit

from gestor import (APP_ID, __version__, auth, comprobantes, config, controles, correo, db, docx_gen, exportes, factura_pdf, importar, migracion, negocio,
                    oc_pdf, pdf_texto, tablas, textos, xlsx, xlsx_escritor)

WEB = config.RAIZ / "web"

# Únicos archivos que se sirven fuera de /api/ (nada fuera de web/).
ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icono.svg": ("icono.svg", "image/svg+xml"),
    # Fuente Inter (OFL, ver web/fuentes/LICENSE-Inter.txt) guardada en la app: se ve igual sin internet.
    "/fuentes/inter.woff2": ("fuentes/inter.woff2", "font/woff2"),
}

_TAMANO_DESCARTE = 64 * 1024


class SinPuertoLibre(Exception):
    """Ningún puerto del rango está libre ni tiene al gestor corriendo."""


class ErrorHTTP(Exception):
    """Error con estado HTTP, código y mensaje para la usuaria."""

    def __init__(self, estado, codigo, mensaje):
        super().__init__(mensaje)
        self.estado = estado
        self.codigo = codigo
        self.mensaje = mensaje


def validacion(mensaje):
    return ErrorHTTP(400, "validacion", mensaje)


def huella_codigo():
    """(archivo, fecha, tamaño) del código Python: si cambia en el disco (un `git pull`), el programa abierto quedó viejo."""
    archivos = sorted((config.RAIZ / "gestor").glob("*.py")) + [config.RAIZ / "app.py"]
    huella = []
    for archivo in archivos:
        try:
            dato = archivo.stat()
        except OSError:
            continue
        huella.append((archivo.name, dato.st_mtime_ns, dato.st_size))
    return tuple(huella)


# Política de contenido: solo archivos propios (sin scripts de afuera ni embebidos en otra página).
CSP = ("default-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
       "form-action 'self'")


def cabeceras_seguridad(h):
    """Cabeceras de toda respuesta: nada en caché, sin incrustar en otra página, sin adivinar tipos ni mandar Referer."""
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("X-Frame-Options", "DENY")
    h.send_header("Referrer-Policy", "no-referrer")
    h.send_header("Content-Security-Policy", CSP)
    if getattr(h.server, "tls", False):
        h.send_header("Strict-Transport-Security", "max-age=31536000")
    for cookie in getattr(h, "_cookies", None) or ():
        h.send_header("Set-Cookie", cookie)


def responder(h, estado, cuerpo, tipo):
    h.send_response(estado)
    h.send_header("Content-Type", tipo)
    h.send_header("Content-Length", str(len(cuerpo)))
    cabeceras_seguridad(h)
    if getattr(h.server, "huella", None) is not None and huella_codigo() != h.server.huella:
        h.send_header("X-Gestor-Desactualizado", "1")
    h.end_headers()
    h.wfile.write(cuerpo)


def responder_json(h, estado, dic):
    responder(h, estado, json.dumps(dic, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")


TIPO_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TIPO_CSV = "text/csv; charset=utf-8"


class Archivo:
    """Respuesta binaria de una ruta (descarga) en lugar del sobre JSON."""

    def __init__(self, contenido, tipo, nombre, en_linea=False):
        self.contenido, self.tipo, self.nombre, self.en_linea = contenido, tipo, nombre, en_linea


def responder_archivo(h, archivo):
    h.send_response(200)
    h.send_header("Content-Type", archivo.tipo)
    h.send_header("Content-Length", str(len(archivo.contenido)))
    disposicion = "inline" if archivo.en_linea else "attachment"
    # Nombre sin tildes de respaldo (filename=) y el nombre exacto (filename*=) para los navegadores que lo entienden.
    respaldo = unicodedata.normalize("NFKD", archivo.nombre).encode("ascii", "ignore").decode("ascii").replace('"', "")
    h.send_header("Content-Disposition", '%s; filename="%s"; filename*=UTF-8\'\'%s'
                  % (disposicion, respaldo, quote(archivo.nombre, safe="")))
    cabeceras_seguridad(h)
    h.end_headers()
    h.wfile.write(archivo.contenido)


def _error(codigo, mensaje):
    return {"ok": False, "error": {"codigo": codigo, "mensaje": mensaje}}


def _ok(datos):
    return {"ok": True, "datos": datos}


# --- Cuerpos ---------------------------------------------------------------

def leer_json(h, cuerpo):
    if not cuerpo:
        return {}
    try:
        datos = json.loads(cuerpo.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise validacion("El cuerpo del pedido no es JSON válido.") from None
    if not isinstance(datos, dict):
        raise validacion("El cuerpo del pedido debe ser un objeto JSON.")
    return datos


def leer_multipart(h, cuerpo):
    """multipart/form-data → (campos de texto, {nombre: (nombre_de_archivo, bytes)})."""
    tipo = h.headers.get("Content-Type") or ""
    if not tipo.lower().startswith("multipart/form-data"):
        raise validacion("Se esperaba un formulario con un archivo (multipart/form-data).")
    crudo = b"Content-Type: " + tipo.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + cuerpo
    mensaje = email.parser.BytesParser(policy=email.policy.default).parsebytes(crudo)
    if not mensaje.is_multipart():
        raise validacion("El formulario enviado no se pudo leer.")
    campos, archivos = {}, {}
    for parte in mensaje.iter_parts():
        nombre = parte.get_param("name", header="content-disposition")
        if not nombre:
            continue
        contenido = parte.get_payload(decode=True) or b""
        nombre_archivo = parte.get_filename()
        if nombre_archivo is not None:
            archivos[nombre] = (nombre_archivo, contenido)
        else:
            campos[nombre] = contenido.decode("utf-8")
    return campos, archivos


# --- Rutas -----------------------------------------------------------------

def salud(h, m, cuerpo):
    if h.server.modo == "servidor":  # a quien no inició sesión no se le dice con qué usuario corre el servidor
        return 200, {"app": APP_ID, "version": __version__, "db": h.server.estado_db, "modo": "servidor"}
    return 200, {"app": APP_ID, "version": __version__, "db": h.server.estado_db, "usuario": getpass.getuser()}


# --- Sesión y usuarios (modo servidor) ---------------------------------------

def _solo_servidor(h):
    if h.server.modo != "servidor":
        raise ErrorHTTP(422, "negocio", "Los usuarios se manejan solo en el programa instalado como servidor.")


def _cookie_sesion(token, borrar=False):
    """Cookie de sesión: solo por HTTPS (Secure), invisible para JavaScript (HttpOnly), nunca en pedidos que vienen de
    otro sitio (SameSite=Strict) y sin fecha (se borra al cerrar el navegador). El prefijo __Host- impide pisarla."""
    if borrar:
        return "%s=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict" % auth.NOMBRE_COOKIE
    return "%s=%s; Path=/; Secure; HttpOnly; SameSite=Strict" % (auth.NOMBRE_COOKIE, token)


def _datos_sesion(h, usuario):
    return {"modo": h.server.modo, "usuario": usuario, "roles": auth.ROLES,
            "minutos_inactividad": auth.MINUTOS_INACTIVIDAD}


def sesion_leer(h, m, cuerpo):
    return 200, _ok(_datos_sesion(h, h.usuario))


def sesion_ingresar(h, m, cuerpo):
    _solo_servidor(h)
    datos = leer_json(h, cuerpo)
    try:
        token, usuario = auth.ingresar(h.conexion(), datos.get("usuario"), datos.get("clave"), h.ip)
    except auth.ErrorAcceso as error:
        raise ErrorHTTP(401, "sin_sesion", str(error)) from None
    h._cookies = [_cookie_sesion(token)]
    return 200, _ok(_datos_sesion(h, usuario))


def sesion_salir(h, m, cuerpo):
    _solo_servidor(h)
    auth.SESIONES.cerrar(h.token)
    if h.usuario is not None:
        auth.registrar_salida(h.conexion(), h.usuario["nombre_usuario"], h.ip)
    h._cookies = [_cookie_sesion(None, borrar=True)]
    return 200, _ok({"salio": True})


def sesion_clave(h, m, cuerpo):
    _solo_servidor(h)
    datos = leer_json(h, cuerpo)
    usuario = auth.cambiar_clave(h.conexion(), h.usuario["id"], datos.get("actual"), datos.get("nueva"), h.ip)
    # Cierra las otras sesiones de la usuaria y le abre una nueva a esta.
    auth.SESIONES.cerrar_de_usuario(usuario["id"])
    h._cookies = [_cookie_sesion(auth.SESIONES.crear(usuario, h.ip))]
    return 200, _ok(_datos_sesion(h, usuario))


def usuarios_listar(h, m, cuerpo):
    _solo_servidor(h)
    return 200, _ok({"usuarios": auth.listar_usuarios(h.conexion()), "roles": auth.ROLES})


def usuario_crear(h, m, cuerpo):
    _solo_servidor(h)
    datos = leer_json(h, cuerpo)
    clave = auth.clave_temporal()
    usuario = auth.crear_usuario(h.conexion(), datos.get("nombre_usuario"), datos.get("nombre"), datos.get("rol"), clave)
    return 200, _ok(dict(usuario, clave_temporal=clave))


def usuario_editar(h, m, cuerpo):
    _solo_servidor(h)
    datos = leer_json(h, cuerpo)
    cambios = {clave: datos[clave] for clave in ("nombre", "rol", "activo") if clave in datos}
    return 200, _ok(auth.editar_usuario(h.conexion(), int(m.group("id")), datos.get("version"), cambios, h.usuario["id"]))


def usuario_blanquear(h, m, cuerpo):
    _solo_servidor(h)
    datos = leer_json(h, cuerpo)
    return 200, _ok(auth.blanquear_clave(h.conexion(), int(m.group("id")), datos.get("version"), h.ip))


def usuario_desbloquear(h, m, cuerpo):
    _solo_servidor(h)
    return 200, _ok(auth.desbloquear(h.conexion(), int(m.group("id")), h.ip))


def accesos(h, m, cuerpo):
    _solo_servidor(h)
    return 200, _ok({"accesos": auth.accesos_recientes(h.conexion())})


# Lo que en el servidor no se hace desde el navegador: apagarlo, cambiarle la base o abrir carpetas en su pantalla.
NO_EN_SERVIDOR = {
    ("POST", "/api/apagar"): "El servidor no se apaga desde el navegador (lo hace Sistemas o la administradora en esa PC).",
    ("PUT", "/api/config-local"): "La ubicación de la base del servidor se cambia en el servidor (servidor.json).",
    ("PUT", "/api/clave-especial"): "En el servidor, deshacer un envío pide tu propia contraseña de administradora.",
}
_ABRIR_CARPETA = re.compile(r"/api/expedientes/\d+/carpeta/abrir")


def base_estado(h, m, cuerpo):
    ultimo = db.ultimo_backup(config.ruta(h.server.cfg, "carpeta_backups"))
    return 200, _ok({
        "integridad": "ok" if h.server.integridad else "falla",
        "ultimo_backup": ultimo.name if ultimo is not None else None,
        "ultimo_backup_diario": _nombre(db.ultimo_backup_diario(config.ruta(h.server.cfg, "carpeta_backups"))),
    })


def _nombre(ruta):
    return ruta.name if ruta is not None else None


def base_restaurar(h, m, cuerpo):
    cfg = h.server.cfg
    ultimo = db.ultimo_backup(config.ruta(cfg, "carpeta_backups"))
    if ultimo is None:
        return 422, _error("negocio", "No hay copias de seguridad para restaurar.")
    ruta_base = config.ruta(cfg, "base_datos")
    db.restaurar_backup(ultimo, ruta_base)
    con = h.conexion()
    h.server.integridad = db.verificar_integridad(con)
    h.server.estado_db = "ok"
    return 200, _ok({"restaurado": ultimo.name})


def base_backup(h, m, cuerpo):
    cfg = h.server.cfg
    destino = db.hacer_backup(config.ruta(cfg, "base_datos"), config.ruta(cfg, "carpeta_backups"),
                              int(cfg.get("backups_a_conservar", 30)))
    return 200, _ok({"backup": destino.name})


CLAVES_CONFIG_LOCAL = ("base_datos", "carpeta_backups", "backups_a_conservar", "carpeta_salidas", "puerto_preferido",
                       "puerto_maximo")


def config_local_leer(h, m, cuerpo):
    guardada = config.cargar_config()
    en_uso = h.server.cfg
    return 200, _ok({
        "archivo": guardada["_ruta"],
        "guardada": {clave: guardada.get(clave) for clave in CLAVES_CONFIG_LOCAL},
        "en_uso": {"base_datos": str(config.ruta(en_uso, "base_datos")),
                   "carpeta_backups": str(config.ruta(en_uso, "carpeta_backups"))},
    })


def config_local_guardar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    base = datos.get("base_datos")
    if not isinstance(base, str) or not base.strip():
        raise validacion("Indicá la ubicación de la base de datos (por ejemplo una carpeta compartida).")
    base = base.strip()
    if not base.lower().endswith(".db"):
        raise validacion("La base de datos tiene que ser un archivo .db.")
    cfg = config.cargar_config()
    cfg["base_datos"] = base
    config.guardar_config(cfg)
    return 200, _ok({"base_datos": base, "mensaje": "Guardado. La nueva ubicación rige al volver a abrir el programa."})


# --- Correo (Gmail) --------------------------------------------------------------

def _estado_correo(h):
    conf = correo.configuracion(h.server.cfg)
    return dict(correo.ultimo_estado(), configurado=conf["activo"], usuario=conf["usuario"], servidor=conf["servidor"],
                asunto=conf["asunto"], minutos=conf["minutos"], dias_atras=conf["dias_atras"],
                revisar_solo=conf["revisar_solo"], carpeta=str(correo.carpeta_adjuntos(h.server.cfg)),
                para_revisar=negocio.cantidad_correo_oc(h.conexion()))


def correo_estado(h, m, cuerpo):
    return 200, _ok(_estado_correo(h))


def correo_config(h, m, cuerpo):
    """Guarda el correo en correo.json de esta PC (fuera de git). La clave vacía conserva la guardada (nunca se devuelve)."""
    datos = leer_json(h, cuerpo)
    usuario = str(datos.get("usuario") or "").strip()
    if usuario and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", usuario):
        raise validacion("El usuario es la dirección de correo completa (por ejemplo, nombre@gmail.com).")
    clave = str(datos.get("clave_aplicacion") or "").replace(" ", "")
    if clave and not re.fullmatch(r"[A-Za-z]{16}", clave):
        raise validacion("La contraseña de aplicación de Google tiene 16 letras (se puede pegar con o sin espacios).")
    asunto = str(datos.get("asunto") or correo.ASUNTO_POR_DEFECTO).strip()
    try:
        minutos = int(datos.get("minutos") or correo.MINUTOS_POR_DEFECTO)
    except (TypeError, ValueError):
        raise validacion("Cada cuántos minutos: escribí un número entero.") from None
    if minutos < 5:
        raise validacion("Revisar el correo como mucho cada 5 minutos.")
    actual = config.cargar_correo(h.server.cfg)
    nuevo = dict(actual, usuario=usuario, asunto=asunto, minutos=minutos, revisar_solo=bool(datos.get("revisar_solo", True)))
    if clave:
        nuevo["clave_aplicacion"] = clave
    if not usuario:
        nuevo.pop("clave_aplicacion", None)
    config.guardar_correo(h.server.cfg, nuevo)
    return 200, _ok(_estado_correo(h))


def correo_revisar(h, m, cuerpo):
    try:
        resultado = correo.revisar(h.server.cfg, lambda: db.conectar(config.ruta(h.server.cfg, "base_datos")))
    except correo.ErrorCorreo as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None
    return 200, _ok(dict(resultado, estado=_estado_correo(h)))


def correo_oc_listar(h, m, cuerpo):
    return 200, _ok(negocio.listar_correo_oc(h.conexion(), _consulta(h).get("estado") or None))


def correo_adjunto_estado(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.marcar_adjunto_correo(h.conexion(), m.group("id"), datos.get("version"), datos.get("estado")))


def correo_adjunto_pdf(h, m, cuerpo):
    nombre, contenido = _pdf_del_correo(h, m.group("id"))
    return 200, Archivo(contenido, "application/pdf", nombre, en_linea=True)


def apagar(h, m, cuerpo):
    servidor = h.server

    def detener():
        servidor.shutdown()  # desde otro thread: el que atiende este pedido no puede llamarlo
        servidor.server_close()

    threading.Thread(target=detener, daemon=True).start()
    return 200, _ok({"apagando": True})


def pendientes(h, m, cuerpo):
    return 200, _ok(negocio.pendientes(h.conexion(), hoy=_consulta(h).get("hoy") or None))


def _datos_parametros(con):
    return {"parametros": db.leer_parametros(con), "versiones": db.versiones_parametros(con)}


def parametros_leer(h, m, cuerpo):
    return 200, _ok(_datos_parametros(h.conexion()))


def parametros_guardar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    clave = datos.get("clave")
    if not isinstance(clave, str) or not clave:
        raise validacion("Falta la clave del parámetro.")
    if "valor" not in datos:
        raise validacion("Falta el valor del parámetro.")
    version = datos.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise validacion("Falta la versión del parámetro.")
    con = h.conexion()
    if clave not in db.versiones_parametros(con):
        raise ErrorHTTP(404, "no_encontrado", "No existe el parámetro %s." % clave)
    db.guardar_parametro(con, clave, datos["valor"], version)
    return 200, _ok(_datos_parametros(con))


def _pedido_importacion(h, cuerpo):
    """Valida el formulario de importación y devuelve (efector, nombre_archivo, contenido, parametros)."""
    campos, archivos = leer_multipart(h, cuerpo)
    efector = (campos.get("efector") or "").strip()
    if efector not in ("HBI", "CASPH"):
        raise validacion("Elegí el efector (HBI o CASPH) antes de importar.")
    if "archivo" not in archivos or not archivos["archivo"][1]:
        raise validacion("Elegí el archivo z_compras2 (.xlsx) a importar.")
    nombre, contenido = archivos["archivo"]
    parametros = db.leer_parametros(h.conexion())
    try:
        encabezados, _ = xlsx.leer_tabla(io.BytesIO(contenido))
    except xlsx.XlsxError:
        encabezados = []  # el importador da el error del archivo
    falta = importar.falta_configuracion(efector, parametros, encabezados)
    if falta:
        raise ErrorHTTP(422, "negocio", falta)
    return efector, nombre, contenido, parametros


def importar_vista_previa(h, m, cuerpo):
    efector, _, contenido, parametros = _pedido_importacion(h, cuerpo)
    informe = importar.analizar(io.BytesIO(contenido), efector, parametros, con=h.conexion())
    return 200, _ok(informe)


def importar_confirmar(h, m, cuerpo):
    efector, nombre, contenido, parametros = _pedido_importacion(h, cuerpo)
    informe = importar.importar(h.conexion(), io.BytesIO(contenido), efector, parametros, archivo=nombre)
    return 200, _ok(informe)


def _pedido_migracion(h, cuerpo):
    _, archivos = leer_multipart(h, cuerpo)
    faltan = [nombre for clave, nombre in (("numeracion", "la NUMERACIÓN"), ("remitos", "el seguimiento de remitos"))
              if not (archivos.get(clave) and archivos[clave][1])]
    if faltan:
        raise validacion("Elegí %s (.xlsx)." % " y ".join(faltan))
    try:
        hojas_num, hojas_rem = migracion.leer_archivos(archivos["numeracion"][1], archivos["remitos"][1])
    except migracion.ErrorMigracion as error:
        raise validacion(str(error)) from None
    return hojas_num, hojas_rem, "%s + %s" % (archivos["numeracion"][0], archivos["remitos"][0])


def _pedido_centralizadas(h, cuerpo):
    _, archivos = leer_multipart(h, cuerpo)
    if not (archivos.get("archivo") and archivos["archivo"][1]):
        raise validacion("Elegí el seguimiento de centralizadas (.xlsx).")
    nombre, contenido = archivos["archivo"]
    try:
        return xlsx.leer_hojas(io.BytesIO(contenido)), nombre
    except xlsx.XlsxError as error:
        raise validacion(str(error)) from None


def centralizadas_vista_previa(h, m, cuerpo):
    hojas, _ = _pedido_centralizadas(h, cuerpo)
    try:
        return 200, _ok(migracion.planificar_centralizadas(h.conexion(), hojas))
    except migracion.ErrorMigracion as error:
        raise validacion(str(error)) from None


def centralizadas_confirmar(h, m, cuerpo):
    hojas, nombre = _pedido_centralizadas(h, cuerpo)
    try:
        return 200, _ok(migracion.migrar_centralizadas(h.conexion(), hojas, nombre))
    except migracion.ErrorMigracion as error:
        raise validacion(str(error)) from None


def migracion_vista_previa(h, m, cuerpo):
    hojas_num, hojas_rem, _ = _pedido_migracion(h, cuerpo)
    try:
        return 200, _ok(migracion.planificar(h.conexion(), hojas_num, hojas_rem))
    except migracion.ErrorMigracion as error:
        raise validacion(str(error)) from None


def migracion_confirmar(h, m, cuerpo):
    hojas_num, hojas_rem, nombres = _pedido_migracion(h, cuerpo)
    try:
        return 200, _ok(migracion.migrar(h.conexion(), hojas_num, hojas_rem, nombres))
    except migracion.ErrorMigracion as error:
        raise validacion(str(error)) from None


def importaciones(h, m, cuerpo):
    return 200, _ok(db.listar_importaciones(h.conexion()))


def _consulta(h):
    return {clave: valores[-1] for clave, valores in parse_qs(urlsplit(h.path).query).items()}


def oc_listar(h, m, cuerpo):
    q = _consulta(h)
    efector = q.get("efector") or None
    return 200, _ok(negocio.listar_oc(
        h.conexion(), efector=efector, texto=q.get("q", ""), incluir_excluidas=q.get("excluidas") == "1",
        area=q.get("area") or None,
    ))


def oc_area(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_area_oc(h.conexion(), m.group("numero"), datos.get("version"), datos.get("area")))


def oc_crear(h, m, cuerpo):
    return 200, _ok(negocio.crear_oc_manual(h.conexion(), leer_json(h, cuerpo)))


def oc_ficha(h, m, cuerpo):
    return 200, _ok(negocio.ficha_oc(h.conexion(), m.group("numero")))


def oc_consumo(h, m, cuerpo):
    return 200, _ok(negocio.consumo_oc(h.conexion(), m.group("numero"), _consulta(h).get("efector")))


def oc_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.actualizar_oc(h.conexion(), m.group("numero"), datos.get("version"), datos.get("cambios")))


def _pdf_del_correo(h, id_adjunto):
    """(nombre, contenido) del PDF de la bandeja «OC recibidas por mail»."""
    fila = negocio.leer_adjunto_correo(h.conexion(), id_adjunto)
    try:
        return fila["archivo"] or "oc.pdf", correo.ruta_adjunto(h.server.cfg, fila).read_bytes()
    except (correo.ErrorCorreo, OSError):
        raise ErrorHTTP(422, "negocio", "No se encuentra el PDF guardado de ese mail (carpeta correo_oc al lado de la base).") from None


def oc_pdf_leer(h, m, cuerpo):
    """PDF digital de la OC (o su texto pegado) → comparación con la base, sin guardar nada."""
    campos, archivos = leer_multipart(h, cuerpo)
    nombre = ""
    if campos.get("correo_adjunto") and not (archivos.get("archivo") and archivos["archivo"][1]):
        archivos["archivo"] = _pdf_del_correo(h, campos["correo_adjunto"])
    if archivos.get("archivo") and archivos["archivo"][1]:
        nombre, contenido = archivos["archivo"]
        try:
            texto = pdf_texto.texto_de_pdf(contenido)
        except pdf_texto.PdfError as error:
            raise ErrorHTTP(422, "negocio", str(error)) from None
    else:
        texto = (campos.get("texto") or "").strip()
        if not texto:
            raise validacion("Elegí el PDF de la OC o pegá su texto.")
    try:
        leido = oc_pdf.leer_oc(texto)
    except oc_pdf.OcIlegible as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None
    comparacion = negocio.comparar_oc_pdf(h.conexion(), m.group("numero"), leido)
    comparacion["archivo"] = nombre
    return 200, _ok(comparacion)


def _leer_pdf_de_pedido(h, cuerpo):
    """(nombre del archivo, datos de la OC leídos) de un formulario con el PDF (`archivo`) o su texto (`texto`)."""
    campos, archivos = leer_multipart(h, cuerpo)
    nombre = ""
    if campos.get("correo_adjunto") and not (archivos.get("archivo") and archivos["archivo"][1]):
        archivos["archivo"] = _pdf_del_correo(h, campos["correo_adjunto"])
    if archivos.get("archivo") and archivos["archivo"][1]:
        nombre, contenido = archivos["archivo"]
        try:
            texto = pdf_texto.texto_de_pdf(contenido)
        except pdf_texto.PdfError as error:
            raise ErrorHTTP(422, "negocio", str(error)) from None
    else:
        texto = (campos.get("texto") or "").strip()
        if not texto:
            raise validacion("Elegí el PDF de la OC o pegá su texto.")
    try:
        return nombre, oc_pdf.leer_oc(texto)
    except oc_pdf.OcIlegible as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None


def oc_nueva_leer(h, m, cuerpo):
    """PDF de una OC nueva → datos para confirmar en la ventana «Nueva OC» (no guarda nada)."""
    nombre, leido = _leer_pdf_de_pedido(h, cuerpo)
    if not leido.get("numero"):
        raise ErrorHTTP(422, "negocio", "No se encontró el número de la OC en el PDF.")
    existe = db.leer_fila(h.conexion(), "oc", {"numero": leido["numero"]}) is not None
    return 200, _ok({"leido": leido, "existe": existe, "archivo": nombre})


def oc_nueva_crear(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.crear_oc_desde_pdf(h.conexion(), datos.get("oc"), datos.get("archivo") or "", datos.get("leido"),
                                               datos.get("subrenglones"), datos.get("correo_adjunto")))


def renglon_por_efector(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_por_efector(h.conexion(), m.group("numero"), m.group("pos"), datos.get("version"),
                                                datos.get("por_efector")))


def renglon_subrenglones(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_subrenglones(h.conexion(), m.group("numero"), m.group("pos"), datos.get("version"),
                                                 datos.get("subrenglones")))


def oc_pdf_aplicar(h, m, cuerpo):
    return 200, _ok(negocio.aplicar_oc_pdf(h.conexion(), m.group("numero"), leer_json(h, cuerpo)))


def tabla_ver(h, m, cuerpo):
    try:
        return 200, _ok(tablas.tabla(h.conexion(), m.group("nombre"), _efector_filtro(_consulta(h).get("efector"))))
    except tablas.TablaDesconocida as error:
        raise ErrorHTTP(404, "no_encontrado", str(error)) from None


def tabla_exportar(h, m, cuerpo):
    """Formulario (campo `datos` con JSON) → .xlsx de lo que se ve en la tabla. Se envía con un <form>, no con fetch,
    para que el navegador descargue el archivo."""
    try:
        campos = parse_qs(cuerpo.decode("utf-8"), keep_blank_values=True)
        pedido = json.loads((campos.get("datos") or [""])[0])
        contenido, nombre = tablas.exportar_xlsx(pedido)
    except (UnicodeDecodeError, ValueError) as error:
        raise validacion("No se pudo exportar la tabla: %s" % error) from None
    return 200, Archivo(contenido, xlsx_escritor.TIPO_XLSX, nombre)


def renglon_agregar(h, m, cuerpo):
    return 200, _ok(negocio.agregar_renglon(h.conexion(), m.group("numero"), leer_json(h, cuerpo)))


def inicio_alertas(h, m, cuerpo):
    q = _consulta(h)
    return 200, _ok(negocio.alertas(h.conexion(), hoy=q.get("hoy") or None, integridad_ok=bool(h.server.integridad)))


def calendario(h, m, cuerpo):
    q = _consulta(h)
    efector = q.get("efector") or None
    return 200, _ok(negocio.calendario(
        h.conexion(), q.get("anio") or "", efector=None if efector == "Ambos" else efector,
        tipo=q.get("tipo") or None, sap=q.get("sap") or None, hoy=q.get("hoy") or None,
        desde=q.get("desde") or None, hasta=q.get("hasta") or None, proveedor=q.get("proveedor") or None,
        area=q.get("area") or None,
    ))


def expedientes_listar(h, m, cuerpo):
    q = _consulta(h)
    filtros = {clave: q.get(clave) or None for clave in ("estado", "tipo", "periodo", "sap", "entrega", "efector")}
    if filtros["efector"] == "Ambos":
        filtros["efector"] = None
    return 200, _ok(negocio.listar_expedientes(h.conexion(), **filtros))


def expediente_crear(h, m, cuerpo):
    return 200, _ok(negocio.crear_expediente(h.conexion(), leer_json(h, cuerpo)))


def expediente_obtener(h, m, cuerpo):
    return 200, _ok(negocio.obtener_expediente(h.conexion(), m.group("id")))


def expediente_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.actualizar_expediente(h.conexion(), m.group("id"), datos.get("version"), datos.get("cambios")))


def expediente_controles(h, m, cuerpo):
    return 200, _ok(controles.controlar(h.conexion(), m.group("id")))


def expediente_nota(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    con = h.conexion()
    expediente = negocio.guardar_nota(
        con, m.group("id"), datos.get("version"), datos.get("codigo"), datos.get("referencia"), datos.get("texto"),
    )
    respuesta = controles.controlar(con, expediente["id"])
    respuesta["expediente"] = expediente
    return 200, _ok(respuesta)


def expediente_textos(h, m, cuerpo):
    return 200, _ok(negocio.textos_del_expediente(h.conexion(), m.group("id")))


def expediente_cv_docx(h, m, cuerpo):
    cv = negocio.datos_cv(h.conexion(), m.group("id"))
    contenido = docx_gen.generar_cv(config.RAIZ / cv["plantilla"], cv["datos"])
    return 200, Archivo(contenido, TIPO_DOCX, cv["archivo"])


def expediente_cv_verificar(h, m, cuerpo):
    """¿Se puede armar el certificado de validación? Devuelve el nombre del archivo o el dato que falta (422)."""
    return 200, _ok({"archivo": negocio.datos_cv(h.conexion(), m.group("id"))["archivo"]})


def expediente_autorizacion_docx(h, m, cuerpo):
    autorizacion = negocio.datos_autorizacion(h.conexion(), m.group("id"))
    contenido = docx_gen.generar_autorizacion_docx(autorizacion["referencia"], autorizacion["cuerpo"])
    return 200, Archivo(contenido, TIPO_DOCX, autorizacion["archivo"])


def _efector_filtro(valor):
    return None if valor in (None, "", "Ambos") else valor


def entregas_listar(h, m, cuerpo):
    q = _consulta(h)
    con = h.conexion()
    efector = _efector_filtro(q.get("efector"))
    return 200, _ok({"entregas": negocio.listar_entregas(con, efector),
                     "firmados_sin_entrega": negocio.firmados_sin_entrega(con, efector)})


def entrega_crear(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.crear_entrega(h.conexion(), datos.get("efector"), datos.get("nombre") or ""))


def entrega_obtener(h, m, cuerpo):
    return 200, _ok(negocio.obtener_entrega(h.conexion(), m.group("id")))


def entrega_asignar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.asignar_a_entrega(h.conexion(), m.group("id"), datos.get("version"), datos.get("expedientes")))


def entrega_quitar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.quitar_de_entrega(h.conexion(), m.group("id"), datos.get("version"), datos.get("expedientes")))


def entrega_enviar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.enviar_entrega(h.conexion(), m.group("id"), datos.get("version"), datos.get("fecha")))


def entrega_deshacer_envio(h, m, cuerpo):
    """Deshacer el envío pide la contraseña (la de la administradora en el servidor; la especial en el modo local)."""
    datos = leer_json(h, cuerpo)
    try:
        auth.confirmar_permiso_especial(h.conexion(), h.usuario, datos.get("clave"), h.ip)
    except auth.ErrorAcceso as error:
        raise ErrorHTTP(403, "sin_permiso", str(error)) from None
    return 200, _ok(negocio.deshacer_envio(h.conexion(), m.group("id"), datos.get("version"), datos.get("motivo")))


def clave_especial_ver(h, m, cuerpo):
    return 200, _ok({"modo": h.server.modo, "configurada": auth.hay_clave_especial(h.conexion())})


def clave_especial_guardar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    try:
        auth.guardar_clave_especial(h.conexion(), datos.get("nueva"), datos.get("actual") or "", ip=h.ip)
    except auth.ErrorUsuario as error:
        raise validacion(str(error)) from None
    except auth.ErrorAcceso as error:
        raise ErrorHTTP(403, "sin_permiso", str(error)) from None
    return 200, _ok({"modo": h.server.modo, "configurada": True})


def comunicaciones_listar(h, m, cuerpo):
    q = _consulta(h)
    return 200, _ok(negocio.listar_comunicaciones(h.conexion(), expediente_id=q.get("expediente") or None, sap=q.get("sap") or None,
                                                  estado=q.get("estado") or None, efector=_efector_filtro(q.get("efector"))))


def _mail_elegido(h, datos):
    """Lee de Gmail el mail elegido (`mail: {uid, message_id}`): el contenido sale del correo, no del navegador."""
    elegido = datos.get("mail")
    if not isinstance(elegido, dict):
        raise validacion("Elegí un mail de la búsqueda.")
    try:
        return correo.leer_mail(h.server.cfg, elegido.get("uid"), str(elegido.get("message_id") or ""))
    except correo.ErrorCorreo as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None


def comunicacion_crear(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    if isinstance(datos, dict) and datos.get("mail"):
        datos = dict(datos, mail=_mail_elegido(h, datos))
    return 200, _ok(negocio.crear_comunicacion(h.conexion(), datos))


def correo_mails_buscar(h, m, cuerpo):
    """Busca mails en Gmail (sin texto y con `sap`, los de y para los mails del proveedor y sus contactos)."""
    q = _consulta(h)
    texto = (q.get("texto") or "").strip()
    sugerida = ""
    if q.get("sap"):
        sugerida = correo.consulta_de_direcciones(negocio.direcciones_de_proveedor(h.conexion(), q.get("sap")))
    if not texto:
        if not sugerida:
            return 200, _ok({"consulta": "", "mails": []})
        texto = sugerida
    try:
        mails = correo.buscar_mails(h.server.cfg, texto)
    except correo.ErrorCorreo as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None
    return 200, _ok({"consulta": texto, "cuenta": correo.configuracion(h.server.cfg)["usuario"].lower(),
                     "mails": [dict(x, enlace=negocio.enlace_gmail(x["message_id"])) for x in mails]})


def correo_mail_leer(h, m, cuerpo):
    """Vista previa del mail antes de vincularlo."""
    q = _consulta(h)
    try:
        datos = correo.leer_mail(h.server.cfg, m.group("uid"), q.get("message_id") or "")
    except correo.ErrorCorreo as error:
        raise ErrorHTTP(422, "negocio", str(error)) from None
    return 200, _ok(dict(datos, enlace=negocio.enlace_gmail(datos["message_id"])))


def comunicacion_vincular_mail(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    mail = _mail_elegido(h, datos)
    return 200, _ok(negocio.vincular_mail(h.conexion(), m.group("id"), datos.get("version"), mail, datos.get("estado") or ""))


def comunicacion_desvincular_mail(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.desvincular_mail(h.conexion(), m.group("id"), datos.get("version")))


def comunicacion_resolver(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.resolver_comunicacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("resolucion") or ""))


def comunicacion_anular(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.anular_comunicacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("motivo")))


def comunicacion_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.editar_comunicacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("cambios")))


def actualizacion_agregar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.agregar_actualizacion(h.conexion(), m.group("id"), datos.get("version"), datos))


def actualizacion_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.editar_actualizacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("cambios")))


def actualizacion_anular(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.anular_actualizacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("motivo")))


def proveedores_listar(h, m, cuerpo):
    return 200, _ok(negocio.listar_proveedores(h.conexion(), _consulta(h).get("buscar") or ""))


def proveedor_ficha(h, m, cuerpo):
    return 200, _ok(negocio.ficha_proveedor(h.conexion(), m.group("sap")))


def proveedor_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.editar_proveedor(h.conexion(), m.group("sap"), datos.get("version"), datos.get("cambios")))


def contacto_crear(h, m, cuerpo):
    return 200, _ok(negocio.crear_contacto(h.conexion(), m.group("sap"), leer_json(h, cuerpo)))


def contacto_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    cambios = {k: v for k, v in datos.items() if k != "version"}
    return 200, _ok(negocio.editar_contacto(h.conexion(), m.group("id"), datos.get("version"), cambios))


def entrega_anular(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.anular_entrega(h.conexion(), m.group("id"), datos.get("version"), datos.get("motivo")))


def entrega_tramitacion(h, m, cuerpo):
    return 200, _ok(negocio.tramitacion_entrega(h.conexion(), m.group("id")))


def entrega_layout_leer(h, m, cuerpo):
    """Catálogo de columnas, vistas guardadas (compartidas) y, si viene `campos`, una vista previa del export."""
    con = h.conexion()
    negocio.obtener_entrega(con, m.group("id"))  # 404 si no existe
    datos = {"catalogo": exportes.catalogo_campos_entrega(),
             "layouts": db.leer_parametros(con).get("layouts_entrega") or []}
    campos = _consulta(h).get("campos")
    if campos:
        _, encabezados, filas, moneda = exportes.exportar(con, "entrega-campos", {"id": m.group("id"), "campos": campos})
        datos["vista_previa"] = {"encabezados": encabezados,
                                 "filas": exportes.filas_como_texto(encabezados, filas[:12], moneda)}
    return 200, _ok(datos)


def layouts_entrega_guardar(h, m, cuerpo):
    """Guarda la lista completa de vistas (parámetro compartido `layouts_entrega`)."""
    con = h.conexion()
    layouts = exportes.validar_layouts_entrega(leer_json(h, cuerpo).get("layouts"))
    version = db.versiones_parametros(con).get("layouts_entrega")
    if version is None:
        raise ErrorHTTP(404, "no_encontrado", "No existe el parámetro de vistas.")
    db.guardar_parametro(con, "layouts_entrega", layouts, version)
    return 200, _ok({"layouts": layouts})


def entrega_numeracion_csv(h, m, cuerpo):
    con = h.conexion()
    entrega = negocio.obtener_entrega(con, m.group("id"))
    contenido = exportes.a_csv(exportes.ENCABEZADOS_NUMERACION, exportes.filas_numeracion(con, entrega["id"]))
    return 200, Archivo(contenido, TIPO_CSV, exportes.nombre_csv_numeracion(entrega))


def exporte(h, m, cuerpo):
    try:
        contenido, tipo, nombre, en_linea = exportes.generar(h.conexion(), m.group("nombre"), m.group("formato"), _consulta(h))
    except exportes.ExporteDesconocido as error:
        raise ErrorHTTP(404, "no_encontrado", str(error)) from None
    return 200, Archivo(contenido, tipo, nombre, en_linea)


def centralizadas(h, m, cuerpo):
    q = _consulta(h)
    return 200, _ok(negocio.centralizadas_por_periodo(h.conexion(), q.get("anio") or "", _efector_filtro(q.get("efector"))))


def centralizadas_tablero(h, m, cuerpo):
    q = _consulta(h)
    return 200, _ok(negocio.tablero_centralizadas(h.conexion(), q.get("anio") or "", _efector_filtro(q.get("efector"))))


def expediente_nota_central(h, m, cuerpo):
    return 200, _ok(negocio.nota_central_del_expediente(h.conexion(), m.group("id")))


def expediente_centralizada(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_centralizada(h.conexion(), m.group("id"), datos.get("version"), datos.get("centralizada")))


def correctivos_informe_mensual(h, m, cuerpo):
    return 200, _ok(negocio.informe_mensual_correctivos(h.conexion(), _consulta(h).get("mes") or ""))


def ayuda(h, m, cuerpo):
    """El instructivo (docs/INSTRUCTIVO.md) tal cual, para la pantalla Ayuda."""
    try:
        markdown = (config.RAIZ / "docs" / "INSTRUCTIVO.md").read_bytes().decode("utf-8")
    except OSError:
        raise ErrorHTTP(404, "no_encontrado", "No se encontró el instructivo (docs/INSTRUCTIVO.md).") from None
    return 200, _ok({"markdown": markdown})


def texto_servicio_casph(h, m, cuerpo):
    return 200, _ok(negocio.texto_servicio_casph(leer_json(h, cuerpo)))


def expediente_eventual(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_eventual(h.conexion(), m.group("id"), datos.get("version"), datos.get("eventual")))


def expediente_correctivo(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_correctivo(h.conexion(), m.group("id"), datos.get("version"), datos.get("correctivo")))


def expediente_estado(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.cambiar_estado(
        h.conexion(), m.group("id"), datos.get("version"), datos.get("estado"),
        datos.get("motivo", ""), datos.get("fecha_seguimiento"),
    ))


def expediente_reanudar(h, m, cuerpo):
    return 200, _ok(negocio.reanudar_expediente(h.conexion(), m.group("id"), leer_json(h, cuerpo).get("version")))


def abrir_en_explorador(ruta):
    """Abre la carpeta en el explorador de archivos de esta PC (el programa corre en la PC de la usuaria)."""
    if hasattr(os, "startfile"):
        os.startfile(ruta)  # Windows
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", ruta])


def expediente_carpeta(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_carpeta(h.conexion(), m.group("id"), datos.get("version"), datos.get("carpeta")))


def expediente_carpeta_pdfs(h, m, cuerpo):
    return 200, _ok({"archivos": negocio.pdfs_de_carpeta(h.conexion(), m.group("id"), h.server.carpetas_permitidas)})


def expediente_carpeta_abrir(h, m, cuerpo):
    ruta = negocio.carpeta_para_abrir(h.conexion(), m.group("id"))
    try:
        abrir_en_explorador(ruta)
    except OSError as error:
        raise negocio.ErrorNegocio("No se pudo abrir la carpeta %s: %s" % (ruta, error.strerror or error)) from None
    return 200, _ok({"carpeta": ruta})


def centralizadas_comunes(h, m, cuerpo):
    return 200, _ok(negocio.comunes_de_centralizadas(h.conexion(), _efector_filtro(_consulta(h).get("efector"))))


def centralizadas_comunes_convertir(h, m, cuerpo):
    return 200, _ok(negocio.convertir_comunes_de_centralizadas(h.conexion(), _efector_filtro(_consulta(h).get("efector"))))


def expediente_a_centralizada(h, m, cuerpo):
    return 200, _ok(negocio.convertir_a_centralizada(h.conexion(), m.group("id"), leer_json(h, cuerpo).get("version")))


def expediente_tramite_textos(h, m, cuerpo):
    return 200, _ok(negocio.textos_del_tramite(h.conexion(), m.group("id")))


def expediente_tramite(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    valores = {c: v for c, v in datos.items() if c not in ("version", "accion")}
    return 200, _ok(negocio.tramitar(h.conexion(), m.group("id"), datos.get("version"), datos.get("accion"), valores))


def expediente_gde(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_gde(h.conexion(), m.group("id"), datos.get("version"), datos.get("gde")))


def expediente_consumo_manual(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.guardar_consumo_manual(h.conexion(), m.group("id"), datos.get("version"), datos.get("cantidades")))


def comprobantes_analizar(h, m, cuerpo):
    texto = leer_json(h, cuerpo).get("texto")
    if not isinstance(texto, str) or not texto.strip():
        raise validacion("Pegá el texto de la factura cargada en el SII.")
    return 200, _ok(comprobantes.analizar_texto_sii(texto))


def _texto_pdf_de_pedido(h, cuerpo, que):
    """(nombre, texto) del PDF subido en `archivo` (o del texto pegado en `texto`)."""
    campos, archivos = leer_multipart(h, cuerpo)
    if campos.get("archivo_carpeta") and campos.get("expediente"):
        # Un PDF de la carpeta de la documentación del expediente (se lee en esta PC, sin subirlo).
        nombre = campos["archivo_carpeta"]
        contenido = negocio.pdf_de_carpeta(h.conexion(), campos["expediente"], nombre, h.server.carpetas_permitidas)
        try:
            return nombre, pdf_texto.texto_de_pdf(contenido)
        except pdf_texto.PdfError as error:
            raise ErrorHTTP(422, "negocio", str(error)) from None
    if archivos.get("archivo") and archivos["archivo"][1]:
        nombre, contenido = archivos["archivo"]
        try:
            return nombre, pdf_texto.texto_de_pdf(contenido)
        except pdf_texto.PdfError as error:
            raise ErrorHTTP(422, "negocio", str(error)) from None
    texto = (campos.get("texto") or "").strip()
    if not texto:
        raise validacion("Elegí el PDF %s." % que)
    return "", texto


def factura_pdf_leer(h, m, cuerpo):
    """PDF de la factura → datos para el paso 3 (no guarda nada)."""
    nombre, texto = _texto_pdf_de_pedido(h, cuerpo, "de la factura")
    destino = db.leer_parametros(h.conexion()).get("destinatario_factura") or {}
    leido = factura_pdf.leer_factura(texto, destino.get("nombre") or "INSSJP", destino.get("domicilio") or "PERU 169")
    if not any(leido.get(c) for c in ("numero", "cae", "centavos")):
        raise ErrorHTTP(422, "negocio", "No se encontraron datos de una factura en el PDF (¿es un escaneo?).")
    return 200, _ok({"leido": leido, "archivo": nombre})


def sii_pdf_leer(h, m, cuerpo):
    """PDF de la carga en el SII → datos del SII (no guarda nada)."""
    nombre, texto = _texto_pdf_de_pedido(h, cuerpo, "de la carga en el SII")
    sii = comprobantes.analizar_texto_sii(texto)
    if not sii.get("cae") and not sii.get("nro_comprobante"):
        raise ErrorHTTP(422, "negocio", "El PDF no parece la carga de la factura en el SII (no tiene CAE ni N° de comprobante).")
    return 200, _ok({"sii": sii, "archivo": nombre})


def comprobantes_revisar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.revisar_comprobantes(h.conexion(), m.group("id"), datos.get("factura"), datos.get("sii"),
                                                 datos.get("cuit_emisor")))


def remitos_pegar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.pegar_remitos(
        h.conexion(), m.group("id"), datos.get("version"), datos.get("texto"), datos.get("es_equipo_comodato", False),
        datos.get("remitos"),
    ))


def anotaciones_listar(h, m, cuerpo):
    return 200, _ok(negocio.listar_anotaciones(h.conexion(), m.group("id")))


def anotacion_crear(h, m, cuerpo):
    return 200, _ok(negocio.crear_anotacion(h.conexion(), m.group("id"), leer_json(h, cuerpo)))


def anotacion_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.editar_anotacion(h.conexion(), m.group("id"), datos.get("version"), datos.get("cambios")))


def anotacion_anular(h, m, cuerpo):
    return 200, _ok(negocio.anular_anotacion(h.conexion(), m.group("id"), leer_json(h, cuerpo).get("version")))


def expediente_quitar_factura(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.quitar_factura(h.conexion(), m.group("id"), datos.get("version"), bool(datos.get("con_sii"))))


def expediente_anular(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.anular_expediente(h.conexion(), m.group("id"), datos.get("version"), datos.get("motivo")))


def renglon_editar(h, m, cuerpo):
    datos = leer_json(h, cuerpo)
    return 200, _ok(negocio.actualizar_renglon(
        h.conexion(), m.group("numero"), int(m.group("pos")), datos.get("version"), datos.get("cambios"),
    ))


RUTAS = [
    ("GET", re.compile(r"/api/salud"), salud),
    ("GET", re.compile(r"/api/sesion"), sesion_leer),
    ("POST", re.compile(r"/api/sesion/ingresar"), sesion_ingresar),
    ("POST", re.compile(r"/api/sesion/salir"), sesion_salir),
    ("POST", re.compile(r"/api/sesion/clave"), sesion_clave),
    ("GET", re.compile(r"/api/usuarios"), usuarios_listar),
    ("POST", re.compile(r"/api/usuarios"), usuario_crear),
    ("PUT", re.compile(r"/api/usuarios/(?P<id>\d+)"), usuario_editar),
    ("POST", re.compile(r"/api/usuarios/(?P<id>\d+)/blanquear"), usuario_blanquear),
    ("POST", re.compile(r"/api/usuarios/(?P<id>\d+)/desbloquear"), usuario_desbloquear),
    ("GET", re.compile(r"/api/accesos"), accesos),
    ("GET", re.compile(r"/api/base/estado"), base_estado),
    ("POST", re.compile(r"/api/base/restaurar"), base_restaurar),
    ("POST", re.compile(r"/api/base/backup"), base_backup),
    ("GET", re.compile(r"/api/config-local"), config_local_leer),
    ("PUT", re.compile(r"/api/config-local"), config_local_guardar),
    ("POST", re.compile(r"/api/apagar"), apagar),
    ("GET", re.compile(r"/api/pendientes"), pendientes),
    ("GET", re.compile(r"/api/ayuda"), ayuda),
    ("POST", re.compile(r"/api/textos/servicio-casph"), texto_servicio_casph),
    ("GET", re.compile(r"/api/parametros"), parametros_leer),
    ("PUT", re.compile(r"/api/parametros"), parametros_guardar),
    ("POST", re.compile(r"/api/importar/vista-previa"), importar_vista_previa),
    ("POST", re.compile(r"/api/importar/confirmar"), importar_confirmar),
    ("GET", re.compile(r"/api/importaciones"), importaciones),
    ("POST", re.compile(r"/api/importar/seguimiento/vista-previa"), migracion_vista_previa),
    ("POST", re.compile(r"/api/importar/seguimiento/confirmar"), migracion_confirmar),
    ("POST", re.compile(r"/api/importar/centralizadas/vista-previa"), centralizadas_vista_previa),
    ("POST", re.compile(r"/api/importar/centralizadas/confirmar"), centralizadas_confirmar),
    ("GET", re.compile(r"/api/oc"), oc_listar),
    ("POST", re.compile(r"/api/oc"), oc_crear),
    ("GET", re.compile(r"/api/oc/(?P<numero>\d+)"), oc_ficha),
    ("PUT", re.compile(r"/api/oc/(?P<numero>\d+)"), oc_editar),
    ("PUT", re.compile(r"/api/oc/(?P<numero>\d+)/area"), oc_area),
    ("GET", re.compile(r"/api/oc/(?P<numero>\d+)/consumo"), oc_consumo),
    ("POST", re.compile(r"/api/oc/(?P<numero>\d+)/renglones"), renglon_agregar),
    ("PUT", re.compile(r"/api/oc/(?P<numero>\d+)/renglones/(?P<pos>\d+)/subrenglones"), renglon_subrenglones),
    ("PUT", re.compile(r"/api/oc/(?P<numero>\d+)/renglones/(?P<pos>\d+)/efectores"), renglon_por_efector),
    ("POST", re.compile(r"/api/oc/pdf"), oc_nueva_leer),
    ("GET", re.compile(r"/api/correo/estado"), correo_estado),
    ("PUT", re.compile(r"/api/correo/config"), correo_config),
    ("POST", re.compile(r"/api/correo/revisar"), correo_revisar),
    ("GET", re.compile(r"/api/correo/oc"), correo_oc_listar),
    ("GET", re.compile(r"/api/correo/mails"), correo_mails_buscar),
    ("GET", re.compile(r"/api/correo/mails/(?P<uid>\d+)"), correo_mail_leer),
    ("POST", re.compile(r"/api/correo/adjuntos/(?P<id>\d+)/estado"), correo_adjunto_estado),
    ("GET", re.compile(r"/api/correo/adjuntos/(?P<id>\d+)/pdf"), correo_adjunto_pdf),
    ("POST", re.compile(r"/api/oc/desde-pdf"), oc_nueva_crear),
    ("POST", re.compile(r"/api/oc/(?P<numero>\d+)/pdf"), oc_pdf_leer),
    ("GET", re.compile(r"/api/tablas/(?P<nombre>[a-z]+)"), tabla_ver),
    ("POST", re.compile(r"/api/tablas/exportar\.xlsx"), tabla_exportar),
    ("POST", re.compile(r"/api/oc/(?P<numero>\d+)/pdf/aplicar"), oc_pdf_aplicar),
    ("PUT", re.compile(r"/api/oc/(?P<numero>\d+)/renglones/(?P<pos>\d+)"), renglon_editar),
    ("GET", re.compile(r"/api/inicio/alertas"), inicio_alertas),
    ("GET", re.compile(r"/api/calendario"), calendario),
    ("GET", re.compile(r"/api/expedientes"), expedientes_listar),
    ("POST", re.compile(r"/api/expedientes"), expediente_crear),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)"), expediente_obtener),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)"), expediente_editar),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/anular"), expediente_anular),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/remitos/pegar"), remitos_pegar),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/comprobantes/revisar"), comprobantes_revisar),
    ("POST", re.compile(r"/api/comprobantes/factura-pdf"), factura_pdf_leer),
    ("POST", re.compile(r"/api/comprobantes/sii-pdf"), sii_pdf_leer),
    ("POST", re.compile(r"/api/comprobantes/analizar"), comprobantes_analizar),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/controles"), expediente_controles),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/notas"), expediente_nota),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/textos"), expediente_textos),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/estado"), expediente_estado),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/reanudar"), expediente_reanudar),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/gde"), expediente_gde),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/tramite"), expediente_tramite),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/tramite"), expediente_tramite_textos),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/a-centralizada"), expediente_a_centralizada),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/factura/quitar"), expediente_quitar_factura),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/anotaciones"), anotaciones_listar),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/anotaciones"), anotacion_crear),
    ("PUT", re.compile(r"/api/anotaciones/(?P<id>\d+)"), anotacion_editar),
    ("POST", re.compile(r"/api/anotaciones/(?P<id>\d+)/anular"), anotacion_anular),
    ("GET", re.compile(r"/api/centralizadas/comunes"), centralizadas_comunes),
    ("POST", re.compile(r"/api/centralizadas/comunes/convertir"), centralizadas_comunes_convertir),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/carpeta"), expediente_carpeta),
    ("POST", re.compile(r"/api/expedientes/(?P<id>\d+)/carpeta/abrir"), expediente_carpeta_abrir),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/carpeta/pdfs"), expediente_carpeta_pdfs),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/consumo-manual"), expediente_consumo_manual),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/centralizada"), expediente_centralizada),
    ("GET", re.compile(r"/api/centralizadas/tablero"), centralizadas_tablero),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/nota-central"), expediente_nota_central),
    ("GET", re.compile(r"/api/centralizadas"), centralizadas),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/correctivo"), expediente_correctivo),
    ("PUT", re.compile(r"/api/expedientes/(?P<id>\d+)/eventual"), expediente_eventual),
    ("GET", re.compile(r"/api/correctivos/informe-mensual"), correctivos_informe_mensual),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/cv\.docx"), expediente_cv_docx),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/cv/verificar"), expediente_cv_verificar),
    ("GET", re.compile(r"/api/exportes/(?P<nombre>[a-z0-9-]+)\.(?P<formato>[a-z]+)"), exporte),
    ("GET", re.compile(r"/api/entregas"), entregas_listar),
    ("POST", re.compile(r"/api/entregas"), entrega_crear),
    ("GET", re.compile(r"/api/entregas/(?P<id>\d+)"), entrega_obtener),
    ("POST", re.compile(r"/api/entregas/(?P<id>\d+)/asignar"), entrega_asignar),
    ("POST", re.compile(r"/api/entregas/(?P<id>\d+)/quitar"), entrega_quitar),
    ("POST", re.compile(r"/api/entregas/(?P<id>\d+)/enviar"), entrega_enviar),
    ("POST", re.compile(r"/api/entregas/(?P<id>\d+)/deshacer-envio"), entrega_deshacer_envio),
    ("GET", re.compile(r"/api/clave-especial"), clave_especial_ver),
    ("PUT", re.compile(r"/api/clave-especial"), clave_especial_guardar),
    ("POST", re.compile(r"/api/entregas/(?P<id>\d+)/anular"), entrega_anular),
    ("GET", re.compile(r"/api/comunicaciones"), comunicaciones_listar),
    ("POST", re.compile(r"/api/comunicaciones"), comunicacion_crear),
    ("POST", re.compile(r"/api/comunicaciones/(?P<id>\d+)/resolver"), comunicacion_resolver),
    ("POST", re.compile(r"/api/comunicaciones/(?P<id>\d+)/anular"), comunicacion_anular),
    ("PUT", re.compile(r"/api/comunicaciones/(?P<id>\d+)"), comunicacion_editar),
    ("POST", re.compile(r"/api/comunicaciones/(?P<id>\d+)/actualizaciones"), actualizacion_agregar),
    ("POST", re.compile(r"/api/comunicaciones/(?P<id>\d+)/mails"), comunicacion_vincular_mail),
    ("POST", re.compile(r"/api/comunicaciones/mails/(?P<id>\d+)/desvincular"), comunicacion_desvincular_mail),
    ("PUT", re.compile(r"/api/comunicaciones/actualizaciones/(?P<id>\d+)"), actualizacion_editar),
    ("POST", re.compile(r"/api/comunicaciones/actualizaciones/(?P<id>\d+)/anular"), actualizacion_anular),
    ("GET", re.compile(r"/api/proveedores"), proveedores_listar),
    ("GET", re.compile(r"/api/proveedores/(?P<sap>\w+)"), proveedor_ficha),
    ("PUT", re.compile(r"/api/proveedores/(?P<sap>\w+)"), proveedor_editar),
    ("POST", re.compile(r"/api/proveedores/(?P<sap>\w+)/contactos"), contacto_crear),
    ("PUT", re.compile(r"/api/contactos/(?P<id>\d+)"), contacto_editar),
    ("GET", re.compile(r"/api/entregas/(?P<id>\d+)/tramitacion"), entrega_tramitacion),
    ("GET", re.compile(r"/api/entregas/(?P<id>\d+)/layout"), entrega_layout_leer),
    ("PUT", re.compile(r"/api/layouts/entrega"), layouts_entrega_guardar),
    ("GET", re.compile(r"/api/entregas/(?P<id>\d+)/numeracion\.csv"), entrega_numeracion_csv),
    ("GET", re.compile(r"/api/expedientes/(?P<id>\d+)/autorizacion\.docx"), expediente_autorizacion_docx),
]


# --- Manejador -------------------------------------------------------------

# Rutas que se pueden pedir sin sesión en el modo servidor.
PUBLICAS = {("GET", "/api/salud"), ("GET", "/api/sesion"), ("POST", "/api/sesion/ingresar")}


def _leer_cookie(cabecera, nombre):
    for parte in (cabecera or "").split(";"):
        clave, _, valor = parte.strip().partition("=")
        if clave == nombre:
            return valor.strip()
    return None


class Manejador(http.server.BaseHTTPRequestHandler):
    timeout = 60  # un cliente que no termina de mandar el pedido no retiene el hilo para siempre
    usuario = None
    token = None
    ip = ""
    _cookies = None

    def setup(self):
        super().setup()
        if isinstance(self.connection, ssl.SSLSocket):
            self.connection.do_handshake()  # en el hilo del pedido, no en el que acepta conexiones

    def log_message(self, formato, *args):
        # Con pythonw no hay consola. En el servidor queda un registro de pedidos (quién, desde dónde, qué y resultado).
        registro = getattr(self.server, "registro", None)
        if registro is not None:
            quien = self.usuario["nombre_usuario"] if self.usuario else "-"
            registro.info("%s %s %s", self.client_address[0], quien, formato % args)

    def _origen_valido(self, metodo):
        """Contra pedidos cruzados (CSRF): un POST/PUT tiene que venir de una página del mismo programa.
        En el servidor el Origin (o Referer) es obligatorio; en la PC, si viene, tiene que coincidir."""
        if metodo not in ("POST", "PUT"):
            return True
        origen = self.headers.get("Origin") or self.headers.get("Referer")
        if not origen:
            return self.server.modo == "local"
        partes = urlsplit(origen)
        esquema = "https" if self.server.tls else "http"
        return partes.scheme == esquema and partes.netloc == (self.headers.get("Host") or "")

    def _autorizar(self, metodo, ruta):
        """Modo servidor: identifica la sesión y controla el permiso del rol. Devuelve (estado, dic) si se rechaza."""
        self.token = _leer_cookie(self.headers.get("Cookie"), auth.NOMBRE_COOKIE)
        sesion = auth.SESIONES.buscar(self.token)
        if sesion is not None:
            self.usuario = auth.usuario_vigente(self.conexion(), sesion["usuario_id"])
            if self.usuario is None:
                auth.SESIONES.cerrar(self.token)
        if (metodo, ruta) in PUBLICAS:
            return None
        if self.usuario is None:
            return 401, _error("sin_sesion", "Tu sesión terminó. Ingresá de nuevo con tu usuario y contraseña.")
        if (metodo, ruta) in auth.RUTAS_DE_SESION:
            return None  # cambiar la propia contraseña o salir: cualquier rol, también «Solo consulta»
        if self.usuario["debe_cambiar_clave"]:
            return 403, _error("cambiar_clave", "Antes de seguir, cambiá la contraseña provisoria.")
        if (metodo, ruta) in NO_EN_SERVIDOR:
            return 403, _error("sin_permiso", NO_EN_SERVIDOR[(metodo, ruta)])
        if metodo == "POST" and _ABRIR_CARPETA.fullmatch(ruta):
            return 422, _error("negocio", "En el servidor no se abre la carpeta: copiá la ruta y abrila en tu PC.")
        if not auth.puede(self.usuario["rol"], metodo, ruta):
            return 403, _error("sin_permiso", "Tu usuario (%s) no tiene permiso para esto." % self.usuario["rol_nombre"])
        return None

    def _largo(self):
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            raise validacion("Content-Length inválido.") from None

    def _descartar_cuerpo(self, largo):
        """Consume el cuerpo sin guardarlo, para que el cliente reciba la respuesta de error."""
        restante = largo
        while restante > 0:
            leido = self.rfile.read(min(_TAMANO_DESCARTE, restante))
            if not leido:
                break
            restante -= len(leido)

    def _leer_cuerpo(self):
        largo = self._largo()
        maximo_mb = self.server.cfg.get("tamano_maximo_subida_mb", 25)
        if largo > maximo_mb * 1024 * 1024:
            self._descartar_cuerpo(largo)
            raise ErrorHTTP(413, "demasiado_grande", "El archivo supera el máximo de %s MB." % ("%g" % maximo_mb))
        return self.rfile.read(largo) if largo > 0 else b""

    def conexion(self):
        """Conexión propia de este pedido; se abre al primer uso y se cierra al responder."""
        if self._con is None:
            self._con = db.conectar(config.ruta(self.server.cfg, "base_datos"))
        return self._con

    def _estatico(self, ruta):
        self._cookies = None
        nombre, tipo = ESTATICOS[ruta]
        try:
            contenido = (WEB / nombre).read_bytes()
        except OSError:
            responder_json(self, 404, _error("no_encontrado", "Ruta no encontrada: %s" % ruta))
            return
        responder(self, 200, contenido, tipo)

    def _despachar(self, metodo):
        ruta = urlsplit(self.path).path
        if metodo == "GET" and ruta in ESTATICOS:
            self._estatico(ruta)
            return
        self._con = None
        self._cookies = None
        self.usuario = None
        self.token = None
        self.ip = self.client_address[0] if self.client_address else ""
        db.fijar_autor(None, None)
        try:
            if not self._origen_valido(metodo):
                self.close_connection = True
                raise ErrorHTTP(403, "origen", "Pedido rechazado: no viene de una página de este programa.")
            if self.server.modo == "servidor":
                rechazo = self._autorizar(metodo, ruta)
                if rechazo is not None:
                    self.close_connection = metodo in ("POST", "PUT")  # el cuerpo no se lee: se corta la conexión
                    raise ErrorHTTP(rechazo[0], rechazo[1]["error"]["codigo"], rechazo[1]["error"]["mensaje"])
                if self.usuario is not None:
                    db.fijar_autor(self.usuario["nombre_usuario"], self.ip)
            cuerpo = self._leer_cuerpo() if metodo in ("POST", "PUT") else b""
            for metodo_ruta, patron, funcion in RUTAS:
                if metodo_ruta != metodo:
                    continue
                m = patron.fullmatch(ruta)
                if m is not None:
                    estado, dic = funcion(self, m, cuerpo)
                    break
            else:
                estado, dic = 404, _error("no_encontrado", "Ruta no encontrada: %s" % ruta)
        except ErrorHTTP as error:
            estado, dic = error.estado, _error(error.codigo, error.mensaje)
        except db.ConflictoVersion as error:
            estado, dic = 409, _error("conflicto_version", str(error))
        except (importar.ErrorImportacion, xlsx.XlsxError, negocio.ErrorValidacion) as error:
            estado, dic = 400, _error("validacion", str(error))
        except negocio.NoEncontrado as error:
            estado, dic = 404, _error("no_encontrado", str(error))
        except (negocio.ErrorNegocio, textos.TextoIncompleto, docx_gen.ErrorPlantilla) as error:
            estado, dic = 422, _error("negocio", str(error))
        except auth.ErrorUsuario as error:
            estado, dic = 422, _error("negocio", str(error))
        except Exception as error:  # noqa: BLE001 — cualquier falla imprevista es un 500
            estado, dic = 500, _error("interno", "Error interno: %s" % type(error).__name__)
        finally:
            db.fijar_autor(None, None)
            if self._con is not None:
                self._con.close()
                self._con = None
        if isinstance(dic, Archivo):
            responder_archivo(self, dic)
        else:
            responder_json(self, estado, dic)

    def do_GET(self):
        self._despachar("GET")

    def do_POST(self):
        self._despachar("POST")

    def do_PUT(self):
        self._despachar("PUT")


class _Servidor(http.server.ThreadingHTTPServer):
    # En Windows SO_REUSEADDR permite "robar" un puerto ocupado por otro programa: no se usa ahí.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    contexto_tls = None
    redes = None

    def get_request(self):
        conexion, direccion = super().get_request()
        if self.contexto_tls is not None:
            # El saludo TLS se hace después, en el hilo del pedido (Manejador.setup): uno lento no frena a los demás.
            conexion = self.contexto_tls.wrap_socket(conexion, server_side=True, do_handshake_on_connect=False)
        return conexion, direccion

    def verify_request(self, request, client_address):
        """Modo servidor: solo atiende a las PC de las redes permitidas (por defecto, la red interna)."""
        if self.redes is None:
            return True
        try:
            ip = ipaddress.ip_address(client_address[0])
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return any(ip in red for red in self.redes)

    def handle_error(self, request, client_address):
        # Saludos TLS fallidos, conexiones cortadas, etc.: quedan en el registro, sin volcar nada en pantalla.
        registro = getattr(self, "registro", None)
        if registro is not None:
            registro.warning("%s error de conexión: %s", client_address[0], sys.exc_info()[1])


def contexto_tls(certificado, clave_privada):
    """HTTPS con TLS 1.2 o más nuevo y el certificado del servidor."""
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.load_cert_chain(certfile=str(certificado), keyfile=str(clave_privada))
    return contexto


def _registro_de_pedidos(carpeta, dias):
    carpeta.mkdir(parents=True, exist_ok=True)
    registro = logging.getLogger("gestor.pedidos.%s" % id(carpeta))
    registro.setLevel(logging.INFO)
    registro.propagate = False
    manejador = logging.handlers.TimedRotatingFileHandler(str(carpeta / "pedidos.log"), when="midnight",
                                                          backupCount=int(dias), encoding="utf-8")
    manejador.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    registro.addHandler(manejador)
    return registro


def crear_servidor(puerto, cfg, servidor=None, tls=None):
    """Crea el servidor con la config en httpd.cfg.

    Modo local (servidor=None): enlazado a 127.0.0.1:puerto (0 = el sistema elige), sin usuarios.
    Modo servidor (servidor = config.cargar_servidor(cfg)): en servidor["host"], para la red interna, con usuarios,
    permisos y, con `tls` (contexto_tls), HTTPS. app.py nunca lo arranca sin HTTPS.
    """
    host = servidor.get("host", "0.0.0.0") if servidor is not None else "127.0.0.1"
    httpd = _Servidor((host, puerto), Manejador)
    httpd.daemon_threads = True
    httpd.cfg = cfg
    httpd.modo = "servidor" if servidor is not None else "local"
    httpd.tls = tls is not None
    httpd.contexto_tls = tls
    httpd.carpetas_permitidas = None
    httpd.registro = None
    if servidor is not None:
        httpd.redes = [ipaddress.ip_network(red, strict=False) for red in servidor.get("redes_permitidas") or []]
        httpd.carpetas_permitidas = [str(c) for c in servidor.get("carpetas_permitidas") or []]
        if servidor.get("carpeta_registros"):
            httpd.registro = _registro_de_pedidos(config.ruta_de(cfg, servidor["carpeta_registros"]),
                                                  servidor.get("registros_a_conservar_dias", 365))
    httpd.estado_db = "sin_base"
    httpd.integridad = False
    httpd.huella = huella_codigo()
    ruta_base = config.ruta(cfg, "base_datos")
    try:
        db.inicializar(ruta_base, dict(negocio.PARAMETROS_POR_DEFECTO, **cfg["parametros_iniciales"]))
        con = db.conectar(ruta_base)
        try:
            httpd.integridad = db.verificar_integridad(con)
            negocio.restaurar_centralizadas_del_pdf(con)
        finally:
            con.close()
        httpd.estado_db = "ok"
    except (sqlite3.Error, OSError, db.BaseNoDisponible):
        httpd.estado_db = "sin_base"
    return httpd


def programar_correo(cfg, espera=time.sleep):
    """Mientras el programa está abierto, revisa el correo cada `minutos` (si está configurado y con «revisar solo»).
    Un error queda anotado (se ve en Configuración y en la bandeja) y se reintenta en la vuelta siguiente."""
    def bucle():
        espera(20)  # deja arrancar el servidor primero
        while True:
            conf = correo.configuracion(cfg)
            if conf["activo"] and conf["revisar_solo"]:
                try:
                    correo.revisar(cfg, lambda: db.conectar(config.ruta(cfg, "base_datos")))
                except Exception:  # noqa: BLE001 — correo.ErrorCorreo queda anotado; otro error no corta el programa
                    pass
            espera(conf["minutos"] * 60)

    threading.Thread(target=bucle, name="correo", daemon=True).start()


def consultar_salud(puerto, timeout=0.5):
    """GET /api/salud en 127.0.0.1:puerto; devuelve el dict o None ante cualquier error."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/salud" % puerto, timeout=timeout) as resp:
            datos = json.loads(resp.read().decode("utf-8"))
        return datos if isinstance(datos, dict) else None
    except Exception:  # noqa: BLE001
        return None


def elegir_puerto(preferido, maximo):
    """Primer puerto del rango que ya tenga al gestor (True) o que esté libre (False)."""
    for puerto in range(preferido, maximo + 1):
        salud_actual = consultar_salud(puerto)
        if salud_actual is not None and salud_actual.get("app") == APP_ID:
            return puerto, True
        prueba = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            prueba.bind(("127.0.0.1", puerto))
        except OSError:
            continue
        finally:
            prueba.close()
        return puerto, False
    raise SinPuertoLibre("No hay ningún puerto libre entre %d y %d." % (preferido, maximo))
