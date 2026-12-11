"""Configuración local: config.json de la raíz del proyecto o el archivo que indica GESTOR_CONFIG."""
import json
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """No se pudo leer el archivo de configuración."""


def ruta_config():
    """Ruta del config.json en uso: GESTOR_CONFIG si está definida y no vacía; si no, el de la raíz."""
    valor = os.environ.get("GESTOR_CONFIG")
    if valor:
        return Path(valor)
    return RAIZ / "config.json"


def cargar_config():
    """Lee el config.json en uso y agrega las claves internas _ruta y _dir."""
    ruta = ruta_config()
    if not ruta.is_file():
        raise ConfigError("No se encontró el archivo de configuración: %s" % ruta)
    with open(ruta, encoding="utf-8") as archivo:
        cfg = json.load(archivo)
    cfg["_ruta"] = str(ruta)
    cfg["_dir"] = str(ruta.parent)
    return cfg


def ruta(cfg, clave):
    """Ruta de cfg[clave]; si es relativa, se toma desde la carpeta del config.json."""
    valor = Path(cfg[clave])
    if valor.is_absolute():
        return valor
    return Path(cfg["_dir"]) / valor


def guardar_config(cfg):
    """Escribe la configuración en su archivo, sin las claves internas que empiezan con _."""
    destino = Path(cfg["_ruta"]) if cfg.get("_ruta") else ruta_config()
    limpio = {clave: valor for clave, valor in cfg.items() if not clave.startswith("_")}
    with open(destino, "w", encoding="utf-8") as archivo:
        json.dump(limpio, archivo, ensure_ascii=False, indent=2)
        archivo.write("\n")


def ruta_correo(cfg):
    """correo.json al lado del config.json en uso: datos del correo de esta PC (con la contraseña de aplicación).
    Va aparte porque config.json se versiona en git y esto no debe subirse nunca (está en .gitignore)."""
    return Path(cfg["_dir"]) / "correo.json" if cfg.get("_dir") else ruta_config().parent / "correo.json"


def cargar_correo(cfg):
    ruta = ruta_correo(cfg)
    if not ruta.is_file():
        return {}
    try:
        with open(ruta, encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except (OSError, ValueError):
        return {}
    return datos if isinstance(datos, dict) else {}


def guardar_correo(cfg, datos):
    with open(ruta_correo(cfg), "w", encoding="utf-8") as archivo:
        json.dump(datos, archivo, ensure_ascii=False, indent=2)
        archivo.write("\n")


# --- Modo servidor -----------------------------------------------------------------------------------------

REDES_PRIVADAS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"]

SERVIDOR_POR_DEFECTO = {
    "host": "0.0.0.0",
    "puerto": 8443,
    "certificado": "certificado/servidor.crt",
    "clave_privada": "certificado/servidor.key",
    "redes_permitidas": REDES_PRIVADAS,
    "carpetas_permitidas": [],
    "carpeta_registros": "datos/registros",
    "registros_a_conservar_dias": 365,
}


def ruta_servidor(cfg):
    """servidor.json al lado del config.json: si existe (con "modo": "servidor"), el programa corre como servidor
    para toda la red, con usuarios y HTTPS. Va aparte de config.json (que se versiona) y no se sube a git."""
    return Path(cfg["_dir"]) / "servidor.json" if cfg.get("_dir") else ruta_config().parent / "servidor.json"


def cargar_servidor(cfg):
    """Configuración del modo servidor, o None si esta instalación corre en modo local (una PC)."""
    ruta = ruta_servidor(cfg)
    if not ruta.is_file():
        return None
    try:
        with open(ruta, encoding="utf-8") as archivo:
            datos = json.load(archivo)
    except (OSError, ValueError) as error:
        raise ConfigError("No se pudo leer %s: %s" % (ruta, error)) from None
    if not isinstance(datos, dict) or datos.get("modo") != "servidor":
        return None
    conf = dict(SERVIDOR_POR_DEFECTO, **datos)
    conf["_ruta"] = str(ruta)
    return conf


def ruta_de(cfg, valor):
    """Ruta de un valor de configuración: si es relativa, desde la carpeta del config.json."""
    valor = Path(valor)
    return valor if valor.is_absolute() else Path(cfg["_dir"]) / valor
