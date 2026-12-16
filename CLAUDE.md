# Gestor de expedientes de pago (HBI / CASPH)

Programa local (Python stdlib + SQLite + HTML/JS) que concentra OC, consumos y expedientes de pago del área contable del HBI y
del CASPH, genera todos sus textos y controla requisitos. Lo usan 2 personas, cada una en su PC Windows, con la base compartida.

## Commands

Todo desde la raíz del proyecto, en Git Bash.

| Task | Command |
|---|---|
| Install | nada — solo biblioteca estándar; nunca `pip install` |
| Arrancar | `python app.py` — abre http://127.0.0.1:8765 (si está ocupado, 8766..8775) |
| Arrancar sin navegador | `python app.py --no-browser --port 8765` |
| Modo servidor | con `servidor.json` (`"modo": "servidor"`): `python app.py` (HTTPS, usuarios); `--crear-usuario`, `--crear-certificado NOMBRE IP` — ver `docs/SERVIDOR.md` |
| Clave especial | `python app.py --clave-especial` — define o reemplaza la contraseña para deshacer envíos (modo local) |
| Prueba de humo | `python app.py --check` — levanta, pide `/api/salud`, imprime el JSON y sale 0 |
| Formato / lint | `python -m compileall -q app.py gestor tests` |
| Test de un módulo | `python -W error::DeprecationWarning -m unittest tests.test_<modulo> -v` |
| Todos los tests | `python -W error::DeprecationWarning -m unittest discover -s tests -t .` |
| Base | no hay migraciones: `gestor/db.py` → `inicializar` crea el esquema al arrancar |

**Gate:** `python -m compileall -q app.py gestor tests` y `python -W error::DeprecationWarning -m unittest discover -s tests -t .`
salen 0 (y `python app.py --check` desde el paso 1) antes de marcar una tarea como hecha.

Orden de construcción: `blueprints/gestor-expedientes/tasks.json` y `blueprints/gestor-expedientes/epics/`. Cada tarea termina con
`git add -A && git commit -m "<id>: <título>"` y `git tag <checkpoint>`. No se edita nada bajo `blueprints/`.

Python ≥ 3.10 (objetivo 3.14). No hay archivo de dependencias porque no hay dependencias.

## Stack

Python stdlib · `http.server.ThreadingHTTPServer` en 127.0.0.1 · SQLite (`sqlite3`) · HTML/CSS/JS sin framework en `web/` (fuente Inter local) ·
Excel/Word con `zipfile` + `xml.etree.ElementTree` · `unittest` · local, sin nube.

## Architecture

**Recorrido de un pedido.** navegador → `web/app.js` `api(metodo, ruta, cuerpo)` → `gestor/server.py` (`Manejador`, lista
`RUTAS`) → abre una conexión con `gestor/db.py` `conectar()` → `gestor/negocio.py` (reglas) dentro de `with db.transaccion(con):`
→ `db.actualizar_con_version` / `db.insertar` (versión + `evento`) → respuesta `{"ok": true, "datos": ...}` → la conexión se cierra
en `finally`. Textos: `negocio.contexto_textos` → `gestor/textos.py` (puro) → `server.py`. Word: `gestor/docx_gen.py` sobre
`plantillas/*.docx`.

**Fronteras.**

| Capa | Puede importar | Nunca |
|---|---|---|
| `app.py` | `gestor.config`, `gestor.server`, `gestor.db` | reglas de negocio |
| `gestor/server.py` | todos los módulos de `gestor` | reglas de negocio o SQL propio |
| `gestor/negocio.py`, `gestor/importar.py` | `db`, `util`, `letras`, `xlsx`, `controles`, `textos` | `server` |
| `gestor/controles.py` | `util`, `letras` | leer la base (recibe `ctx` de `armar_contexto`) |
| `gestor/pdf_texto.py` | stdlib | base, archivos, otros módulos de `gestor` |
| `gestor/oc_pdf.py`, `gestor/factura_pdf.py` | `util` | base, archivos, `negocio` |
| `gestor/tablas.py` | `db`, `negocio` (solo lectura), `util`, `xlsx_escritor` | escribir la base, `server` |
| `gestor/migracion.py` | `db`, `util`, `xlsx`, `negocio` | `server` |
| `gestor/correo.py` | `config`, `db`, `negocio`, `oc_pdf`, `pdf_texto`, `util` | `server`; escribir en el buzón |
| `gestor/textos.py`, `gestor/letras.py`, `gestor/util.py` | stdlib, `util`, `letras` | base, archivos, `negocio` |
| `gestor/auth.py` | `db` | `server`, `negocio`; guardar contraseñas o tokens en claro |
| `gestor/db.py` | stdlib | cualquier otro módulo de `gestor` salvo `config` |
| `web/*` | nada externo (sin CDN); archivos propios en `web/` (la fuente en `web/fuentes/`) | llamar `fetch` fuera de `api()` |
| `tests/*` | `gestor.*`, `tests.ayudas`, `tests.datos_prueba` | tocar `datos/` |

**Dónde vive cada cosa.**

| Tema | Única fuente |
|---|---|
| Esquema SQL | `gestor/db.py` → `ESQUEMA` (copia literal del bloque de `blueprint.md` §4) |
| Config local | `config.json` (o el archivo de `GESTOR_CONFIG`) vía `gestor/config.py` → `cargar_config()` |
| Parámetros compartidos | tabla `config`, vía `db.leer_parametros` / `db.guardar_parametro` |
| Formato de montos | `gestor/util.py` → `a_centavos`, `formato_pesos` |
| Importe en letras | `gestor/letras.py` |
| Textos generados | `gestor/textos.py` — una función por texto |
| Controles | `gestor/controles.py` → `CONTROLES`, `NOTAS` |
| Tokens visuales | `:root` de `web/style.css` |
| Texto de un PDF digital | `gestor/pdf_texto.py` → `texto_de_pdf` (sin OCR; descifra los PDF que se abren sin contraseña: RC4, AES-128, AES-256 en Python puro) |
| Datos de la factura desde su PDF | `gestor/factura_pdf.py` → `leer_factura` (varios formatos; sin descripción de ítems) |
| Datos de la OC desde su PDF | `gestor/oc_pdf.py` → `leer_oc`; comparar/aplicar en `negocio.comparar_oc_pdf` / `aplicar_oc_pdf` |
| Gmail «NOTIFICACION OC» | `gestor/correo.py` (IMAP solo lectura) → tabla `correo_adjunto` (bandeja, `negocio.listar_correo_oc`) |
| Área a cargo de la OC | `negocio.area_de_contactos` + parámetro `areas_responsables` + tabla `oc_area` |
| Migración del seguimiento en Excel | `gestor/migracion.py` (NUMERACIÓN + solapa HBI 20252026 → expedientes, entregas) |
| Pantalla Tablas y su Excel | `gestor/tablas.py` (columnas por tabla) + `web/app.js` (filtros, orden, vistas) |
| Usuarios, contraseñas, sesiones y permisos (modo servidor) | `gestor/auth.py` (`ROLES`, `puede`, `SESIONES`); tablas `usuario` y `acceso` en `db.ESQUEMA_SEGUIMIENTO` |
| Config del modo servidor | `servidor.json` al lado del config.json (gitignored) vía `config.cargar_servidor` |
| Identidad de la app | `gestor/__init__.py` → `APP_ID = "gestor-expedientes"`, `__version__ = "0.1.0"` |
| Ícono | `web/icono.svg` (pestaña y encabezado, en `ESTATICOS`) y `icono.ico` en la raíz (acceso directo de Windows; PNG de 16 a 256 px) |

## Code rules

1. **Imports absolutos desde la raíz:** `from gestor import db`, `import gestor.textos`. Nada de `sys.path`, imports relativos con `..` ni `__main__` dentro de `gestor/`.
2. **Montos en centavos `int`; cantidades en `Decimal`.** Nunca `float` para dinero ni cantidades. Formatear solo con `util.formato_pesos`.
3. **Fechas en la base como texto `AAAA-MM-DD`**, convertidas a mano. Hora con `datetime.now(timezone.utc)`; nunca `utcnow()` ni `datetime.UTC`.
4. **`sqlite3.connect` solo en `gestor/db.py`**, con keywords (`database=`, `timeout=10`, `isolation_level=None`). Nada de `autocommit=`, adaptadores de fecha, `RETURNING` ni `ON CONFLICT DO UPDATE`: SELECT y después INSERT o UPDATE.
5. **Toda escritura** va en `with db.transaccion(con):` (`BEGIN IMMEDIATE`), compara `version` (`ConflictoVersion` → 409) y registra `evento` en la misma transacción.
6. **Una conexión por pedido HTTP**, cerrada en `finally`; los threads nunca comparten conexiones.
7. **Compatibilidad 3.10:** sin `ExceptionGroup`, `except*`, `typing.Self`, `tomllib`, `cgi`. Multipart con `email.parser.BytesParser(policy=email.policy.default)`.
8. **Errores con clases:** `ErrorValidacion` → 400, `ErrorNegocio` → 422, `TextoIncompleto` para textos con datos faltantes. Mensajes en español, para la usuaria.
9. **Un texto, una función, un golden.** Si cambia la redacción, primero cambia el test (ver `.claude/skills/nuevo-texto-generado/SKILL.md`).
10. **Los tests usan `tests/ayudas.py`** (`CasoConEntorno`, `CasoConServidor`): base temporal vía `GESTOR_CONFIG`, servidor en el puerto 0.

## Design system

Estilo de mini ERP/CRM (inspirado en Attio) con el azul institucional: barra lateral con secciones (Registros,
Seguimiento, Sistema), buscador (Ctrl K) y contadores; registros con cabecera, tarjetas de resumen, etapas, solapas y
columna de detalles; bordes finos de 1px y poca sombra. Tokens definidos una vez en `:root` de `web/style.css`; el CSS
usa solo `var(--...)`. Sin modo oscuro.

| Token | Valor | Uso |
|---|---|---|
| `--primario` / `--primario-hover` | `#1F4E8C` / `#173D6E` | botones, enlaces, foco |
| `--primario-suave` / `--primario-borde` | `#EBF2FB` / `#B9CDE8` | ítem activo del menú, botones dentro de tablas |
| `--primario-texto` | `#FFFFFF` | texto sobre primario |
| `--fondo` / `--superficie` / `--superficie-hundida` | `#FBFBFC` / `#FFFFFF` / `#F7F8FA` | página / paneles / encabezados de tabla |
| `--lateral-fondo` / `--texto-tenue` | `#F7F8FA` / `#8A92A3` | barra lateral / rótulos de sección |
| `--borde` / `--borde-fuerte` / `--borde-control` | `#ECEEF2` / `#DFE2E8` / `#8792A2` | divisores / botones secundarios e inputs / — |
| `--texto` / `--texto-suave` | `#1A1F36` / `#5E6A7D` | cuerpo / secundario |
| `--error` / `--error-fondo` | `#B3261E` / `#FDF0EF` | errores, atrasado |
| `--exito` / `--exito-fondo` | `#217A3C` / `#EAF6EE` | validado, confirmaciones |
| `--aviso` / `--aviso-fondo` | `#8A5300` / `#FFF6E5` | avisos |
| `--info` / `--info-fondo` | `#1565C0` / `#EAF2FD` | verificar, en curso |
| `--violeta` / `--violeta-fondo` | `#6A3FA0` / `#F3EEFA` | salvable, pendiente con motivo |
| `--pendiente-plazo` | `#FFE08A` | celda pendiente en plazo |
| `--neutro-fondo` | `#EEF1F5` | fuera de vigencia, hover, pastilla neutra |
| `--naranja` | `#C2410C` | borde OC por vencer |
| `--foco` | `#1F4E8C` | `outline: 3px solid var(--foco); outline-offset: 2px` |
| `--atencion` / `--atencion-fondo` | `#C2185B` / `#FCE4EC` | «!» rosa de anotación importante (`--atencion-halo` para el latido) |

- **Tipo:** Inter guardada en `web/fuentes/inter.woff2` (OFL, licencia al lado), con `"Segoe UI", system-ui` de respaldo;
  cuerpo 14px/1.55; títulos 22/17/16px peso 700/650; encabezados de tabla 12px; mono `Consolas` 14px;
  números de tablas con `tabular-nums` (`.numero`).
- **Espaciado:** base 4px — 4, 8, 12, 16, 20, 24, 32. Margen del contenido: `--margen` (32px); barra lateral `--ancho-lateral` (236px). Paneles con padding 20px 24px.
- **Radio:** 7px botones e inputs, 10px paneles y tarjetas, 999px pastillas. **Sombras:** `--sombra-panel` (anillo de 1px +
  sombra mínima).
- **Botones:** alto mínimo 44px; primario azul lleno, secundario blanco con texto oscuro.
- **Estados:** pastillas (`.pastilla .pastilla-<tono>`) con la palabra siempre visible; calendario con letra (`V` `F` `C` `P`
  `E` `R` `·` `-`). Nunca solo color.
- **Motion:** solo transiciones de color de 120ms `ease-out`; `transition: none` con `prefers-reduced-motion: reduce`.
  Única animación: el «!» de atención (`.atencion-signo`, `@keyframes latido`, 2.4s, muy suave), quieto con movimiento reducido.

## Environment

| Variable | Required | Used by | Source |
|---|---|---|---|
| `GESTOR_CONFIG` | no | `gestor/config.py` → `ruta_config()` | la fija `tests/ayudas.py`; en uso normal no existe |

La contraseña de aplicación de Gmail va en `correo.json` (al lado del config.json, ignorado por git), nunca en la base ni en config.json.

No hay `.env`. `config.json` es local de cada PC; los parámetros compartidos están en la tabla `config`.

## Rules

Leer el archivo correspondiente antes de editar esa área:

| File | Applies to |
|---|---|
| `.claude/rules/base-de-datos.md` | `gestor/db.py`, `gestor/negocio.py`, `gestor/importar.py` |
| `.claude/rules/textos-y-documentos.md` | `gestor/textos.py`, `gestor/letras.py`, `gestor/docx_gen.py` |
| `.claude/rules/interfaz-web.md` | `web/**` |

Procedimientos: `.claude/skills/nuevo-texto-generado/SKILL.md` (texto nuevo con golden) y
`.claude/skills/agregar-control/SKILL.md` (control nuevo).

## Gotchas

- Modo servidor (`servidor.json` con `"modo": "servidor"`, ver `docs/SERVIDOR.md`): `app.py` no arranca sin certificado
  (`server.contexto_tls`, TLS ≥ 1.2), sin administradora ni con la base en una carpeta de red. `crear_servidor(puerto, cfg,
  servidor=, tls=)`: sin `servidor` es el modo local de siempre (127.0.0.1, sin usuarios; los tests lo usan así). En el
  servidor `Manejador._autorizar` pide la cookie `__Host-gestor_sesion` (sesiones solo en memoria, `auth.SESIONES`) salvo
  `PUBLICAS`; `debe_cambiar_clave` deja solo `auth.RUTAS_DE_SESION`; `auth.puede(rol, metodo, ruta)` (ADMIN todo,
  CONTABLE todo menos `_SOLO_ADMIN`, CONSULTA solo GET + exportar Tablas); `NO_EN_SERVIDOR` (apagar, cambiar la base) y
  abrir carpeta → rechazados; `verify_request` filtra `redes_permitidas`; `carpetas_permitidas` limita
  `negocio.pdfs_de_carpeta`. Todo POST/PUT pasa `_origen_valido` (Origin = Host; en local solo si viene). Cabeceras de
  seguridad en toda respuesta (`cabeceras_seguridad`, CSP `'self'`: nada de scripts ni estilos en línea en el HTML).
  El autor de los cambios es `db.usuario_actual()` / `db.pc_actual()` (thread-local que fija el servidor por pedido; en
  local, el usuario de Windows): nunca `getpass.getuser()` en `negocio`, `importar` o `migracion`. Login, salida,
  fallidos y desbloqueos van a la tabla `acceso` (`db.registrar_acceso`, solo se agregan filas; el bloqueo se calcula de
  ahí). En `app.js`: `arrancar` → `/api/sesion`; `mostrarIngreso`, `mostrarCambioClave`, `pintarUsuario`, y
  Configuración en el servidor `cargarConfiguracionServidor` (usuarios, ingresos recientes). Tests: `tests/test_modo_servidor.py`
  (baja `auth.ITERACIONES` para ir rápido).

- `unittest discover` sin tests sale con código 5 en Python ≥ 3.12: el primer gate de tests es el paso 1.
- `N° O/C` en el Excel usa el signo de grado (U+00B0); los encabezados se comparan normalizados (`util.clave_encabezado`).
- El período sale del **remito** (fecha de firma si hay), nunca de la factura. En bienes es el mes calendario del remito
  (`negocio.dia_inicio_de` ignora el «día de inicio» de la OC); en servicios, según la división de la OC. Se sugiere al
  cargar remitos y se confirma o cambia en el paso 2 (`panelPeriodo`); un remito está en el período si su fecha o su fecha
  de firma caen adentro (`remitos_fuera_de_periodo`, también en `obtener_expediente`).
  `obtener_expediente` marca `periodo_desactualizado` (fechas calculadas con una regla anterior) y el paso 2 las recalcula
  solo; en mes calendario (`periodo_mes_calendario`) no se muestran las fechas. En el CV el mes va en mayúsculas
  («SEPTIEMBRE 2026»). La ficha muestra el objeto como «Corresponde a la …».
- En Word un rótulo puede estar partido en varios `w:r`: unir el texto del párrafo antes de buscar; registrar namespaces antes de serializar.
- ElementTree: comparar `elem is not None`, nunca `if elem:` (DeprecationWarning en ≥ 3.12, error con `-W error::DeprecationWarning`).
- La carga del PDF de la OC no tiene columna propia: queda como `evento` `IMPORTACION` de la OC con `despues.fuente = "pdf_oc"`
  (`negocio.ultimo_pdf_oc`). Lo aplicado se marca en `campos_manuales`, así la importación del z_compras2 no lo pisa.
- La exportación de Tablas se envía con un `<form>` POST (no `fetch`) para que el navegador descargue el archivo.
- Copias de seguridad: una al arrancar (rotan, `backups_a_conservar`) y una por día en `<carpeta_backups>/diarios`
  (`db.backup_diario`, hilo en `app.py` cada 30 min, `backups_diarios_a_conservar`). Restaurar usa solo las de arranque.
- Importar z_compras2: si el reporte trae la columna «Centro Gestor», entra todo lo imputado al centro gestor del efector
  (`efectores.<X>.centros_gestores`, por defecto 4500 HBI y 4900 CASPH) aunque el renglón tenga otro centro; sin esa
  columna se filtra por `centros`. Centralizada (compra de Nivel Central, «UOC: Nivel Central BS» en el PDF) = algún
  renglón del centro 0010 (`parametros.centros_centrales`), o comprada por otra organización de compras (0100, 0110…)
  para entregar en un centro propio (1900 HBI, 1300 CASPH); otra organización para otro centro (1000, 1500, 1700) es
  «otro centro». Sin centro en el reporte alcanza con la organización distinta de la propia
  (`efectores.<X>.org_compras`, 1900 HBI y 1300 CASPH). El día de inicio del período sale del día de
  `vig_desde` (29 a 31 → 1), salvo que se haya editado a mano. La prórroga no se carga en la ficha: sale como otra OC.
- Renglón de «otro centro»: su centro (de la fila del z_compras2 en `renglon.crudo`) no es un centro propio del efector
  (`efectores.<X>.centros` o, si está vacío, 1900 HBI / 1300 CASPH) ni el de Nivel Central (0010, que se marca como
  «Centralizada»). Se marca en la ficha, el paso 2, la lista de OC y
  Tablas (`negocio.marcar_otro_centro`); no cambia controles ni calendario.
- «Nueva OC» (Órdenes de compra): acepta varios PDF; `POST /api/oc/pdf` lee cada uno sin guardar y la ventana
  `#dialogo-pdf-oc` (`colaPdf` en `app.js`) los recorre «Confirmar datos (i/n)»: OC nueva → formulario, OC existente →
  comparación (`/api/oc/<n>/pdf`), al final un resumen. La comparación desde la ficha o el paso 1 usa la misma ventana. Confirmar y `POST /api/oc/desde-pdf` → `negocio.crear_oc_desde_pdf` (origen MANUAL, todo
  lo del PDF como manual, evento `pdf_oc`). «Sin PDF (escaneada)» abre el alta a mano. El artículo va chiquito a la
  izquierda del objeto (`campoObjeto` en `app.js`).
- La marca de centralizada del PDF (UOC Nivel Central) solo suma: un PDF con la UOC del hospital nunca la saca (las de
  org. 0100/0110, como INHAR Pyxis, son centralizadas igual). `negocio.restaurar_centralizadas_del_pdf` (al arrancar,
  desde `server`) vuelve a marcar las que una carga vieja del PDF dejó en 0, salvo que después se hayan cambiado a mano.
- PDF de la OC: artículo («a la» si dice adquisición/provisión, «al» si dice servicio; manda el primero), día de inicio y
  N° GDE (también de los campos de formulario del PDF) vienen tildados solos; el objeto se corta antes de «con destino».
  En los bienes no se muestran ni se toman vigencia, prórroga ni día de inicio.
- La migración crea expedientes ya tramitados directo en su estado (CERRADO, ENVIADO, PENDIENTE, BORRADOR) con
  `periodo_manual = 1` e historial `MIGRACION`; reconoce lo ya migrado por factura + SAP (o OC + período si no hay
  factura). Las hojas "ENTREGA (n)" con paréntesis son copias y se ignoran.
- Tablas: todo centrado salvo las columnas de texto largo (proveedor, objeto, descripción…), que llevan `.izq`
  (`claseColumna` en `app.js` por el título; en Tablas, `COLUMNAS_A_LA_IZQUIERDA`). La lista de OC muestra las marcas
  (centralizada, comodato, otro centro, manual, excluida) como etiquetas en «Observaciones», no en «Tipo». Tablas tiene
  «Ver más grande» (`body.vista-amplia`, sin menú ni encabezado; Esc sale) y la tabla de Entregas (`tablas.tabla_entregas`).
- OC «Acciones pendientes» (`faltantesOC` en `app.js`): falta el PDF (`negocio.ocs_con_pdf`, `listar_oc.pdf_cargado`) o el
  concepto corto; ambos llevan (*) en la ventana de edición (que también tiene la carga del PDF) y sin ellos «Nuevo
  expediente» de la ficha está deshabilitado. La ficha no muestra GDE del PDF, concepto corto ni día de inicio (solo al editar).
- Cantidad del remito excedida: el expediente no puede consumir de un renglón más que `disponible_por_renglon` (saldo
  de la OC + lo que ya consume; en centralizadas, por efector; viene en `obtener_expediente`). `negocio._controlar_excedente`
  lo impide (422) al cargar o editar remitos, solo si la cantidad sube (bajar siempre se puede); en pantalla la columna
  «Queda» y `revisarExcesos` avisan mientras se escribe y no dejan guardar. El consumo a mano no se controla.
- Paso 2 (remitos): una tarjeta por remito nuevo (`tarjetaRemitoNuevo`: N°, fecha, fecha de firma, equipo en comodato y,
  ahí mismo, la cantidad de cada renglón), hasta `negocio.MAX_REMITOS` (20); va por `POST .../remitos/pegar` con
  `remitos: [{..., items: [{pos, cantidad}]}]` (`negocio._items_del_formulario`; el texto pegado sigue aceptado). Un número
  repetido actualiza fechas y, si vienen, las cantidades. Los ya cargados se ven en una tabla resumen y se editan en la
  ventana `#dialogo-remitos` (`abrirDialogoRemitos`): un remito por página, lápiz para editar y «Guardar», que manda todos
  con `PUT /api/expedientes/<id>` (`datos.remitos`); también «Quitar este remito».
- Paso 3: «Leer y controlar» sube el PDF de la factura (`POST /api/comprobantes/factura-pdf`) y/o el del SII
  (`/api/comprobantes/sii-pdf`, mismo parser que el texto pegado) y controla enseguida con
  `POST /api/expedientes/<id>/comprobantes/revisar` → `negocio.revisar_comprobantes`: los controles de ámbito factura/sii
  del paso 4 sobre lo leído, más CUIT de factura y SII contra el proveedor, SAP y letra del SII. No guarda nada.
  La pantalla es una sola tabla «Corroborar los datos» (`FILAS_COMPROBANTES` en `app.js`: factura editable | SII | debe
  ser, con «Coincide / No coincide»); el resumen «N errores · N para verificar» abre la ventana `#dialogo-revision`.
  Un SII sin datos no se controla. En el SII va el mes en que termina el período validado
  (`controles.periodo_sii_esperado`). El N° de factura se guarda como figura (punto de venta de 4 o 5 dígitos); el SII
  lo muestra con 4 y se comparan por valor (`util.misma_factura`).
- Certificado de validación: en bienes, vigencia «-» y «Entrega» Total (este remito entrega toda la OC) o Parcial;
  «Fecha de Entrega» = fin del período en servicios (octubre → 31/10; 9/10 al 8/11 → 8/11);
  en bienes, la fecha de firma del remito si la tiene, si no la del remito (con varios remitos, una sola: la última en que se entregó ese renglón). Lleva todos los renglones (cantidad y fecha «-» si no hubo entrega, `negocio.SIN_ENTREGA_CV`), cantidad de la OC sin unidad, objeto con
  mayúscula inicial y la celda de la fecha ensanchada (`docx_gen._ensanchar_fecha`, sin tocar la plantilla). No necesita factura ni SII (`textos.referencia_cv`, solo razón y período; lleva siempre el efector adelante, «HBI - » o «CASPH - », `_prefijo_cv`). Botón en el paso 2
  y en el 5 (`botonCertificado`): primero `GET .../cv/verificar` (422 con lo que falta) y después baja `cv.docx`.
- Subrenglones (1-10, 1-20…): sin columna propia, en `renglon.crudo["_subrenglones"]` (`negocio.subrenglones_de`); se
  guardan al crear/aplicar desde el PDF (`subrenglones: {pos: [...]}`; al reaplicar se conserva la descripción editada),
  se editan en «Editar» del renglón (`PUT /api/oc/<n>/renglones/<pos>/subrenglones`) y la importación los conserva
  (`importar._con_subrenglones_guardados`). En el CV va una fila por subrenglón y lo entregado se asigna en orden según
  lo consumido antes (`negocio._consumido_antes`). Consumo: `agotado` cuando el saldo llega a 0. La ficha no muestra
  «Consumo previo».
- Centralizadas: no son expedientes de pago (la factura y el SII los hace Nivel Central). Cada «validación» es un
  expediente tipo CENTRALIZADA por OC + efector + período (se crea desde el tablero o la ficha; `crear_expediente` acepta
  otro efector y el período fijo), con pasos propios en el asistente (`PASOS_CENTRALIZADA`): remitos y CV → N° de IF del CV
  firmado → documentación → Nota a Central (`GET .../nota-central`) + N° de nota y fecha de envío. `guardar_centralizada` mueve el estado:
  IF → FIRMADO («CV firmado»), nota + fecha → ENVIADO («Validado»). No aparecen en «Expedientes» (`listar_expedientes`
  sin `tipo`). Reparto por efector en `renglon.crudo["_por_efector"]` (`guardar_por_efector`, `PUT .../renglones/<pos>/
  efectores`): consumo (`consumo_oc(efector=)`), CV y lo consumido antes van por efector; la OC aparece en la lista de cada
  efector que la valida (`efectores_de_oc`). Tablero: `GET /api/centralizadas/tablero` (`negocio.tablero_centralizadas`).
  Se validan por mes calendario recortado a la vigencia (`negocio.limites_centralizada`), salvo que la OC tenga tildado
  «Validar desde el día de inicio» (`oc.extras_cv["periodo_dia_inicio"]`, `negocio.dia_inicio_centralizada`; TECME: del
  21/10 al 20/11 = 2026-11, nombrado por el mes en que termina; si la OC quedó con día 1 porque la vigencia arranca del 29 al
  31, usa ese día: Praxair del 29 al 28, `util.periodo_de_fecha` admite 1 a 31 y recorta al fin de mes); al cambiarlo, `actualizar_oc` corrige las fechas de sus
  validaciones (`_recalcular_periodos_centralizada`) y un período fuera de la vigencia no se puede crear. El asistente de
  la centralizada no tiene paso «OC y período»: el período va arriba de los remitos (`PASOS_CENTRALIZADA` arranca en 2); en el tablero un mes está
  «pendiente» hasta `dias_gracia` (10) días después de terminar. El SEGUIMIENTO_CENTRALIZADAS en Excel se carga desde la
  pantalla («NOTAS ENVIADAS» y «ENTREGAS ÚNICAS», HUR = CASPH): `migracion.planificar_centralizadas` / `migrar_centralizadas`
  (`/api/importar/centralizadas/{vista-previa,confirmar}`), idempotente por OC + efector + mes; marca las OC como centralizadas.
  Una OC centralizada (`negocio.oc_es_centralizada`: marcada, o con algún renglón del centro 0010) nunca lleva expediente
  común: `crear_expediente` con tipo COMUN crea la validación CENTRALIZADA, y un común ya creado muestra el aviso
  «Pasar a validación centralizada» (`obtener_expediente.oc_centralizada`, `POST .../a-centralizada` →
  `convertir_a_centralizada`, solo BORRADOR/CONTROLADO sin factura). El asistente tiene 4 pasos (sin «OC y período»):
  remitos y CV (con el período arriba) → CV firmado → documentación respaldatoria (`pintarPasoDocumentacionCentral`: la lista sale de
  `oc.doc_requerida_central`, editable en la OC; lo reunido en `datos.centralizada.documentos`, solo si hay algo
  marcado) → Nota a Central.
  Todos los comunes de OC centralizadas se ven en Centralizadas (`GET /api/centralizadas/comunes` →
  `negocio.comunes_de_centralizadas`; aviso en Inicio `comunes_de_centralizadas`) y se pasan juntos
  (`POST .../comunes/convertir`; los que tienen factura o están avanzados quedan para anular). Al convertir, la OC queda
  con `centralizada = 1` (así aparece en el tablero).
- Entregas: clic en la fila abre la tramitación de la entrega (pantalla, no ventana: `abrirEntrega` en `#entrega-detalle`,
  `GET /api/entregas/<id>/tramitacion` → `negocio.tramitacion_entrega`) con dos solapas: «Expedientes» (acordeón `tablaIfEntrega`: la fila resume N°, proveedor y SAP,
  factura, importe, EX, estado y pase; al abrirla `detalleIf` muestra los N° GDE en tarjetas y «Editar N° GDE» → `editorIf`, acción `gde_fila` de `negocio.tramitar`, que con la autorización pasa a FIRMADO; casilla de pase
  → `pase`/`sin_pase`, habilitada solo sin `faltan_if`) y «Factura (SAP)» (datos de `textos.factura_sap` para copiar,
  N° de documento de compras → `factura_doc` = PRELIMINAR, con el contable opcional en `documento_contable` →
  `factura_sap_doc_contable`; botón → `factura_estado` DEFINITIVA, en `datos.tramite`). Se agrega todo
  expediente `listo_para_entrega`: firmado, o común/correctivo con remito, factura y EX (`firmados_sin_entrega` guarda el
  nombre viejo). Una entrega abierta y vacía se anula (`POST .../anular`, motivo en `observaciones` con «ANULADA: »;
  no se borra). El pase (también desde el asistente) pide todos los IF (`negocio.IF_DEL_PASE`).
  La tabla de IF muestra los números completos en dos renglones (`ifCorto`) y, en CV y autorización sin número, «A la
  firma» si ya se mandaron a firmar (`celdaFirma`). El Excel de la entrega (`/api/exportes/entrega.xlsx`, el botón de
  arriba de la entrega; reemplazó al CSV de NUMERACIÓN) lleva tres solapas: «Entrega» (OC, proveedor, razón social,
  remitos, período, factura, código de trámite del SII, EX y fecha de envío; `filas_entrega`), «IF» (NUMERACIÓN con razón
  social, sin carátula y con ACLARACIONES al final; `ENCABEZADOS_IF`, el CSV de NUMERACIÓN sigue igual) y
  «Factura SAP» (`exportes.HOJAS_EXTRA_XLSX` devuelve las hojas de antes y de después, `filas_factura_sap`); el escritor arma
  varias solapas con `xlsx_escritor.contenido_xlsx_hojas`. Todo Excel sale como tabla (encabezado azul con filtro y
  fijo al bajar, bordes, anchos según el contenido, apaisado al imprimir; los índices de estilo 0, 1 y 2 no cambian); las
  tres solapas de la entrega llevan los importes como número y una fila TOTAL con la suma (sexto elemento de la hoja:
  `{"totales": [...], "sin_miles": [...]}`; IMPORTE SAP con formato 0.00). La hoja «Factura SAP» sigue la planilla de carga en SAP, en este
  orden: OC, BP (2), VIA DE PAGO (5), PROVEEDOR (razón social), N° PROVEEDOR, FECHA DOC, N° FACTURA, FECHA CONTAB.,
  IMPORTE SAP (`9905840.00`), TXT DATOS BÁSICOS, ASIGNACIÓN/OC, TXT CABECERA en dos columnas (ceros | después), TIPO DOC
  (siempre KE), DIVISION (9900), EE, DOC COMPRAS y DOC CONTABLE; «Datos para SAP» de la entrega muestra lo
  mismo en ese orden (`tablaDatosSap`). El paso «7. Factura en SAP» del trámite va en solapas con el orden de la MIRO
  (`pintarPasoFacturaSap`, `SOLAPAS_FACTURA_SAP`, `tablaSap`): Datos básicos (fecha factura, referencia = N° FC, fecha
  contab., importe, texto, pedido) → Pago (NT60, vía 5, bloqueo 2) → Detalle (KE, 9900, asignación, cabecera con ceros,
  EX) → Al guardar (doc. compras y contable con la acción `factura_doc`, que marca `factura_sap`; texto cabecera definitivo). En las planillas el EX va con tres espacios entre los guiones del medio
  (`exportes.ex_planilla`, `exPlanilla`: «EX-2025-113999771-   -INSSJP-GESP#INSSJP»). En la entrega, Excel y NUMERACIÓN el N° de factura va tal cual la FC
  (`negocio.numero_factura_tal_cual` / `numero_factura_de`, punto de venta de 5 dígitos incluido), no la columna
  normalizada a 4. La tabla de IF de la entrega tiene «IF OC» (`if_oc`: `gde.oc_pdf` o el `gde_pdf_oc` de la OC).
- Expediente COMÚN = trámite en el orden real (`PASOS_TRAMITE` en `app.js`, contenedores 2, 8, 9, 3, 10–12, 14; sin
  paso «OC y período»: el período se elige arriba de los remitos con `panelPeriodo`): remitos → CV (en firma + N° GDE) → ingreso en SAP (MIGO por remito / ML81N con el período validado y centro
  HBI/HUR, `textos.entrada_sap`) → factura y SII → caratulación (controles en orden + datos de `parametros.caratulacion`
  + EX; BORRADOR → CONTROLADO) → carga en GDE → factura en SAP (`textos.factura_sap`: fecha de contabilización = fecha de
  ingreso al SII, que se tipea en «Factura y SII» y se guarda en `datos.sii.fecha_ingreso` — no es dato del SII para los
  controles: `controles._sii` y `revisar_comprobantes` la ignoran; sin ella `falta_fecha_sii`), txt cabecera con ceros y después `MM/AA HBI OC n`, EX) → autorización (en firma → EN_FIRMA, N° GDE →
  FIRMADO) → cierre (constancia de contabilización + pase → COMPLETO). Todo por `POST /api/expedientes/<id>/tramite`
  (`negocio.tramitar`, marcas con fecha en `datos.tramite`) y `GET .../tramite` (`negocio.textos_del_tramite`, no falla:
  `<clave>_error`). Correctivo, eventual y centralizada siguen con su asistente. La entrega acepta FIRMADO o COMPLETO
  (`ESTADOS_PARA_ENTREGA`). Enviar la entrega da el pase: pide todos los IF de cada expediente (`faltan_if`, 422 si no) y los que no lo tenían quedan con `tramite.pase` = fecha de envío (`enviar_entrega`; en las enviadas antes, `tramitacion_entrega` muestra esa fecha). Deshacer el envío (`POST /api/entregas/<id>/deshacer-envio`, «Deshacer envío…» en la entrega enviada, `abrirDialogoDeshacerEnvio`) pide motivo y contraseña: `auth.confirmar_permiso_especial` (en el servidor, solo ADMIN y con su propia contraseña; en local, la clave especial de la tabla `clave_especial`, que se define en Configuración `PUT /api/clave-especial` —cambiarla pide la actual— o se reemplaza con `python app.py --clave-especial`; 5 fallidos en 15 min bloquean, registrados en `acceso`). `negocio.deshacer_envio` vuelve la entrega a ABIERTA y cada expediente al estado de antes (historial DESHACER_ENVIO); quita solo el pase que dio el envío (`pase_por_envio` en el historial). El historial de cambios (`evento`) guarda `clave_hash` como «(oculta)» (`db._sin_secretos`). Los parámetros nuevos se siembran con
  `negocio.PARAMETROS_POR_DEFECTO` al arrancar (no se toca `config.json`).
- Carpeta de la documentación: `datos.carpeta` del expediente (`negocio.guardar_carpeta`, `PUT .../carpeta`; saca las
  comillas de «Copiar como ruta»). «Abrir carpeta» → `POST .../carpeta/abrir`: `negocio.carpeta_para_abrir` (422 si no
  existe en esta PC) y `server.abrir_en_explorador` (`os.startfile` en Windows). Va arriba del asistente (`pintarCarpeta`).
  En el paso de factura y SII, si hay carpeta, dos listas con sus PDF (`GET .../carpeta/pdfs` → `negocio.pdfs_de_carpeta`,
  carpeta y subcarpetas directas; preelige «fc/factura» y «sii» por el nombre). Al abrir el paso, lo preelegido que todavía
  no está guardado (factura sin número, SII sin datos) se lee y controla solo, y elegir otro de la lista lo lee enseguida
  (`cargarPdfsDeCarpeta` → `leerComprobantesPdf(..., cuales, nota)`): el elegido se lee sin subirlo
  (multipart con `expediente` + `archivo_carpeta` en las mismas rutas `/api/comprobantes/*-pdf`, `negocio.pdf_de_carpeta`
  solo acepta archivos de esa lista). El navegador no deja abrir «Elegir archivo» en una carpeta dada.
- Carga en GDE (paso 7 del trámite): sin carátula (su número lo pone GDE al crear el expediente; el EX va en la
  caratulación). Al final, «Aclaraciones»: hasta `negocio.MAX_ACLARACIONES` (5) números IF o PV en `gde.aclaraciones`
  (lista; `negocio._aclaraciones`). Igual en el editor de la fila de la entrega (columna «Aclar.») y en el paso
  «Documentos» del asistente clásico (que conserva la carátula guardada); el editor es `editorAclaraciones` en `app.js`.
- Firmas: el paso 3 solo baja el CV y su referencia. En «7. Carga en GDE» van la firma del CV (en firma + N°) y, al
  final, la autorización (`tarjetaAutorizacion`: descarga, texto, en firma → EN_FIRMA, N° → FIRMADO vía `gde_fila`); ya
  no hay paso propio de autorización (el cierre es el 9). «Volver a "en proceso de firma"» (`cv_sin_firma`,
  `autorizacion_sin_firma`, con confirmación) quita un N° cargado por error. El cierre siempre deja cargar la constancia
  de contabilización (`gde_fila`); el pase, solo con FIRMADO.
- Remitos en GDE: todos los remitos del expediente van en un solo documento RM. Se carga un solo número (paso 7, fila de
  la entrega «RM remitos», asistente clásico) y se guarda para cada remito en `gde.remitos` (`remitosConRm` /
  `rmDeRemitos` en `app.js`), así lo siguen leyendo el pase (`faltan_if`), lo migrado y la NUMERACIÓN (sin repetirlo).
- Tipo de documento de GDE al lado de cada número (`TIPOS_DOC_GDE` en `app.js`, deducido del id del campo en
  `entradaGde`): factura FACTU (DOCFI), remitos REMIT (RM), autorización PROSA (IF), certificado de validación IFGFC (IF), el resto IFGRA (IF), aclaraciones
  IFGRA (IF) o PV. Si el número no empieza como corresponde, avisa (no bloquea).
- Seguimiento estilo CRM (tablas `comunicacion` y `contacto` en `db.ESQUEMA_SEGUIMIENTO`, aparte del esquema del
  blueprint: `db.TABLAS` sigue con 8; se crean al arrancar). Comunicaciones (`negocio.crear_comunicacion`,
  `resolver_comunicacion`, `anular_comunicacion` con motivo y evento ANULACION; `/api/comunicaciones[...]`): de un
  expediente o generales de un proveedor; con «pendiente de respuesta» quedan PENDIENTE y, pasados `plazo_dias`, salen en
  Inicio (`_alertas_comunicaciones`). Cada comunicación se edita (`editar_comunicacion`, `PUT /api/comunicaciones/<id>`) y
  tiene un hilo de actualizaciones (tabla `comunicacion_actualizacion`, también en `ESQUEMA_SEGUIMIENTO`; enviada, recibida
  o nota interna): `agregar_actualizacion` (`POST .../<id>/actualizaciones`, con `estado` RESUELTA la resuelve y con
  PENDIENTE la reabre), `editar_actualizacion` / `anular_actualizacion` (`/api/comunicaciones/actualizaciones/<id>`, no se
  borran). El recordatorio cuenta desde `ultima_actividad`; en `app.js`: `hiloComunicacion`, `formularioActualizacion`.
  Proveedores: `listar_proveedores`, `ficha_proveedor` (contactos, OC, expedientes,
  comunicaciones), `editar_proveedor` (CUIT, mail, notas), contactos con baja (`activo`, no se borran). La ficha del
  expediente trae `etapas` (`negocio.ETAPAS`, 8) e `instancia` (En proceso, A la firma, Controlado, Firmado, Completo…)
  y `comunicaciones_pendientes`; `listar_expedientes` agrega `avance`, `instancia`, `importe_centavos` y pendientes. En
  `app.js`: `pintarEncabezadoAsistente` (tarjetas, detalles, solapas Trámite/Comunicaciones/Historial con
  `mostrarSolapa`), `panelComunicaciones` (también en Proveedores, Comunicaciones e Inicio), `VISTAS_EXPEDIENTES`,
  `actualizarContadores` (`apiSilenciosa`: `api()` sin avisos) y `buscarGlobal` (N° de expediente, OC 45…, o proveedor).
- OC cerrada (`negocio.oc_cerrada`): cerrada en SAP, o todos sus renglones con cantidad consumidos (saldo 0; en
  centralizadas, por efector). No reclama meses sin validar (calendario y tablero pasan esos meses a «fuera»), no avisa
  que vence ni que se agota, y se marca «Cerrada · consumida» en la lista y la ficha de la OC, el calendario y el tablero
  (`cerrada` en `listar_oc`, `ficha_oc`, `calendario` y `tablero_centralizadas`).
- Mails de Gmail en comunicaciones (`gestor/correo.py`, solo lectura): `buscar_mails` (carpeta «Todos» por la marca
  `\All` de LIST, búsqueda `X-GM-RAW` mandada como literal UTF-8, solo encabezados, los 25 más nuevos) y `leer_mail`
  (uid + Message-ID; `texto_del_mail` saca lo citado; `sentido` ENVIADA si lo mandó la cuenta conectada). Rutas
  `GET /api/correo/mails[?texto=&sap=]` (sin texto, `consulta_de_direcciones` con `negocio.direcciones_de_proveedor`) y
  `GET /api/correo/mails/<uid>`. El servidor lee el mail de Gmail (nunca confía en lo que manda el navegador, que solo
  pasa `mail: {uid, message_id}`) y lo pasa a `crear_comunicacion(datos.mail)` o `negocio.vincular_mail`
  (`POST /api/comunicaciones/<id>/mails`, suma una actualización Mail al hilo con `estado` opcional). Referencias en la
  tabla `comunicacion_mail` (`ESQUEMA_SEGUIMIENTO`; `enlace_gmail` = búsqueda `rfc822msgid:`); anular la actualización
  anula su mail, `desvincular_mail` (`POST /api/comunicaciones/mails/<id>/desvincular`). En `app.js`:
  `abrirDialogoElegirMail`, `mailsVinculados`, `enlaceMail`. En las pruebas, `correo._fabrica_por_defecto` se reemplaza
  por un IMAP falso. En el modo servidor «Solo consulta» no busca ni lee mails (`auth._CONSULTA_NO_LEE`). Urgente: columna `comunicacion.urgente` (sumada a bases viejas por `db.COLUMNAS_AGREGADAS` con
  ALTER TABLE al arrancar), se edita con `editar_comunicacion`; las urgentes abiertas van primero
  (`listar_comunicaciones`), vista «Urgentes» y alerta `comunicacion_urgente` desde el primer día si está PENDIENTE.
- Anotaciones del expediente: solapa «Anotaciones» al lado de «Historial» (`panelAnotaciones` en `app.js`), tabla
  `anotacion` en `db.ESQUEMA_SEGUIMIENTO` (`listar_anotaciones`, `crear_anotacion`, `editar_anotacion` con `resuelta`,
  `anular_anotacion`; `/api/expedientes/<id>/anotaciones`, `/api/anotaciones/<id>[/anular]`). Las importantes abiertas
  (`anotaciones_importantes` en `obtener_expediente` y `listar_expedientes`) muestran el «!» rosa (`signoAtencion`) en la
  solapa, el título y la lista. «Dejar pendiente» / «Reanudar» se movieron a esa solapa (`panelPendiente`); el paso de
  estado solo avisa.
- Quitar la factura cargada por error: «Quitar factura…» en «Factura y SII» (`abrirDialogoQuitarFactura`, con confirmación
  y casilla para quitar también el SII) → `POST /api/expedientes/<id>/factura/quitar` → `negocio.quitar_factura`: vacía
  `datos.factura` y la columna `factura`, historial QUITAR_FACTURA; un CONTROLADO vuelve a BORRADOR (PARA_FACTURAR en
  correctivo) y conserva el EX. No se puede con la factura ya en SAP (`factura_sap_doc`), en firma o después, ni en una entrega.
- Los expedientes no se borran: «Anular expediente» (arriba del asistente, `abrirDialogoAnular`) pide un motivo y llama a
  `POST /api/expedientes/<id>/anular`; queda ANULADO y deja de contar para consumo y controles.
- Consumo a mano: meses ya facturados sin remitos → `datos.consumo_manual` del expediente
  (`negocio.guardar_consumo_manual`, `PUT /api/expedientes/<id>/consumo-manual`); `cantidades_del_expediente` lo usa solo
  si los remitos no tienen cantidades. La ficha de la OC tiene una sola tabla «Renglones y consumo» (`pintarConsumoOC` con los renglones de la ficha: renglón × período, precio unitario con el importe del renglón en un globito `.con-globo`, código/desglose/SAP/reparto en `detallesRenglon`, subrenglones debajo y el lápiz → `editarRenglon`); ya no hay tabla «Renglones» aparte.
- Editar una OC: lápiz (`botonLapiz`) en la ficha (la lista ya no tiene botones en las filas) → ventana `abrirDialogoEditarOC` (campos de
  `CAMPOS_OC_FORM`, `PUT /api/oc/<n>`); la confirmación se muestra dentro de la ventana y la ficha queda en lectura
  (`resumenDatosOC`). Buscar cierra la ficha abierta. La leyenda del CV solo se muestra en centralizadas.
- Gmail «NOTIFICACION OC» (`gestor/correo.py`): IMAP con contraseña de aplicación guardada en `correo.json` al lado
  del config.json de cada PC (`config.cargar_correo` / `guardar_correo`; en .gitignore porque config.json SÍ se versiona;
  usuario, clave_aplicacion, asunto, minutos, revisar_solo; `PUT /api/correo/config` nunca la devuelve).
  Solo lectura: `select(readonly=True)` y `BODY.PEEK`. `correo.revisar` (sin red dentro de transacciones) pide a Gmail los
  mails de los últimos `dias_atras` días (solo `SINCE`: la búsqueda de Gmail es por palabra entera y con tildes, y el asunto
  real es «NOTIFICACIÓN DE OC N° 4500… – …») y compara acá que el asunto EMPIECE con el configurado
  (`correo._asunto_coincide`: sin tildes ni mayúsculas, salteando «de»/«N°», «O.C.» = «OC», y los prefijos RE:/RV:/FW:);
  en un mail con varios PDF, los que no son OC (la disposición «DI-…») quedan DESCARTADO (`_un_pdf_por_oc`); salta los Message-ID ya registrados, guarda cada PDF en `<carpeta de la
  base>/correo_oc/<sha256[:24]>.pdf` y lo registra en `correo_adjunto` (`negocio.registrar_adjuntos_correo`: mail sin PDF
  → ILEGIBLE, mismo PDF ya recibido → DESCARTADO, así no se vuelve a bajar). Hilo `server.programar_correo` (desde
  `app.py`) cada `minutos`; «Buscar mails ahora» → `POST /api/correo/revisar`. La bandeja de Órdenes de compra
  (`pintarBandejaCorreo`) manda los PDF a la misma cola «Confirmar datos (i/n)» (`leerColaPdf`, ítems con `correoId`):
  las rutas `/api/oc/pdf` y `/api/oc/<n>/pdf` aceptan el campo `correo_adjunto` en lugar del archivo, y
  `desde-pdf` / `pdf/aplicar` con `correo_adjunto` lo marcan PROCESADO (`negocio._procesar_adjunto`). Alerta de Inicio
  `oc_por_correo` y contador `oc-correo` en el menú.
- Área a cargo de la OC: `oc_pdf.contactos_entrega` lee «CONTACTO(S) DE ENTREGA» (rótulos «NOMBRE Y APELLIDO:» y
  «CORREO ELECTRÓNICO:»; si no hay, los correos del apartado) → `leido.contactos_entrega`; al crear o aplicar el PDF se
  guardan en `oc_area.contactos` (`_guardar_contactos_oc`). El área se calcula al leer (`area_de_contactos`: primero
  correo, después nombre con todas sus palabras) contra el parámetro `areas_responsables` (sembrado con Mantenimiento;
  se edita en Configuración), así un cambio de responsables rige para todas. `area_manual` la fija a mano («Sin área»
  la saca; "" vuelve a la automática; `PUT /api/oc/<n>/area`). `listar_oc(area=)` filtra; `ficha_oc` trae `area` y
  `areas_disponibles`. Las tablas `oc_area` y `correo_adjunto` están en `db.ESQUEMA_SEGUIMIENTO`.
- Listas unificadas (Expedientes, OC, Entregas, Proveedores, Comunicaciones; Centralizadas comparte la cabecera): `<header class="cabecera-pantalla">` en `index.html` (h1, descripción y acción principal: «+ Nuevo expediente», «Nueva OC (PDF)», «+ Nueva entrega» abre `abrirDialogoNuevaEntrega`, «+ Nueva comunicación» → `nuevaComunicacionGeneral`), filtros en una fila (`.filtros-lista`), `barraLista` (vistas con cuenta, cantidad y exportes) y `tablaLista` / `filaLista` / `celdaPrincipal` (filas de 56px, «N° 6 · PROVEEDOR» u «OC 4500… · PROVEEDOR», en Entregas solo el N°; la fila entera abre y termina en «›»; sin botones adentro; todo en un renglón: la primera columna y el objeto (`td.recorte`) toman su parte del ancho y se cortan con «…», el resto `width: 1%`; la lista de OC no lleva «Renglones»). El Calendario usa el mismo estilo que el tablero de Centralizadas (`tablero-centralizadas`, colores suaves `.cal-<estado>` con letra, referencias abajo) y vistas `VISTAS_CALENDARIO` («HBI/CASPH vigentes» = no centralizadas, centralizadas vigentes, finalizadas = cerrada o vencida, todas; `centralizada` y `finalizada` en cada fila de `negocio.calendario`). Filtros con el botón «Filtros» (ventana `abrirDialogoFiltrosCalendario`: meses desde/hasta —pueden cruzar el año, hasta `negocio.MAX_MESES_CALENDARIO` (36)—, proveedor por SAP o parte de la razón social, área a cargo y tipo) y «Aplicar filtro»; cada filtro queda como etiqueta con × arriba (`pintarFiltrosCalendario`, `calEstado.filtros`). `negocio.calendario(..., desde=, hasta=, proveedor=, area=)` devuelve `meses` y una celda por mes (sin `desde`/`hasta` siguen los 12 de `anio`), `area` en cada fila y `areas`; el Excel del calendario usa los mismos filtros. Estados (`negocio.ESTADOS_CALENDARIO`, mismas letras en el tablero): V validado = salió en una entrega ENVIADA o centralizada con la nota enviada (o estados de cierre migrados), F firmado/completo sin enviar, C en curso (borrador, controlado, en firma), P pendiente con motivo, E sin expediente en plazo, R retrasado, · mes por venir, - no corresponde; sin marcas ● ◆. Vistas de OC en `VISTAS_OC` (vigentes, acciones pendientes, por vencer a 60 días, todas; al buscar con texto se muestra «Todas», salvo que se elija otra vista para esa búsqueda, `ocEstado.vistaBusqueda`, así aparecen también las cerradas o consumidas); los filtros de texto y tipo que no tiene la API se aplican en el navegador (`normalizarBusqueda`). Con un registro abierto la sección lleva `con-ficha` (`modoFicha`): la cabecera queda solo con el título. Arriba de todo, `.barra-arriba`: «‹ Atrás» (`irAtras`, pila `historial` de `lugarActual`: pantalla + expediente/OC/entrega/proveedor abiertos; cada apertura o cierre llama a `notarLugar`; también Alt ←) y «☰ Ocultar menú» (`alternarMenu`, `body.sin-menu`, Ctrl B, recordado en localStorage). El ítem del menú de la pantalla actual va en azul con una rayita a la izquierda.
- Todo archivo nuevo de `web/` se sirve solo si está en `server.ESTATICOS` (lista blanca); nunca desde internet.
- Pantallas agregadas después del blueprint (Tablas, Ayuda, Proveedores, Comunicaciones) se escriben
  `<section aria-labelledby=… id="pantalla-…">`: la prueba de la raíz cuenta las 8 originales.
- Programa viejo abierto después de un `git pull`: los archivos de `web/` se leen en cada pedido pero el Python no. El
  servidor guarda `huella_codigo()` al arrancar y, si cambió en el disco, responde con `X-Gestor-Desactualizado: 1`;
  `api()` muestra un aviso fijo para reiniciar (también ante «Ruta no encontrada»).
- `httpd.shutdown()` se llama desde otro thread (`POST /api/apagar`), nunca desde el que atiende.
- En la prueba de concurrencia las funciones de `multiprocessing` van a nivel de módulo (Windows usa `spawn`).

## Non-negotiable

1. Solo biblioteca estándar: nunca `pip install` ni un paquete de PyPI.
2. Nunca `float` para dinero; centavos `int` o `Decimal`.
3. Ninguna escritura sin `version` y sin `evento` en la misma transacción; nada se borra físicamente (se anula o se excluye).
4. No modificar `plantillas/`, `tests/fixtures/`, `tests/ayudas.py` ni `blueprints/`.
5. No cambiar un golden ni un Verify para que pase el código.
6. No commitear `datos/`, `salidas/` ni bases `.db`.
7. Nunca marcar una tarea como hecha con un gate fallando.
