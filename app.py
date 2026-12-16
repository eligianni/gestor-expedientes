"""Entry point del gestor de expedientes: python app.py [--no-browser] [--port N] [--check]
[--crear-usuario] [--clave-especial] [--crear-certificado NOMBRE_O_IP ...].

Con servidor.json al lado del config.json (y "modo": "servidor") arranca como servidor de la red interna, con HTTPS,
usuarios y permisos (ver docs/SERVIDOR.md)."""
import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from gestor import APP_ID, auth, config, db, negocio, server


def _check(cfg):
    httpd = server.crear_servidor(0, cfg)
    hilo = threading.Thread(target=httpd.serve_forever, daemon=True)
    hilo.start()
    try:
        salud = server.consultar_salud(httpd.server_address[1], timeout=10)
    finally:
        httpd.shutdown()
        httpd.server_close()
    print(json.dumps(salud))
    return 0 if salud is not None and salud.get("app") == APP_ID else 1


INTERVALO_BACKUP_DIARIO = 30 * 60  # segundos entre controles de la copia diaria


def _backup_diario(cfg):
    """Hace la copia del día si todavía no existe; un fallo no corta el programa (se reintenta en el próximo control)."""
    try:
        return db.backup_diario(
            config.ruta(cfg, "base_datos"),
            config.ruta(cfg, "carpeta_backups"),
            int(cfg.get("backups_diarios_a_conservar", 90)),
        )
    except Exception:  # noqa: BLE001 — se ve en Configuración (última copia diaria)
        return None


def _programar_backups_diarios(cfg):
    """Mientras el programa está abierto, cada media hora se fija si ya está la copia de hoy (cubre pasar la medianoche)."""
    def bucle():
        while True:
            _backup_diario(cfg)
            time.sleep(INTERVALO_BACKUP_DIARIO)

    threading.Thread(target=bucle, name="backup-diario", daemon=True).start()


def _base_en_red(ruta):
    """True si la base está en una carpeta de red (\\\\servidor\\... o una unidad mapeada): en el modo servidor tiene
    que estar en el disco del servidor, así un solo programa la usa y no hay choques entre PC."""
    texto = str(ruta)
    if texto.startswith("\\\\") or texto.startswith("//"):
        return True
    if os.name == "nt":
        import ctypes  # solo en Windows
        unidad = os.path.splitdrive(os.path.abspath(texto))[0] + "\\"
        return ctypes.windll.kernel32.GetDriveTypeW(unidad) == 4  # DRIVE_REMOTE
    return False


def _crear_usuario(cfg):
    """Alta de un usuario desde la consola del servidor (la primera administradora se crea así)."""
    ruta_base = config.ruta(cfg, "base_datos")
    db.inicializar(ruta_base, dict(negocio.PARAMETROS_POR_DEFECTO, **cfg["parametros_iniciales"]))
    con = db.conectar(ruta_base)
    try:
        nombre_usuario = input("Usuario (minúsculas, sin espacios, por ejemplo egiannini): ").strip()
        nombre = input("Nombre y apellido: ").strip()
        roles = list(auth.ROLES)
        por_defecto = "ADMIN" if not auth.hay_administradora(con) else "CONTABLE"
        rol = input("Rol (%s) [%s]: " % (" / ".join(roles), por_defecto)).strip().upper() or por_defecto
        clave = getpass.getpass("Contraseña (al menos %d caracteres, no se ve al escribir): " % auth.LARGO_MINIMO_CLAVE)
        if getpass.getpass("Repetila: ") != clave:
            print("Las contraseñas no coinciden.", file=sys.stderr)
            return 1
        try:
            usuario = auth.crear_usuario(con, nombre_usuario, nombre, rol, clave, debe_cambiar=False)
        except auth.ErrorUsuario as error:
            print(str(error), file=sys.stderr)
            return 1
    finally:
        con.close()
    print("Listo: %s (%s)." % (usuario["nombre_usuario"], usuario["rol_nombre"]))
    return 0


def _clave_especial(cfg):
    """Define o reemplaza (si se olvidó) la contraseña especial para deshacer envíos: solo desde la consola de esta PC."""
    ruta_base = config.ruta(cfg, "base_datos")
    db.inicializar(ruta_base, dict(negocio.PARAMETROS_POR_DEFECTO, **cfg["parametros_iniciales"]))
    con = db.conectar(ruta_base)
    try:
        clave = getpass.getpass("Contraseña especial para deshacer envíos (al menos %d caracteres, no se ve al escribir): "
                                % auth.LARGO_MINIMO_CLAVE)
        if getpass.getpass("Repetila: ") != clave:
            print("Las contraseñas no coinciden.", file=sys.stderr)
            return 1
        try:
            auth.guardar_clave_especial(con, clave, actual=False, ip="consola")
        except auth.ErrorUsuario as error:
            print(str(error), file=sys.stderr)
            return 1
    finally:
        con.close()
    print("Listo: contraseña especial guardada.")
    return 0


def _buscar_openssl():
    encontrado = shutil.which("openssl")
    if encontrado:
        return encontrado
    for candidato in (r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files\Git\mingw64\bin\openssl.exe"):
        if os.path.isfile(candidato):
            return candidato
    return None


def _crear_certificado(cfg, nombres):
    """Certificado propio del servidor con openssl (viene con Git para Windows). Vale para los nombres o IP dados."""
    conf = config.cargar_servidor(cfg) or dict(config.SERVIDOR_POR_DEFECTO)
    openssl = _buscar_openssl()
    if openssl is None:
        print("No se encontró openssl (viene con Git para Windows). Pedile el certificado a Sistemas.", file=sys.stderr)
        return 1
    certificado = config.ruta_de(cfg, conf["certificado"])
    clave = config.ruta_de(cfg, conf["clave_privada"])
    if certificado.exists() or clave.exists():
        print("Ya existe %s o %s: borralos a mano si querés hacer uno nuevo." % (certificado, clave), file=sys.stderr)
        return 1
    certificado.parent.mkdir(parents=True, exist_ok=True)
    alternativos = ",".join(("IP:%s" if all(p.isdigit() for p in n.split(".")) else "DNS:%s") % n for n in nombres)
    comando = [openssl, "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-nodes", "-days", "825",
               "-keyout", str(clave), "-out", str(certificado), "-subj", "/CN=%s" % nombres[0],
               "-addext", "subjectAltName=%s" % alternativos,
               "-addext", "basicConstraints=critical,CA:FALSE",
               "-addext", "extendedKeyUsage=serverAuth"]
    resultado = subprocess.run(comando, capture_output=True, text=True)
    if resultado.returncode != 0:
        print(resultado.stderr, file=sys.stderr)
        return 1
    print("Certificado: %s\nClave privada: %s (no se copia a ningún lado)." % (certificado, clave))
    return 0


def _servir(cfg, conf, args):
    """Arranque como servidor de la red: siempre con HTTPS y con al menos una administradora."""
    ruta_base = config.ruta(cfg, "base_datos")
    if _base_en_red(ruta_base):
        print("En el modo servidor la base va en el disco del servidor, no en una carpeta de red: %s" % ruta_base,
              file=sys.stderr)
        return 1
    certificado = config.ruta_de(cfg, conf["certificado"])
    clave = config.ruta_de(cfg, conf["clave_privada"])
    if not certificado.is_file() or not clave.is_file():
        print("Falta el certificado HTTPS (%s y %s). Crealo con:\n  python app.py --crear-certificado NOMBRE-DEL-SERVIDOR IP"
              % (certificado, clave), file=sys.stderr)
        return 1
    try:
        tls = server.contexto_tls(certificado, clave)
    except (OSError, ValueError) as error:
        print("No se pudo leer el certificado: %s" % error, file=sys.stderr)
        return 1
    httpd = server.crear_servidor(args.port or int(conf["puerto"]), cfg, servidor=conf, tls=tls)
    con = db.conectar(ruta_base)
    try:
        sin_admin = not auth.hay_administradora(con)
    finally:
        con.close()
    if sin_admin:
        httpd.server_close()
        print("Todavía no hay ninguna administradora. Creala con:  python app.py --crear-usuario", file=sys.stderr)
        return 1
    try:
        db.hacer_backup(ruta_base, config.ruta(cfg, "carpeta_backups"), cfg["backups_a_conservar"])
    except Exception:  # noqa: BLE001
        pass
    _programar_backups_diarios(cfg)
    server.programar_correo(httpd.cfg)
    print("Gestor de expedientes en modo servidor: https://%s:%d/ (Ctrl C para detener)"
          % (conf.get("nombre") or conf["host"], httpd.server_address[1]))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Gestor de expedientes de pago (HBI / CASPH)")
    parser.add_argument("--no-browser", action="store_true", help="no abrir el navegador")
    parser.add_argument("--port", type=int, help="usar solo este puerto")
    parser.add_argument("--check", action="store_true", help="prueba de humo: levanta, pide /api/salud y sale")
    parser.add_argument("--crear-usuario", action="store_true", help="modo servidor: dar de alta un usuario desde la consola")
    parser.add_argument("--clave-especial", action="store_true",
                        help="definir o reemplazar la contraseña especial para deshacer el envío de una entrega")
    parser.add_argument("--crear-certificado", nargs="+", metavar="NOMBRE_O_IP",
                        help="modo servidor: crear el certificado HTTPS para estos nombres o IP del servidor")
    args = parser.parse_args(argv)

    try:
        cfg = config.cargar_config()
        conf_servidor = config.cargar_servidor(cfg)
    except config.ConfigError as error:
        print(str(error), file=sys.stderr)
        return 1
    if conf_servidor is not None:
        # El servidor puede tener la base en otro lado (siempre en su disco): servidor.json manda.
        for clave in ("base_datos", "carpeta_backups"):
            if conf_servidor.get(clave):
                cfg[clave] = str(config.ruta_de(cfg, conf_servidor[clave]))

    if args.check:
        return _check(cfg)
    if args.crear_usuario:
        return _crear_usuario(cfg)
    if args.clave_especial:
        return _clave_especial(cfg)
    if args.crear_certificado:
        return _crear_certificado(cfg, args.crear_certificado)
    if conf_servidor is not None:
        return _servir(cfg, conf_servidor, args)

    puerto, ya_corriendo = server.elegir_puerto(
        args.port or cfg["puerto_preferido"],
        args.port or cfg["puerto_maximo"],
    )
    url = "http://127.0.0.1:%d/" % puerto
    if ya_corriendo:
        webbrowser.open(url)
        return 0

    httpd = server.crear_servidor(puerto, cfg)
    try:
        db.hacer_backup(
            config.ruta(cfg, "base_datos"),
            config.ruta(cfg, "carpeta_backups"),
            cfg["backups_a_conservar"],
        )
    except Exception:  # noqa: BLE001 — un backup fallido no impide arrancar; se ve en /api/base/estado
        pass
    _programar_backups_diarios(cfg)
    server.programar_correo(httpd.cfg)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
