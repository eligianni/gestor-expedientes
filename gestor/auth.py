"""Usuarios, contraseñas, sesiones y permisos del modo servidor.

En el modo local (programa abierto en la PC de la usuaria, en 127.0.0.1) no se usa nada de esto.
En el modo servidor (servidor.json al lado del config.json) toda la API pide una sesión iniciada.

- Contraseñas: PBKDF2-HMAC-SHA256 con sal aleatoria y muchas iteraciones; nunca se guardan ni se registran en claro.
- Sesiones: solo en la memoria del servidor (si se reinicia, hay que volver a ingresar). El navegador guarda un token
  aleatorio en una cookie HttpOnly + Secure + SameSite=Strict; acá se guarda solo su SHA-256.
- Bloqueo: 5 intentos fallidos seguidos bloquean el usuario 15 minutos; 20 fallidos desde una misma IP la frenan.
- Cada ingreso, salida, intento fallido y cambio de contraseña queda en la tabla `acceso`.
"""
import hashlib
import hmac
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

from gestor import db

ROLES = {
    "ADMIN": "Administradora",
    "CONTABLE": "Contable",
    "CONSULTA": "Solo consulta",
}

ITERACIONES = 600_000
LARGO_MINIMO_CLAVE = 12
MAX_FALLIDOS_USUARIO = 5
MAX_FALLIDOS_IP = 20
MINUTOS_BLOQUEO = 15
MINUTOS_INACTIVIDAD = 30
HORAS_MAXIMAS_SESION = 10
NOMBRE_COOKIE = "__Host-gestor_sesion"

_PATRON_USUARIO = re.compile(r"[a-z0-9][a-z0-9._-]{2,39}")


class ErrorAcceso(Exception):
    """No se pudo ingresar (usuario o contraseña incorrectos, bloqueado, etc.)."""


class ErrorUsuario(Exception):
    """Datos de usuario inválidos (mensaje para la usuaria)."""


# --- Contraseñas -------------------------------------------------------------

def hash_clave(clave, iteraciones=None):
    iteraciones = iteraciones or ITERACIONES
    sal = secrets.token_bytes(16)
    resumen = hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), sal, iteraciones)
    return "pbkdf2_sha256$%d$%s$%s" % (iteraciones, sal.hex(), resumen.hex())


def verificar_clave(clave, guardado):
    try:
        algoritmo, iteraciones, sal, resumen = guardado.split("$")
        if algoritmo != "pbkdf2_sha256":
            return False
        calculado = hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), bytes.fromhex(sal), int(iteraciones))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(calculado.hex(), resumen)


# Hash de una clave cualquiera: con un usuario inexistente se calcula igual, así la demora no delata qué usuarios existen.
_HASH_FALSO = None


def _hash_falso():
    global _HASH_FALSO
    if _HASH_FALSO is None or int(_HASH_FALSO.split("$")[1]) != ITERACIONES:
        _HASH_FALSO = hash_clave(secrets.token_urlsafe(16))
    return _HASH_FALSO


def validar_clave_nueva(clave, nombre_usuario=""):
    if not isinstance(clave, str) or len(clave) < LARGO_MINIMO_CLAVE:
        raise ErrorUsuario("La contraseña tiene que tener al menos %d caracteres." % LARGO_MINIMO_CLAVE)
    if len(clave) > 200:
        raise ErrorUsuario("La contraseña es demasiado larga.")
    if nombre_usuario and nombre_usuario.lower() in clave.lower():
        raise ErrorUsuario("La contraseña no puede contener el nombre de usuario.")
    if len(set(clave)) < 5:
        raise ErrorUsuario("La contraseña es demasiado repetitiva: mezclá letras, números y otros signos.")


def normalizar_usuario(nombre_usuario):
    nombre = (nombre_usuario or "").strip().lower() if isinstance(nombre_usuario, str) else ""
    if not _PATRON_USUARIO.fullmatch(nombre):
        raise ErrorUsuario("El usuario va en minúsculas, de 3 a 40 letras, números, punto, guion o guion bajo (sin espacios).")
    return nombre


def clave_temporal():
    """Contraseña provisoria para dar de alta o blanquear: 4 grupos de 4, fácil de dictar y de copiar."""
    alfabeto = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alfabeto) for _ in range(4)) for _ in range(4))


# --- Usuarios en la base -----------------------------------------------------

def _publico(fila):
    return {
        "id": fila["id"], "nombre_usuario": fila["nombre_usuario"], "nombre": fila["nombre"], "rol": fila["rol"],
        "rol_nombre": ROLES.get(fila["rol"], fila["rol"]), "activo": bool(fila["activo"]),
        "debe_cambiar_clave": bool(fila["debe_cambiar_clave"]), "creado": fila["creado"], "version": fila["version"],
    }


def _validar_rol(rol):
    if rol not in ROLES:
        raise ErrorUsuario("Rol desconocido: elegí Administradora, Contable o Solo consulta.")
    return rol


def hay_administradora(con):
    return con.execute("SELECT COUNT(*) FROM usuario WHERE rol = 'ADMIN' AND activo = 1").fetchone()[0] > 0


def listar_usuarios(con):
    filas = con.execute("SELECT * FROM usuario ORDER BY activo DESC, nombre_usuario").fetchall()
    usuarios = [_publico(f) for f in filas]
    for usuario in usuarios:
        usuario["ultimo_ingreso"] = _ultimo(con, usuario["nombre_usuario"], "INGRESO")
        usuario["bloqueado"] = _bloqueado_hasta(con, usuario["nombre_usuario"]) is not None
    return usuarios


def crear_usuario(con, nombre_usuario, nombre, rol, clave, debe_cambiar=True):
    nombre_usuario = normalizar_usuario(nombre_usuario)
    nombre = (nombre or "").strip()
    if not nombre or len(nombre) > 100:
        raise ErrorUsuario("Falta el nombre y apellido.")
    _validar_rol(rol)
    validar_clave_nueva(clave, nombre_usuario)
    with db.transaccion(con):
        if con.execute("SELECT 1 FROM usuario WHERE nombre_usuario = ?", (nombre_usuario,)).fetchone() is not None:
            raise ErrorUsuario("Ya existe el usuario %s." % nombre_usuario)
        id_usuario = db.insertar(con, "usuario", {
            "nombre_usuario": nombre_usuario, "nombre": nombre, "rol": rol, "clave_hash": hash_clave(clave),
            "activo": 1, "debe_cambiar_clave": 1 if debe_cambiar else 0, "creado": db.ahora_utc(),
        })
    return _publico(con.execute("SELECT * FROM usuario WHERE id = ?", (id_usuario,)).fetchone())


def _leer(con, id_usuario):
    fila = con.execute("SELECT * FROM usuario WHERE id = ?", (id_usuario,)).fetchone()
    if fila is None:
        raise ErrorUsuario("No existe el usuario %s." % id_usuario)
    return fila


def editar_usuario(con, id_usuario, version, cambios, quien_id=None):
    """Nombre, rol y activo (dar de baja / reactivar). No se borra nunca: se desactiva."""
    if not isinstance(version, int) or isinstance(version, bool):
        raise ErrorUsuario("Falta la versión del usuario.")
    with db.transaccion(con):
        actual = _leer(con, id_usuario)
        nuevos = {}
        if "nombre" in cambios:
            nombre = (cambios.get("nombre") or "").strip()
            if not nombre or len(nombre) > 100:
                raise ErrorUsuario("Falta el nombre y apellido.")
            nuevos["nombre"] = nombre
        if "rol" in cambios:
            nuevos["rol"] = _validar_rol(cambios.get("rol"))
        if "activo" in cambios:
            nuevos["activo"] = 1 if cambios.get("activo") else 0
        if quien_id is not None and int(id_usuario) == int(quien_id) and (
                nuevos.get("activo") == 0 or nuevos.get("rol", "ADMIN") != "ADMIN"):
            raise ErrorUsuario("No podés darte de baja ni sacarte el rol de administradora a vos misma.")
        if nuevos:
            db.actualizar_con_version(con, "usuario", {"id": actual["id"]}, version, nuevos)
        if actual["rol"] == "ADMIN" and not hay_administradora(con):
            raise ErrorUsuario("Tiene que quedar al menos una administradora activa.")
    if nuevos.get("activo") == 0 or "rol" in nuevos:
        SESIONES.cerrar_de_usuario(actual["id"])
    return _publico(_leer(con, id_usuario))


def blanquear_clave(con, id_usuario, version, ip=""):
    """Contraseña provisoria nueva (la usuaria la cambia al ingresar); también la desbloquea."""
    clave = clave_temporal()
    with db.transaccion(con):
        actual = _leer(con, id_usuario)
        db.actualizar_con_version(con, "usuario", {"id": actual["id"]}, version,
                                  {"clave_hash": hash_clave(clave), "debe_cambiar_clave": 1})
        db.registrar_acceso(con, actual["nombre_usuario"], ip, "DESBLOQUEO", "contraseña blanqueada")
    SESIONES.cerrar_de_usuario(actual["id"])
    return dict(_publico(_leer(con, id_usuario)), clave_temporal=clave)


def desbloquear(con, id_usuario, ip=""):
    with db.transaccion(con):
        actual = _leer(con, id_usuario)
        db.registrar_acceso(con, actual["nombre_usuario"], ip, "DESBLOQUEO", "")
    return _publico(actual)


def cambiar_clave(con, id_usuario, clave_actual, clave_nueva, ip=""):
    actual = _leer(con, id_usuario)
    if not verificar_clave(clave_actual or "", actual["clave_hash"]):
        raise ErrorUsuario("La contraseña actual no es correcta.")
    validar_clave_nueva(clave_nueva, actual["nombre_usuario"])
    if verificar_clave(clave_nueva, actual["clave_hash"]):
        raise ErrorUsuario("La contraseña nueva tiene que ser distinta de la actual.")
    with db.transaccion(con):
        db.actualizar_con_version(con, "usuario", {"id": actual["id"]}, actual["version"],
                                  {"clave_hash": hash_clave(clave_nueva), "debe_cambiar_clave": 0})
        db.registrar_acceso(con, actual["nombre_usuario"], ip, "CAMBIO_CLAVE", "")
    return _publico(_leer(con, id_usuario))


# --- Ingreso y bloqueo -------------------------------------------------------

def _hace(minutos):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutos)).isoformat(timespec="seconds")


def _ultimo(con, nombre_usuario, resultado):
    fila = con.execute("SELECT MAX(fecha) FROM acceso WHERE nombre_usuario = ? AND resultado = ?",
                       (nombre_usuario, resultado)).fetchone()
    return fila[0] if fila is not None else None


def _bloqueado_hasta(con, nombre_usuario):
    """Fecha ISO hasta la que el usuario está bloqueado, o None. Cuentan los fallidos de los últimos 15 minutos
    posteriores al último ingreso correcto o desbloqueo."""
    desde = max(filter(None, [_hace(MINUTOS_BLOQUEO), _ultimo(con, nombre_usuario, "INGRESO"),
                              _ultimo(con, nombre_usuario, "DESBLOQUEO")]))
    fallidos = [f[0] for f in con.execute(
        "SELECT fecha FROM acceso WHERE nombre_usuario = ? AND resultado = 'FALLIDO' AND fecha > ? ORDER BY fecha",
        (nombre_usuario, desde))]
    if len(fallidos) < MAX_FALLIDOS_USUARIO:
        return None
    ultimo = datetime.fromisoformat(fallidos[-1])
    return (ultimo + timedelta(minutes=MINUTOS_BLOQUEO)).isoformat(timespec="seconds")


def _ip_frenada(con, ip):
    if not ip:
        return False
    cantidad = con.execute("SELECT COUNT(*) FROM acceso WHERE ip = ? AND resultado = 'FALLIDO' AND fecha > ?",
                           (ip, _hace(MINUTOS_BLOQUEO))).fetchone()[0]
    return cantidad >= MAX_FALLIDOS_IP


MENSAJE_INCORRECTO = "Usuario o contraseña incorrectos."


def ingresar(con, nombre_usuario, clave, ip=""):
    """Verifica usuario y contraseña; devuelve (token, sesión). Cualquier falla → ErrorAcceso con un mensaje genérico."""
    nombre = (nombre_usuario or "").strip().lower() if isinstance(nombre_usuario, str) else ""
    clave = clave if isinstance(clave, str) else ""
    nombre = nombre[:40]
    if _ip_frenada(con, ip):
        with db.transaccion(con):
            db.registrar_acceso(con, nombre, ip, "BLOQUEADO", "demasiados intentos desde esta IP")
        raise ErrorAcceso("Demasiados intentos fallidos desde esta PC. Esperá %d minutos." % MINUTOS_BLOQUEO)
    fila = con.execute("SELECT * FROM usuario WHERE nombre_usuario = ?", (nombre,)).fetchone() if nombre else None
    if fila is not None and _bloqueado_hasta(con, nombre) is not None:
        with db.transaccion(con):
            db.registrar_acceso(con, nombre, ip, "BLOQUEADO", "")
        raise ErrorAcceso("El usuario está bloqueado por %d minutos por intentos fallidos (o pedile a una administradora "
                          "que lo desbloquee)." % MINUTOS_BLOQUEO)
    correcta = verificar_clave(clave, fila["clave_hash"] if fila is not None else _hash_falso())
    if fila is None or not correcta or not fila["activo"]:
        with db.transaccion(con):
            detalle = "" if fila is not None and fila["activo"] else ("usuario inexistente" if fila is None else "usuario dado de baja")
            db.registrar_acceso(con, nombre, ip, "FALLIDO", detalle)
        raise ErrorAcceso(MENSAJE_INCORRECTO)
    with db.transaccion(con):
        db.registrar_acceso(con, nombre, ip, "INGRESO", "")
    usuario = _publico(fila)
    token = SESIONES.crear(usuario, ip)
    return token, usuario


def registrar_salida(con, nombre_usuario, ip=""):
    with db.transaccion(con):
        db.registrar_acceso(con, nombre_usuario, ip, "SALIDA", "")


def usuario_vigente(con, id_usuario):
    """Usuario actualizado desde la base (rol o baja cambiados después de ingresar); None si ya no está activo."""
    fila = con.execute("SELECT * FROM usuario WHERE id = ?", (id_usuario,)).fetchone()
    if fila is None or not fila["activo"]:
        return None
    return _publico(fila)


def accesos_recientes(con, limite=200):
    filas = con.execute("SELECT fecha, nombre_usuario, ip, resultado, detalle FROM acceso ORDER BY id DESC LIMIT ?",
                        (int(limite),)).fetchall()
    return [dict(f) for f in filas]


# --- Permiso especial (deshacer el envío de una entrega) -----------------------

CLAVE_DESHACER_ENVIO = "deshacer_envio"
# En el registro de accesos, los intentos con la clave especial (modo local) van con este «usuario».
_ACCESO_CLAVE_ESPECIAL = "(clave especial)"
MENSAJE_CLAVE_ESPECIAL = "La contraseña no es correcta."


def hay_clave_especial(con, nombre=CLAVE_DESHACER_ENVIO):
    return con.execute("SELECT 1 FROM clave_especial WHERE nombre = ?", (nombre,)).fetchone() is not None


def guardar_clave_especial(con, nueva, actual=None, nombre=CLAVE_DESHACER_ENVIO, ip=""):
    """Define (o cambia, con la actual) la contraseña especial del modo local. Solo se guarda su resumen."""
    validar_clave_nueva(nueva)
    fila = con.execute("SELECT * FROM clave_especial WHERE nombre = ?", (nombre,)).fetchone()
    if fila is not None and actual is not False:
        _verificar_con_bloqueo(con, _ACCESO_CLAVE_ESPECIAL, actual, fila["clave_hash"], ip, "cambiar la clave especial")
    with db.transaccion(con):
        if fila is None:
            db.insertar(con, "clave_especial", {"nombre": nombre, "clave_hash": hash_clave(nueva), "actualizado": db.ahora_utc()})
        else:
            db.actualizar_con_version(con, "clave_especial", {"nombre": nombre}, fila["version"],
                                      {"clave_hash": hash_clave(nueva), "actualizado": db.ahora_utc()})
        db.registrar_acceso(con, _ACCESO_CLAVE_ESPECIAL, ip, "CAMBIO_CLAVE", nombre)


def _verificar_con_bloqueo(con, quien, clave, guardado, ip, para):
    """Verifica una contraseña contando los fallidos de `quien` (5 en 15 minutos bloquean)."""
    if _bloqueado_hasta(con, quien) is not None or _ip_frenada(con, ip):
        with db.transaccion(con):
            db.registrar_acceso(con, quien, ip, "BLOQUEADO", para)
        raise ErrorAcceso("Demasiados intentos fallidos. Esperá %d minutos." % MINUTOS_BLOQUEO)
    if not verificar_clave(clave if isinstance(clave, str) else "", guardado):
        with db.transaccion(con):
            db.registrar_acceso(con, quien, ip, "FALLIDO", para)
        raise ErrorAcceso(MENSAJE_CLAVE_ESPECIAL)


def confirmar_permiso_especial(con, usuario, clave, ip="", para="deshacer el envío de una entrega"):
    """Pide la contraseña antes de una acción delicada. En el servidor, la propia de la administradora (la ruta ya es
    solo de ADMIN); en el modo local, la clave especial definida en Configuración."""
    if usuario is not None:
        if usuario.get("rol") != "ADMIN":
            raise ErrorAcceso("Esto lo puede hacer solo una administradora.")
        fila = con.execute("SELECT clave_hash FROM usuario WHERE id = ?", (usuario["id"],)).fetchone()
        _verificar_con_bloqueo(con, usuario["nombre_usuario"], clave, fila["clave_hash"] if fila is not None else _hash_falso(),
                               ip, para)
        return
    fila = con.execute("SELECT clave_hash FROM clave_especial WHERE nombre = ?", (CLAVE_DESHACER_ENVIO,)).fetchone()
    if fila is None:
        raise ErrorAcceso("Primero definí la contraseña especial en Configuración.")
    _verificar_con_bloqueo(con, _ACCESO_CLAVE_ESPECIAL, clave, fila["clave_hash"], ip, para)


# --- Sesiones en memoria -----------------------------------------------------

def _resumen_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Sesiones:
    """Sesiones abiertas: {sha256(token): datos}. Solo en memoria y protegidas con un candado (un hilo por pedido)."""

    def __init__(self):
        self._candado = threading.Lock()
        self._sesiones = {}

    def crear(self, usuario, ip):
        token = secrets.token_urlsafe(32)
        ahora = datetime.now(timezone.utc)
        with self._candado:
            self._purgar(ahora)
            self._sesiones[_resumen_token(token)] = {
                "usuario_id": usuario["id"], "nombre_usuario": usuario["nombre_usuario"], "ip": ip,
                "creada": ahora, "ultima": ahora,
            }
        return token

    def _purgar(self, ahora):
        for clave in [c for c, s in self._sesiones.items() if self._vencida(s, ahora)]:
            del self._sesiones[clave]

    @staticmethod
    def _vencida(sesion, ahora):
        return (ahora - sesion["ultima"] > timedelta(minutes=MINUTOS_INACTIVIDAD)
                or ahora - sesion["creada"] > timedelta(hours=HORAS_MAXIMAS_SESION))

    def buscar(self, token):
        """Datos de la sesión del token (y renueva la inactividad), o None si no existe o venció."""
        if not token or len(token) > 100:
            return None
        clave = _resumen_token(token)
        ahora = datetime.now(timezone.utc)
        with self._candado:
            sesion = self._sesiones.get(clave)
            if sesion is None:
                return None
            if self._vencida(sesion, ahora):
                del self._sesiones[clave]
                return None
            sesion["ultima"] = ahora
            return dict(sesion)

    def cerrar(self, token):
        if token:
            with self._candado:
                self._sesiones.pop(_resumen_token(token), None)

    def cerrar_de_usuario(self, id_usuario):
        with self._candado:
            for clave in [c for c, s in self._sesiones.items() if s["usuario_id"] == int(id_usuario)]:
                del self._sesiones[clave]

    def cantidad(self):
        with self._candado:
            return len(self._sesiones)


SESIONES = Sesiones()


# --- Permisos ----------------------------------------------------------------

# Rutas que solo puede usar una administradora (además de todo lo demás).
_SOLO_ADMIN = [
    ("POST", re.compile(r"/api/base/restaurar")),
    ("PUT", re.compile(r"/api/parametros")),
    ("PUT", re.compile(r"/api/correo/config")),
    ("GET", re.compile(r"/api/config-local")),
    ("POST", re.compile(r"/api/importar/seguimiento/.*")),
    ("POST", re.compile(r"/api/importar/centralizadas/.*")),
    ("GET", re.compile(r"/api/usuarios.*")),
    ("POST", re.compile(r"/api/usuarios.*")),
    ("POST", re.compile(r"/api/entregas/\d+/deshacer-envio")),
    ("PUT", re.compile(r"/api/clave-especial")),
    ("PUT", re.compile(r"/api/usuarios.*")),
    ("GET", re.compile(r"/api/accesos")),
]

# Lo único que puede hacer «Solo consulta» además de leer (GET): exportar la tabla que está viendo.
_CONSULTA_ESCRIBE = [
    ("POST", re.compile(r"/api/tablas/exportar\.xlsx")),
]

# Lo que «Solo consulta» no lee aunque sea GET: buscar y leer los mails de la cuenta de Gmail conectada (no son datos
# del programa; se vinculan desde un usuario contable).
_CONSULTA_NO_LEE = [
    ("GET", re.compile(r"/api/correo/mails(/\d+)?")),
]

# Rutas de la propia sesión: cualquiera con sesión (también si todavía tiene que cambiar la contraseña).
RUTAS_DE_SESION = {("GET", "/api/sesion"), ("POST", "/api/sesion/salir"), ("POST", "/api/sesion/clave")}


def _coincide(lista, metodo, ruta):
    return any(m == metodo and patron.fullmatch(ruta) for m, patron in lista)


def puede(rol, metodo, ruta):
    if rol == "ADMIN":
        return True
    if _coincide(_SOLO_ADMIN, metodo, ruta):
        return False
    if rol == "CONTABLE":
        return True
    if rol == "CONSULTA":
        if _coincide(_CONSULTA_NO_LEE, metodo, ruta):
            return False
        return metodo == "GET" or _coincide(_CONSULTA_ESCRIBE, metodo, ruta)
    return False
