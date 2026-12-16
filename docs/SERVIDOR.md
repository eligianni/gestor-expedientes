# Instalar el gestor en el servidor (modo servidor)

En el modo servidor el programa corre en **una sola PC** (la que funciona de servidor). Cada persona entra desde su
navegador a `https://NOMBRE-DEL-SERVIDOR:8443/` con **su usuario y contraseña**. La base queda en el disco del
servidor y solo la abre ese programa, así que no hay choques entre las PC ni copias del archivo dando vueltas.

## Qué protege

| Riesgo | Cómo se cubre |
|---|---|
| Alguien escucha la red | Todo va por HTTPS (TLS 1.2 o más nuevo). Sin certificado, el servidor no arranca. |
| Alguien de afuera del hospital | Solo atiende a las PC de la red interna (`redes_permitidas`). El firewall de Windows limita el puerto a las PC que usan el programa. |
| Contraseñas robadas de la base | Se guardan con PBKDF2-SHA256 (600.000 iteraciones y sal propia), nunca en claro. |
| Probar contraseñas | 5 intentos fallidos bloquean el usuario 15 minutos; 20 desde una misma PC la frenan. El mensaje no dice si el usuario existe. |
| Sesión abierta en una PC sin nadie | Se cierra sola a los 30 minutos sin uso y siempre a las 10 horas. Al reiniciar el servidor, todos vuelven a ingresar. |
| Robo de la sesión | La cookie es `HttpOnly`, `Secure` y `SameSite=Strict`; el servidor guarda solo un resumen del token. |
| Una página maliciosa que manda pedidos (CSRF) | Todo cambio debe venir de una página del mismo programa (cabecera `Origin`). |
| Leer archivos del servidor | Los PDF de «carpeta del expediente» se leen solo dentro de `carpetas_permitidas`. No se abre el explorador ni se apaga el programa desde el navegador. |
| Quién hizo qué | Cada cambio queda en `evento` con el usuario y la IP; los ingresos, salidas e intentos fallidos en `acceso`; cada pedido en `datos/registros/pedidos.log`. |
| Permisos | Administradora (todo, usuarios y configuración), Contable (el trabajo diario), Solo consulta (ver y exportar). |

## Pasos (una sola vez, en la PC servidor)

1. **Instalar** Python 3.10 o más nuevo y Git para Windows (trae `openssl`). Copiar el proyecto (por ejemplo
   `C:\gestor-expedientes`) con `git clone`. La carpeta solo debe poder leerla la cuenta que corre el programa y
   Sistemas (Propiedades → Seguridad). Conviene que el disco tenga BitLocker.
2. **Pasar la base**: copiar el `expedientes.db` de la carpeta compartida a `C:\gestor-expedientes\datos\` con el
   programa cerrado en las dos PC. Después **dejar de compartir** la carpeta vieja (así nadie sigue usando la copia).
3. **Crear `servidor.json`** al lado del `config.json` (no se sube a git):

   ```json
   {
     "modo": "servidor",
     "host": "0.0.0.0",
     "puerto": 8443,
     "nombre": "NOMBRE-DEL-SERVIDOR",
     "redes_permitidas": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"],
     "carpetas_permitidas": ["D:\\Documentacion expedientes"]
   }
   ```

   `redes_permitidas`: lo ideal es poner solo las IP de las PC que lo usan (`"10.20.30.41/32"`). La base va en
   `datos/expedientes.db` (se puede cambiar con `"base_datos"`, siempre en un disco del servidor: en una carpeta de red
   no arranca).
4. **Certificado HTTPS**: lo mejor es pedirle a Sistemas uno de la entidad certificadora del hospital y dejarlo en
   `certificado\servidor.crt` y `certificado\servidor.key`. Si no hay, crear uno propio desde Git Bash:

   ```bash
   python app.py --crear-certificado NOMBRE-DEL-SERVIDOR 10.20.30.40
   ```

   y en cada PC instalar `servidor.crt` (doble clic → Instalar certificado → Usuario actual → «Entidades de
   certificación raíz de confianza»). La clave privada (`servidor.key`) no sale nunca del servidor.
5. **Primera administradora**:

   ```bash
   python app.py --crear-usuario
   ```

   Las demás personas se agregan desde Configuración → Usuarios: el programa muestra una contraseña provisoria (una
   sola vez) que se entrega en mano, y al ingresar pide cambiarla.
6. **Probar**: `python app.py` y abrir `https://NOMBRE-DEL-SERVIDOR:8443/` desde otra PC.
7. **Firewall** (PowerShell como administrador), solo para las PC que lo usan:

   ```powershell
   New-NetFirewallRule -DisplayName "Gestor de expedientes" -Direction Inbound -Protocol TCP -LocalPort 8443 -RemoteAddress 10.20.30.41,10.20.30.42 -Action Allow
   ```

8. **Que arranque solo**: Programador de tareas → Crear tarea → «Ejecutar tanto si el usuario inició sesión como si
   no», desencadenador «Al iniciar el sistema», acción `pythonw.exe` con argumento `app.py` y «Iniciar en»
   `C:\gestor-expedientes`. Usar una cuenta de Windows sin permisos de administrador.
9. **Copias**: el programa hace una al arrancar y una por día en `datos\backups`. Pedirle a Sistemas que copie esa
   carpeta a otro disco o a su sistema de respaldo (las copias tienen los mismos datos sensibles que la base).

## Actualizar

En el servidor: `git pull` y reiniciar la tarea (o la PC). Las sesiones se cierran y todos vuelven a ingresar.

## Si algo falla

- «Falta el certificado HTTPS»: falta el paso 4.
- «Todavía no hay ninguna administradora»: falta el paso 5.
- No abre desde otra PC: revisar el firewall, `redes_permitidas` y que la dirección empiece con `https://`.
- Quedó bloqueada la única administradora: esperar 15 minutos, o en el servidor `python app.py --crear-usuario` para
  crear otra.
- Deshacer el envío de una entrega: solo una administradora, con su propia contraseña (la «contraseña especial» de
  Configuración es solo del programa en modo local). Cinco intentos fallidos la bloquean 15 minutos, igual que al ingresar.
