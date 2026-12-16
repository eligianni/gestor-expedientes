# Gestor de expedientes de pago — instructivo

Programa para las OC, los consumos y los expedientes de pago del HBI y del CASPH. Corre en cada PC con la base
compartida o, instalado en el servidor (`docs/SERVIDOR.md`), cada una entra con su usuario y contraseña.

## Instalar Python

1. Descargar Python 3.10 o superior (recomendado el último 3.x) desde https://www.python.org/downloads/windows/.
2. En el instalador, tildar **Add python.exe to PATH** y elegir **Install Now**. No hace falta instalar nada más.

## Abrir el programa

1. Hacer doble clic en `Iniciar.bat` (en la carpeta del programa).
2. Se abre el navegador en `http://127.0.0.1:8765` (si ese puerto está ocupado, usa el siguiente libre hasta el 8775).
3. Si el programa ya estaba abierto, el doble clic solo vuelve a abrir la pestaña.
4. Para cerrarlo: Configuración → **Cerrar programa**. Cerrar la pestaña no lo apaga.
5. El selector de efector (HBI, CASPH o Ambos), arriba, filtra todas las pantallas.

### Acceso directo en el escritorio, con el ícono del programa

1. Clic derecho en `Iniciar.bat` → **Mostrar más opciones** (Windows 11) → **Enviar a** → **Escritorio (crear acceso directo)**.
2. En el escritorio, clic derecho en el acceso directo → **Propiedades** → **Cambiar icono…** → **Examinar…** y elegir
   `icono.ico`, en la carpeta del programa → **Aceptar** → **Aceptar**.
3. Si querés, renombralo «Gestor de expedientes».

## Dónde está la base

- La base es un único archivo SQLite. Por defecto `datos/expedientes.db`, dentro de la carpeta del programa.
- Para compartirla, las dos PCs apuntan al mismo archivo en la unidad de red (por ejemplo `Z:\Contable\gestor\expedientes.db`):
  Configuración → **Ubicación de la base de datos** → Guardar, y volver a abrir el programa.
- La ruta se guarda en `config.json` de cada PC. Los parámetros compartidos (siglas, destinatarios, límites) están en la base.
- Dos personas pueden trabajar a la vez. Si las dos editan lo mismo, la segunda ve el aviso de que el dato cambió y recarga
  antes de guardar: nunca se pisa el trabajo de la otra.
- Nada se borra: los expedientes se anulan con motivo y las OC se excluyen. Todo cambio queda registrado con usuaria y fecha.

## Copias de seguridad

- Cada vez que se abre el programa se hace una copia de la base en `datos/backups` (o en la carpeta configurada).
  Se conservan las últimas 30.
- Configuración → **Copia de seguridad ahora** hace una copia en el momento (recomendado antes de importar un reporte grande).
- Si al abrir aparece "la base tiene errores", usar **Restaurar última copia** en Inicio y avisar a la otra usuaria.
- Una vez por mes, copiar la carpeta de backups a otro lugar (pendrive o carpeta personal).

## Flujo de un expediente

**Para empezar (una sola vez): migrar el seguimiento en Excel.** En **Importar → Migrar el seguimiento en Excel** elegir la NUMERACIÓN y el seguimiento de remitos (se lee solo la solapa
«HBI 20252026») y tocar **Vista previa**. Se cruzan por N° de factura (o por N° de remito si la factura tiene un error).
Lo que ya salió en una entrega queda Cerrado (o Enviado si no está contabilizado), la hoja de pendientes queda
Pendiente, y los remitos de 2026 sin entrega quedan en Borrador. La tabla «No se importan» dice qué falta (por ejemplo,
una OC que no está: importar antes el z_compras2). Se puede repetir: lo ya migrado no se duplica.

Las listas se usan igual: arriba la acción principal (**+ Nuevo expediente**…), filtros, vistas y la tabla; la fila entera
abre el registro. **‹ Atrás** (Alt ←) vuelve a donde estabas y **☰ Ocultar menú** (Ctrl B) da todo el ancho a la tabla.

1. **Importar** el reporte de OC (Excel de SAP) en Importar. Las OC nuevas aparecen en Órdenes de compra.
2. **PDF de la OC** (una vez por OC, antes de validar). Una OC nueva: **Órdenes de compra → Nueva OC (PDF)**, elegir el PDF,
   revisar los datos en la ventana y **Crear OC**. Una OC que ya está: en su ficha (o con su lápiz de edición), subir el PDF
   digital de la OC (el firmado en GDE) y tocar **Leer y comparar**. El programa toma de ahí el objeto de la contratación,
   el N° GDE del PDF, la CA, la vigencia y, por renglón, la cantidad, la unidad, el precio y los subrenglones (por ejemplo
   1 UP = 3 MES × $ 1.224.990,00), que el reporte de SAP suele traer mal. Muestra lo que cambia y solo se aplica lo
   tildado; el objeto se puede corregir antes de aplicar. Lo aplicado queda como cargado a mano: importar de nuevo el
   reporte de SAP no lo pisa. Si el PDF no se puede leer (por ejemplo, un escaneo), copiar el texto desde el visor de
   PDF y pegarlo en «¿El PDF no se puede leer? Pegá su texto».
3. En **Expedientes → Nuevo expediente**: elegir tipo (común, centralizada, correctivo o pago eventual) y OC.
4. **Remitos**: pegar una línea por remito (`numero;fecha[;fecha de firma]`). El período sale del remito, nunca de la factura.
5. **Factura y SII**: cargar la factura y pegar el texto del SII. Los controles marcan errores (rojo), salvables con nota
   (violeta), avisos y cosas a verificar a mano.
6. **Textos**: copiar carátula, referencias GDE, autorización y textos SAP; descargar el certificado de validación (Word).
7. **Números GDE**: pegar los números de cada documento subido.
8. **Estado**: Borrador → Controlado → En firma → Firmado. El paso a Enviado se hace en **Entregas** (con su CSV de numeración).
   Después: Contabilizado → Cerrado. Si falta algo, Pendiente con motivo y fecha de seguimiento.
- Correctivo: Recibido de Mantenimiento → Informe económico → Devuelto → Para facturar → Controlado (sigue el flujo común).
- Pago eventual: Armado → En Dto. Económico Contable → Devuelto → Contabilizado → Finalizado. Uno por proveedor y año.
- Centralizadas: cargar N° de CV, N° de nota y fecha de envío en la pantalla Centralizadas, y tildar la documentación auditada.
- Servicios del CASPH (AySA y Edenor): panel "Servicios CASPH" en Expedientes.
- **Tablas**: expedientes, órdenes de compra y renglones de OC como planillas. Tocar un encabezado ordena; la fila de
  abajo de los encabezados filtra cada columna (texto que contiene, o `>`, `<`, `>=`, `<=`, `=` y rangos `desde..hasta`
  en montos, cantidades y fechas, como `>=01/08/2026` o `100000..500000`). En **Columnas** se eligen las que se ven;
  **Guardar vista…** guarda columnas, orden y filtros con un nombre (en esta PC). **Exportar a Excel** descarga las
  columnas visibles y todas las filas filtradas, en el mismo orden.
- El **Calendario** (vistas: propias vigentes, centralizadas vigentes, finalizadas, todas): `V` validado (entrega o nota
  enviada), `F` firmado sin enviar, `C` en curso, `P` pendiente con motivo, `E` sin empezar en plazo, `R` retrasado.

### OC que llegan por mail (NOTIFICACION OC)

- Las OC que manda Compras por Gmail con el asunto «NOTIFICACION OC» pueden llegar solas al programa. Se configura una vez
  en cada PC: Configuración → **Correo para las «NOTIFICACION OC»**: la cuenta de Gmail y una **contraseña de aplicación**
  (Google → Seguridad → Verificación en dos pasos → Contraseñas de aplicaciones: da 16 letras). Esa clave queda solo en esa
  PC, no en la base compartida. **Probar ahora** confirma que entra.
- Solo lee el correo (no borra, no mueve ni marca como leído); lo revisa cada 15 minutos y guarda los PDF en `correo_oc`.
- En **Órdenes de compra** aparece la bandeja **OC recibidas por mail**: **Revisar y crear** (OC nueva) o **Comparar** (OC que
  ya está) abren la misma ventana de «Nueva OC» para confirmar los datos; nada se da de alta sin confirmar. **Descartar** la
  saca de la bandeja (el mail sigue en el correo). El mismo PDF reenviado no se repite.
- **Comunicaciones**: **✉ Elegir un mail de Gmail…** (al crear) o **✉ Vincular un mail** (en el hilo) buscan en todo el
  correo, como el buscador de Gmail; el mail queda con **Abrir en Gmail**. **! Urgente** la pone primera y, si queda
  pendiente, sale en Inicio desde el primer día.

### Área a cargo de cada OC

- Sale sola del **Contacto de entrega** del PDF de la OC (correo o nombre de un responsable del área). Los responsables
  se editan en Configuración → **Áreas a cargo de las OC** (por ahora, Mantenimiento); se puede agregar otra área.
- En Órdenes de compra se filtra por **Área a cargo** (también «Sin área»: las que todavía no tienen el PDF cargado) y el
  área aparece como etiqueta. En la ficha, el lápiz al lado del área la cambia a mano si no corresponde.

## Revisión manual por pantalla

Recorrer cada pantalla solo con el teclado (Tab, Mayús+Tab, Enter, Espacio) y mirar: el foco siempre visible (recuadro
azul), que se llegue a todos los botones y campos, que no haya textos en inglés y que los estados digan una letra o
palabra además del color.

- [ ] Inicio: alertas ordenadas por urgencia, cada una con su marca (▲ ■ ●) y enlace al expediente u OC.
- [ ] Calendario: «Filtros» (meses, proveedor, área, tipo) quedan como etiquetas; cada celda se lee con su letra y abre con Enter.
- [ ] Órdenes de compra: búsqueda, ficha con renglones y consumo, edición de objeto, prórroga y marcas; PDF de la OC
  (leer, revisar con las casillas Tomar y aplicar). Tablas: ordenar, filtrar por columna, elegir columnas, guardar una
  vista y exportar a Excel.
- [ ] Expedientes: los 7 pasos del asistente, pendientes arriba, Copiar en cada texto y avisos legibles.
- [ ] Centralizadas: tabla por OC y período, N° de CV y de nota, fecha de envío, checklist y `V` cuando se envió la nota.
- [ ] Entregas: crear, asignar firmados, enviar y descargar el CSV de numeración.
- [ ] Importar: elegir el Excel, ver el resumen (nuevas, modificadas, sin cambios) y el historial de importaciones.
- [ ] Configuración: parámetros compartidos, ruta de la base, copia manual y Cerrar programa.
