/* Gestor de expedientes de pago — interfaz sin framework.
 * Toda llamada a la API pasa por api(). Los datos se insertan con textContent, nunca con innerHTML. */
"use strict";

const MENSAJE_CONFLICTO = "Otra persona guardó cambios en este registro. Recargá para ver la última versión.";

const estado = {
  pantalla: "pantalla-inicio",
  efector: "HBI",
  recargar: null, // función que vuelve a pedir lo que hay en pantalla (botón Recargar ante un 409)
};

// --- Utilidades de DOM ------------------------------------------------------

function el(etiqueta, atributos, ...hijos) {
  const nodo = document.createElement(etiqueta);
  for (const [clave, valor] of Object.entries(atributos || {})) {
    if (valor === null || valor === undefined || valor === false) continue;
    if (clave === "texto") nodo.textContent = valor;
    else if (clave === "clase") nodo.className = valor;
    else if (clave.startsWith("on")) nodo.addEventListener(clave.slice(2), valor);
    else nodo.setAttribute(clave, valor === true ? "" : valor);
  }
  for (const hijo of hijos) {
    if (hijo === null || hijo === undefined || hijo === false) continue;
    nodo.append(hijo instanceof Node ? hijo : document.createTextNode(String(hijo)));
  }
  return nodo;
}

// Filas que se abren con un clic: si se está seleccionando texto (para copiar un número), no se abren.
document.addEventListener("click", (e) => {
  const seleccion = window.getSelection ? String(window.getSelection()) : "";
  if (seleccion && e.target instanceof Element && e.target.closest("tr.fila-clic") && !e.target.closest("button, a, input")) {
    e.stopPropagation();
  }
}, true);

function vaciar(nodo, ...hijos) {
  nodo.replaceChildren(...hijos.filter((h) => h !== null && h !== undefined && h !== false));
}

function cargando(nodo) {
  vaciar(nodo, el("p", { texto: "Cargando…" }));
}

// Columnas de texto largo: van alineadas a la izquierda; todo lo demás, centrado.
const RE_COLUMNA_TEXTO = /proveedor|objeto|descripci|detalle|motivo|referencia|observaci|concepto|aviso|archivo|nombre|problema|raz[oó]n social/i;

function claseColumna(titulo, extra) {
  return [RE_COLUMNA_TEXTO.test(titulo || "") ? "izq" : "", extra || ""].filter(Boolean).join(" ") || null;
}

function tabla(encabezados, filas, clasesColumnas) {
  const thead = el("thead", {}, el("tr", {}, ...encabezados.map((t) => el("th", { scope: "col", clase: claseColumna(t), texto: t }))));
  const tbody = el("tbody", {}, ...filas.map((fila) => el("tr", {},
    ...fila.map((valor, i) => el("td", { clase: claseColumna(encabezados[i], clasesColumnas && clasesColumnas[i]), texto: valor ?? "" })))));
  return el("div", { clase: "tabla-desplazable" }, el("table", {}, thead, tbody));
}

/** Botones Excel, CSV e Imprimir de un exporte (enlaces de descarga; Imprimir abre la vista en otra pestaña). */
function botonesExporte(nombre, parametros, descripcion) {
  const consulta = new URLSearchParams(Object.entries(parametros || {}).filter(([, v]) => v !== "" && v !== null && v !== undefined));
  const ruta = (formato) => "/api/exportes/" + nombre + "." + formato + (consulta.toString() ? "?" + consulta.toString() : "");
  const sufijo = descripcion ? " " + descripcion : "";
  return el("div", { clase: "acciones exportes", role: "group", "aria-label": "Exportar" + sufijo },
    el("a", { clase: "boton secundario", href: ruta("xlsx"), download: "", "aria-label": "Excel" + sufijo, texto: "Excel" }),
    el("a", { clase: "boton secundario", href: ruta("csv"), download: "", "aria-label": "CSV" + sufijo, texto: "CSV" }),
    el("a", { clase: "boton secundario", href: ruta("html"), target: "_blank", rel: "noopener", "aria-label": "Imprimir" + sufijo,
      texto: "Imprimir" }));
}

function formatoFechaHora(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("es-AR", { dateStyle: "short", timeStyle: "short" });
}

// --- Avisos -----------------------------------------------------------------

function mostrarAviso(texto, tipo, accion) {
  const avisos = document.getElementById("avisos");
  const mensaje = el("div", { clase: "mensaje mensaje-" + (tipo || "error"), role: tipo === "error" ? "alert" : null },
    el("p", { texto }));
  if (accion) mensaje.append(el("button", { type: "button", texto: accion.texto, onclick: accion.alHacerClic }));
  mensaje.append(el("button", { type: "button", clase: "secundario", texto: "Cerrar", "aria-label": "Cerrar mensaje",
    onclick: () => mensaje.remove() }));
  avisos.append(mensaje);
  return mensaje;
}

function limpiarAvisos() {
  vaciar(document.getElementById("avisos"));
}

// --- API --------------------------------------------------------------------

/** Llama a la API. Devuelve `datos` o null si hubo error (el error ya se mostró en #avisos). */
/** El programa abierto es anterior a la última actualización (git pull): hay que cerrarlo y volver a abrirlo. */
const TEXTO_PROGRAMA_VIEJO = "El programa abierto es una versión anterior a la actualización: lo que guardes puede fallar. "
  + "Cerrá la ventana negra del programa (todas, si hay más de una), volvé a abrirlo con «python app.py» y usá la pestaña que se abre.";

function avisarProgramaViejo() {
  if (document.getElementById("aviso-programa-viejo")) return;
  document.body.prepend(el("div", { id: "aviso-programa-viejo", clase: "mensaje mensaje-error aviso-fijo", role: "alert" },
    el("p", { texto: TEXTO_PROGRAMA_VIEJO })));
}

// Pedidos en modo silencioso en curso (contadores del menú): si fallan, no muestran avisos.
let pedidosSilenciosos = 0;

// Respuesta cuando no se pudo hablar con el programa (pedidos «crudos» de la sesión).
const SIN_RESPUESTA = { ok: false, error: { codigo: "red", mensaje: "No se pudo comunicar con el servidor." } };

// Pedidos «crudos» en curso (ingreso y cambio de contraseña): api() devuelve la respuesta entera y no muestra avisos.
let pedidosCrudos = 0;

async function apiCrudo(metodo, ruta, cuerpo) {
  pedidosCrudos += 1;
  try {
    return await api(metodo, ruta, cuerpo);
  } finally {
    pedidosCrudos -= 1;
  }
}

async function api(metodo, ruta, cuerpo) {
  const silencioso = pedidosSilenciosos > 0;
  const crudo = pedidosCrudos > 0;
  const opciones = { method: metodo, headers: {} };
  if (cuerpo instanceof FormData) {
    opciones.body = cuerpo;
  } else if (cuerpo !== undefined) {
    opciones.headers["Content-Type"] = "application/json; charset=utf-8";
    opciones.body = JSON.stringify(cuerpo);
  }
  let respuesta;
  let datos;
  try {
    respuesta = await fetch(ruta, opciones);
    datos = await respuesta.json();
  } catch (error) {
    if (crudo) return SIN_RESPUESTA;
    if (!silencioso) mostrarAviso("No se pudo comunicar con el programa. ¿Sigue abierto?", "error");
    return null;
  }
  if (crudo) return datos || SIN_RESPUESTA;
  const codigoError = datos && datos.error && datos.error.codigo;
  if (respuesta.status === 401 && codigoError === "sin_sesion" && ruta !== "/api/sesion/ingresar" && sesionEstado.modo === "servidor") {
    mostrarIngreso("Tu sesión terminó (por inactividad o porque se cerró). Ingresá de nuevo.");
    return null;
  }
  if (respuesta.status === 403 && codigoError === "cambiar_clave") { mostrarCambioClave(true); return null; }
  if (silencioso) return datos && datos.ok === true ? datos.datos : null;
  const rutaDesconocida = respuesta.status === 404 && datos && datos.error && /^Ruta no encontrada/.test(datos.error.mensaje || "");
  if (respuesta.headers.get("X-Gestor-Desactualizado") === "1" || rutaDesconocida) avisarProgramaViejo();
  if (rutaDesconocida) { mostrarAviso(TEXTO_PROGRAMA_VIEJO, "error"); return null; }
  if (respuesta.status === 409) {
    const mensaje = (datos && datos.error && datos.error.mensaje) || MENSAJE_CONFLICTO;
    mostrarAviso(mensaje, "error", {
      texto: "Recargar",
      alHacerClic: () => { limpiarAvisos(); if (estado.recargar) estado.recargar(); },
    });
    return null;
  }
  if (!datos || datos.ok === false) {
    const mensaje = (datos && datos.error && datos.error.mensaje) || ("Error " + respuesta.status);
    mostrarAviso(mensaje, "error");
    return null;
  }
  return datos.ok === true ? datos.datos : datos;
}

// --- Navegación -------------------------------------------------------------

const AL_MOSTRAR = {
  "pantalla-inicio": cargarInicio,
  "pantalla-calendario": cargarCalendario,
  "pantalla-oc": cargarOC,
  "pantalla-expedientes": cargarExpedientes,
  "pantalla-entregas": cargarEntregas,
  "pantalla-importar": cargarImportar,
  "pantalla-configuracion": cargarConfiguracion,
  "pantalla-centralizadas": cargarCentralizadas,
  "pantalla-ayuda": cargarAyuda,
  "pantalla-tablas": cargarTablas,
  "pantalla-proveedores": cargarProveedores,
  "pantalla-comunicaciones": cargarComunicaciones,
};

function mostrarPantalla(id, enfocar) {
  if (!document.getElementById(id)) id = "pantalla-inicio";
  if (id !== "pantalla-tablas") document.body.classList.remove("vista-amplia");
  estado.pantalla = id;
  estado.recargar = AL_MOSTRAR[id] || null;
  for (const seccion of document.querySelectorAll("main > section")) {
    seccion.hidden = seccion.id !== id;
  }
  for (const boton of document.querySelectorAll(".menu button[data-pantalla]")) {
    if (boton.dataset.pantalla === id) boton.setAttribute("aria-current", "page");
    else boton.removeAttribute("aria-current");
  }
  limpiarAvisos();
  if (history.replaceState) history.replaceState(null, "", "#" + id);
  notarLugar();
  if (AL_MOSTRAR[id]) AL_MOSTRAR[id]();
  if (enfocar) {
    const titulo = document.querySelector("#" + id + " h1");
    if (titulo) { titulo.setAttribute("tabindex", "-1"); titulo.focus(); }
  }
}

// «‹ Atrás»: pila de los lugares por los que se pasó (pantalla y, si había, el expediente, la OC, la entrega o el
// proveedor abiertos). Cada apertura o cierre llama a notarLugar(); si el lugar cambió, el anterior queda en la pila.
const historial = [];
const HISTORIAL_MAXIMO = 50;
let lugarPrevio = null;

function lugarActual() {
  const p = estado.pantalla;
  return {
    pantalla: p,
    exp: p === "pantalla-expedientes" && expEstado.exp ? expEstado.exp.id : null,
    paso: expEstado.paso,
    oc: p === "pantalla-oc" && ocEstado.ficha ? ocEstado.ficha.oc.numero : null,
    entrega: p === "pantalla-entregas" ? entEstado.abierta : null,
    prov: p === "pantalla-proveedores" ? provEstado.abierto : null,
  };
}

const claveLugar = (l) => [l.pantalla, l.exp, l.oc, l.entrega, l.prov].join("|");

function notarLugar() {
  const actual = lugarActual();
  if (lugarPrevio && claveLugar(lugarPrevio) !== claveLugar(actual)) {
    historial.push(lugarPrevio);
    if (historial.length > HISTORIAL_MAXIMO) historial.shift();
  }
  lugarPrevio = actual;
  const boton = document.getElementById("nav-atras");
  if (boton) boton.disabled = !historial.length;
}

function irAtras() {
  const lugar = historial.pop();
  if (!lugar) return;
  lugarPrevio = lugar;
  limpiarAvisos();
  if (lugar.pantalla === "pantalla-expedientes") {
    Object.assign(expEstado, { exp: lugar.exp ? { id: lugar.exp } : null, ficha: null, paso: lugar.paso });
  } else if (lugar.pantalla === "pantalla-oc") {
    ocEstado.ficha = lugar.oc ? { oc: { numero: lugar.oc } } : null;
    const detalle = document.getElementById("oc-detalle");
    if (!lugar.oc && detalle) vaciar(detalle);
  } else if (lugar.pantalla === "pantalla-entregas") {
    Object.assign(entEstado, { abierta: lugar.entrega, editando: null, abiertos: new Set() });
  } else if (lugar.pantalla === "pantalla-proveedores") {
    provEstado.abierto = lugar.prov;
  }
  mostrarPantalla(lugar.pantalla, true);
}

/** Oculta o muestra el menú lateral (la tabla usa todo el ancho); queda recordado en esta PC. */
function alternarMenu(ocultar) {
  const oculto = document.body.classList.toggle("sin-menu", ocultar);
  const boton = document.getElementById("nav-menu");
  boton.textContent = oculto ? "☰ Mostrar menú" : "☰ Ocultar menú";
  boton.setAttribute("aria-pressed", oculto ? "true" : "false");
  boton.title = (oculto ? "Mostrar" : "Ocultar") + " el menú lateral (Ctrl B)";
  try { localStorage.setItem("gestor.menuOculto", oculto ? "1" : "0"); } catch (error) { /* sin localStorage */ }
}

function iniciarBarraArriba() {
  document.getElementById("nav-atras").addEventListener("click", irAtras);
  document.getElementById("nav-menu").addEventListener("click", () => alternarMenu());
  let oculto = false;
  try { oculto = localStorage.getItem("gestor.menuOculto") === "1"; } catch (error) { /* nada */ }
  if (oculto) alternarMenu(true);
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "b") { e.preventDefault(); alternarMenu(); }
    else if (e.altKey && e.key === "ArrowLeft" && !document.querySelector("dialog[open]")) { e.preventDefault(); irAtras(); }
  });
}

function iniciarNavegacion() {
  for (const boton of document.querySelectorAll(".menu button[data-pantalla]")) {
    boton.addEventListener("click", () => mostrarPantalla(boton.dataset.pantalla, true));
  }
  iniciarBarraArriba();
  const inicial = (location.hash || "").slice(1);
  mostrarPantalla(inicial.startsWith("pantalla-") ? inicial : "pantalla-inicio", false);
}

function iniciarEfector() {
  const selector = document.getElementById("selector-efector");
  try {
    const guardado = localStorage.getItem("gestor.efector");
    if (guardado && ["HBI", "CASPH", "Ambos"].includes(guardado)) estado.efector = guardado;
  } catch (error) { /* sin localStorage: queda HBI */ }
  selector.value = estado.efector;
  selector.addEventListener("change", () => {
    estado.efector = selector.value;
    try { localStorage.setItem("gestor.efector", estado.efector); } catch (error) { /* nada */ }
    if (estado.recargar) estado.recargar();
  });
}

// --- Inicio -----------------------------------------------------------------

// Urgencia: ícono y palabra, además del color.
const URGENCIAS = { 1: ["▲", "Urgente"], 2: ["■", "Atención"], 3: ["●", "Para mirar"] };

async function cargarInicio() {
  const contenedor = document.getElementById("inicio-estado");
  cargando(contenedor);
  const salud = await api("GET", "/api/salud"); // única ruta sin sobre: api() la devuelve tal cual
  if (!salud) { vaciar(contenedor); return; }
  if (salud.db !== "ok") {
    vaciar(contenedor, el("div", { clase: "mensaje mensaje-error", role: "alert" },
      el("p", { texto: "No se pudo abrir la base de datos. Revisá la ubicación en Configuración." })));
    return;
  }
  const [base, alertas] = [await api("GET", "/api/base/estado"), await api("GET", "/api/inicio/alertas")];
  if (!base || !alertas) { vaciar(contenedor); return; }
  const partes = [];
  const errorBase = alertas.find((a) => a.tipo === "base_con_errores");
  if (errorBase) {
    partes.push(el("div", { clase: "mensaje mensaje-error", role: "alert" },
      el("p", { texto: errorBase.mensaje }),
      el("button", { type: "button", texto: "Restaurar última copia", onclick: restaurarUltimaCopia })));
  }
  const resto = alertas.filter((a) => a.tipo !== "base_con_errores");
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const [expedientes, comunicaciones] = [await api("GET", "/api/expedientes?" + parametros.toString()) || [],
    await api("GET", "/api/comunicaciones?" + parametros.toString()) || []];
  const enCurso = expedientes.filter((x) => !ESTADOS_TERMINADOS.has(x.estado) && x.estado !== "ANULADO");
  const kpi = (numero, rotulo, alHacerClic, tono) => el("button", { type: "button", clase: "kpi" + (tono ? " kpi-" + tono : ""), onclick: alHacerClic },
    el("span", { clase: "kpi-numero", texto: String(numero) }), el("span", { clase: "kpi-rotulo", texto: rotulo }));
  const irAVista = (vista) => () => { expEstado.vista = vista; expEstado.exp = null; mostrarPantalla("pantalla-expedientes", true); };
  const sinResponder = comunicaciones.filter((c) => c.estado === "PENDIENTE").length;
  partes.push(el("div", { clase: "kpis" },
    kpi(enCurso.length, "Expedientes en curso", irAVista("en_curso")),
    kpi(expedientes.filter(VISTAS_EXPEDIENTES[1][2]).length, "A la firma", irAVista("a_la_firma")),
    kpi(expedientes.filter(VISTAS_EXPEDIENTES[2][2]).length, "Listos para entregar", irAVista("para_entregar")),
    kpi(sinResponder, "Consultas sin responder", () => { comEstado.filtro = "PENDIENTE"; mostrarPantalla("pantalla-comunicaciones", true); },
      sinResponder ? "aviso" : null)));
  const paraHoy = el("div", { clase: "panel" }, el("h2", { clase: "titulo-chico", texto: "Para hoy" }),
    resto.length ? el("p", { clase: "texto-suave", texto: [1, 2, 3].map((u) => [u, resto.filter((a) => a.urgencia === u).length])
      .filter(([, n]) => n).map(([u, n]) => n + " " + URGENCIAS[u][1].toLowerCase()).join(" · ") }) : null,
    resto.length ? el("ul", { clase: "lista-alertas" }, ...resto.slice(0, ALERTAS_A_LA_VISTA).map(itemAlerta))
      : el("p", { clase: "texto-suave", texto: "No hay nada pendiente: todo al día." }),
    resto.length > ALERTAS_A_LA_VISTA ? el("details", { clase: "detalle-controles" },
      el("summary", { texto: "Ver " + (resto.length - ALERTAS_A_LA_VISTA) + " más" }),
      el("ul", { clase: "lista-alertas" }, ...resto.slice(ALERTAS_A_LA_VISTA).map(itemAlerta))) : null);
  const recientes = el("div", { clase: "panel" }, el("h2", { clase: "titulo-chico", texto: "Comunicaciones recientes" }),
    comunicaciones.length ? el("ol", { clase: "linea-tiempo" }, ...comunicaciones.slice(0, 6).map((c) => itemComunicacion(c,
      { recargar: cargarInicio, conContexto: true })))
      : el("p", { clase: "texto-suave", texto: "Todavía no hay comunicaciones registradas." }),
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Ver todas",
      onclick: () => { comEstado.filtro = ""; mostrarPantalla("pantalla-comunicaciones", true); } })));
  partes.push(el("div", { clase: "grilla-inicio" }, paraHoy, recientes));
  partes.push(el("p", { clase: "texto-suave", texto: "Usuario: " + salud.usuario + " · " + (base.ultimo_backup
    ? "Última copia de seguridad: " + base.ultimo_backup
    : "Todavía no hay copias de seguridad.") }));
  vaciar(contenedor, ...partes);
  actualizarContadores();
}

function itemAlerta(alerta) {
  const [icono, palabra] = URGENCIAS[alerta.urgencia] || ["●", "Para mirar"];
  const acciones = [];
  if (alerta.tipo === "oc_por_correo") {
    acciones.push(el("button", { type: "button", clase: "secundario", texto: "Revisar OC del mail",
      onclick: () => { ocEstado.ficha = null; mostrarPantalla("pantalla-oc", true); } }));
  } else if (alerta.tipo === "comunes_de_centralizadas") {
    acciones.push(el("button", { type: "button", clase: "secundario", texto: "Ir a Centralizadas",
      onclick: () => mostrarPantalla("pantalla-centralizadas", true) }));
  } else if (alerta.tipo === "comunicacion_sin_responder" || alerta.tipo === "comunicacion_urgente") {
    acciones.push(el("button", { type: "button", clase: "secundario", texto: alerta.expediente_id ? "Responder" : "Ver comunicaciones",
      onclick: () => (alerta.expediente_id ? irAExpedienteComunicaciones(alerta.expediente_id)
        : (comEstado.filtro = "PENDIENTE", mostrarPantalla("pantalla-comunicaciones", true))) }));
  } else if (alerta.expediente_id) {
    acciones.push(el("button", { type: "button", clase: "secundario", texto: "Abrir expediente " + alerta.expediente_id,
      onclick: () => { expEstado.exp = { id: alerta.expediente_id }; expEstado.paso = 7; mostrarPantalla("pantalla-expedientes", true); } }));
  } else if (alerta.oc) {
    acciones.push(el("button", { type: "button", clase: "secundario", texto: "Ver OC " + alerta.oc,
      onclick: () => { ocEstado.ficha = { oc: { numero: alerta.oc } }; mostrarPantalla("pantalla-oc", true); } }));
  }
  return el("li", { clase: "alerta urgencia-" + alerta.urgencia },
    el("span", { clase: "urgencia" }, el("span", { "aria-hidden": "true", texto: icono + " " }), palabra),
    el("span", { clase: "alerta-mensaje", texto: alerta.mensaje }),
    ...acciones);
}

async function restaurarUltimaCopia() {
  if (!window.confirm("¿Restaurar la última copia de seguridad? Se pierden los cambios posteriores a esa copia.")) return;
  const datos = await api("POST", "/api/base/restaurar", {});
  if (datos) {
    mostrarAviso("Se restauró la copia " + datos.restaurado + ".", "exito");
    cargarInicio();
  }
}

// --- Importar ---------------------------------------------------------------

const ETIQUETAS_DESCARTE = {
  sin_oc: "Sin N° de OC (vacías o subtotales)",
  partida: "Partida excluida (honorarios)",
  centro: "Centro de otro efector",
  exclusion_manual: "Exclusión manual (SAP u OC)",
};

const importar = { vistaPrevia: null, archivo: null, efector: null };

function formularioImportacion() {
  const archivo = document.getElementById("importar-archivo").files[0];
  const efector = document.getElementById("importar-efector").value;
  if (!archivo) {
    mostrarAviso("Elegí el archivo z_compras2 (.xlsx) a importar.", "error");
    return null;
  }
  const datos = new FormData();
  datos.append("efector", efector);
  datos.append("archivo", archivo, archivo.name);
  return { datos, archivo, efector };
}

function pintarInforme(informe, confirmado) {
  const contenedor = document.getElementById("importar-resultado");
  const partes = [el("h2", { texto: confirmado ? "Importación realizada" : "Vista previa" })];
  const filas = [["Filas del reporte", informe.filas]];
  for (const [motivo, etiqueta] of Object.entries(ETIQUETAS_DESCARTE)) {
    filas.push(["Descartadas: " + etiqueta, informe.descartes[motivo]]);
  }
  filas.push(
    ["Quedan", informe.quedan],
    ["OC distintas", informe.oc_distintas],
    ["Posiciones repetidas en el reporte", informe.duplicados],
    [confirmado ? "Renglones nuevos" : "Renglones nuevos (a crear)", informe.altas],
    [confirmado ? "Renglones actualizados" : "Renglones que cambian", informe.actualizadas],
    ["Renglones sin cambios", informe.sin_cambios],
  );
  partes.push(tabla(["Concepto", "Cantidad"], filas, [null, "numero"]));

  if (informe.avisos.length) {
    partes.push(el("h3", { texto: "Avisos" }));
    partes.push(el("ul", { clase: "lista-avisos" }, ...informe.avisos.map((a) => el("li", { texto: a }))));
  }
  if (informe.errores.length) {
    partes.push(el("h3", { texto: "Filas con errores (no se importan)" }));
    partes.push(tabla(["Fila", "OC", "Problema"], informe.errores.map((e) => [e.fila, e.oc, e.mensaje]), ["numero"]));
  }
  if (informe.cambios.length) {
    partes.push(el("h3", { texto: "Cambios contra lo que ya estaba cargado" }));
    partes.push(tabla(["OC", "Posición", "Campo", "Antes", "Después"],
      informe.cambios.map((c) => [c.oc, c.pos ?? "", c.campo, c.antes ?? "", c.despues ?? ""])));
  }
  vaciar(contenedor, el("div", { clase: "panel" }, ...partes));
}

async function vistaPreviaImportacion(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const formulario = formularioImportacion();
  if (!formulario) return;
  const botonConfirmar = document.getElementById("importar-confirmar");
  botonConfirmar.disabled = true;
  const contenedor = document.getElementById("importar-resultado");
  cargando(contenedor);
  const informe = await api("POST", "/api/importar/vista-previa", formulario.datos);
  if (!informe) { vaciar(contenedor); return; }
  importar.vistaPrevia = informe;
  importar.archivo = formulario.archivo;
  importar.efector = formulario.efector;
  pintarInforme(informe, false);
  botonConfirmar.disabled = false;
}

async function confirmarImportacion() {
  limpiarAvisos();
  const formulario = formularioImportacion();
  if (!formulario) return;
  if (formulario.archivo !== importar.archivo || formulario.efector !== importar.efector) {
    mostrarAviso("Cambiaste el archivo o el efector: volvé a hacer la vista previa antes de confirmar.", "aviso");
    document.getElementById("importar-confirmar").disabled = true;
    return;
  }
  const botonConfirmar = document.getElementById("importar-confirmar");
  botonConfirmar.disabled = true;
  const informe = await api("POST", "/api/importar/confirmar", formulario.datos);
  if (!informe) { botonConfirmar.disabled = false; return; }
  pintarInforme(informe, true);
  mostrarAviso("Importación realizada: " + informe.altas + " renglones nuevos y " + informe.actualizadas + " actualizados.", "exito");
  importar.vistaPrevia = null;
  cargarHistorial();
}

async function cargarHistorial() {
  const contenedor = document.getElementById("importar-historial");
  cargando(contenedor);
  const lista = await api("GET", "/api/importaciones");
  if (!lista) { vaciar(contenedor); return; }
  if (!lista.length) {
    vaciar(contenedor, el("p", { clase: "texto-suave", texto: "Todavía no se importó ningún reporte." }));
    return;
  }
  vaciar(contenedor, tabla(["Fecha", "Archivo", "Efector", "Usuario"],
    lista.map((i) => [formatoFechaHora(i.fecha), i.archivo, i.efector, i.usuario])));
}

function cargarImportar() {
  const selectorEfector = document.getElementById("importar-efector");
  if (estado.efector === "HBI" || estado.efector === "CASPH") selectorEfector.value = estado.efector;
  cargarHistorial();
}

function iniciarImportar() {
  document.getElementById("form-importar").addEventListener("submit", vistaPreviaImportacion);
  document.getElementById("importar-confirmar").addEventListener("click", confirmarImportacion);
  document.getElementById("importar-efector").addEventListener("change", () => {
    document.getElementById("importar-confirmar").disabled = true;
  });
  document.getElementById("importar-archivo").addEventListener("change", () => {
    document.getElementById("importar-confirmar").disabled = true;
  });
  document.getElementById("form-migracion").addEventListener("submit", (e) => { e.preventDefault(); enviarMigracion(false); });
  document.getElementById("migracion-confirmar").addEventListener("click", () => enviarMigracion(true));
  for (const id of ["migracion-numeracion", "migracion-remitos"]) {
    document.getElementById(id).addEventListener("change", () => { document.getElementById("migracion-confirmar").disabled = true; });
  }
}

// --- Migración del seguimiento en Excel (NUMERACIÓN + solapa de remitos) ------------------------------------

function formularioMigracion() {
  const numeracion = document.getElementById("migracion-numeracion").files[0];
  const remitos = document.getElementById("migracion-remitos").files[0];
  if (!numeracion || !remitos) {
    mostrarAviso("Elegí los dos archivos: la NUMERACIÓN y el seguimiento de remitos.", "error");
    return null;
  }
  const datos = new FormData();
  datos.append("numeracion", numeracion, numeracion.name);
  datos.append("remitos", remitos, remitos.name);
  return datos;
}

async function enviarMigracion(confirmar) {
  limpiarAvisos();
  const datos = formularioMigracion();
  if (!datos) return;
  if (confirmar && !confirm("¿Crear los expedientes de la vista previa? Se puede repetir: lo ya migrado no se duplica.")) return;
  const destino = document.getElementById("migracion-resultado");
  cargando(destino);
  const informe = await api("POST", "/api/importar/seguimiento/" + (confirmar ? "confirmar" : "vista-previa"), datos);
  if (!informe) { vaciar(destino); return; }
  pintarMigracion(informe, confirmar);
  document.getElementById("migracion-confirmar").disabled = confirmar || !informe.resumen.expedientes;
  if (confirmar) {
    mostrarAviso("Migración hecha: " + informe.resumen.creados + " expedientes creados.", "exito");
    cargarHistorial();
  }
}

function pintarMigracion(informe, confirmado) {
  const r = informe.resumen;
  const estados = Object.entries(r.por_estado).map(([e, n]) => (ESTADOS_TEXTO[e] || e) + ": " + n).join(" · ");
  const partes = [
    el("h3", { texto: confirmado ? "Migración realizada" : "Vista previa de la migración" }),
    tabla(["Concepto", "Cantidad"], [
      [confirmado ? "Expedientes creados" : "Expedientes a crear", confirmado ? r.creados : r.expedientes],
      ["Por estado", estados || "—"],
      ["Ya estaban en el gestor (no se duplican)", r.ya_existentes],
      ["Remitos", r.remitos],
      ["Con cantidades por renglón deducidas", r.con_cantidades],
      ["Entregas nuevas", r.entregas_nuevas],
      ["Filas que no se importan", r.no_importados],
    ], [null, "numero"]),
  ];
  if (informe.hojas_ignoradas.length) {
    partes.push(el("p", { clase: "texto-suave", texto: "Hojas que no se leen: " + informe.hojas_ignoradas.join(", ") + "." }));
  }
  if (informe.no_importados.length) {
    partes.push(el("h4", { texto: "No se importan" }),
      tabla(["Origen", "Fila", "Detalle", "Motivo"], informe.no_importados.map((x) => [x.origen, x.fila, x.detalle, x.motivo])));
  }
  const filas = informe.expedientes.map((p) => [
    p.origen, p.entrega ?? "—", p.oc || "—", p.razon_social, p.periodo, p.factura || "—",
    p.centavos !== null && p.centavos !== undefined ? formatoPesos(p.centavos) : "—",
    p.ya_existe ? "Ya existe (N° " + p.ya_existe + ")" : (ESTADOS_TEXTO[p.estado] || p.estado),
    p.remitos.join(" / ") || "—",
    p.items.map((i) => "Rgl. " + i.pos + ": " + i.cantidad).join(", ") || "—",
    p.avisos.join(" "),
  ]);
  partes.push(el("h4", { texto: "Expedientes" }),
    tabla(["Origen", "Entrega", "OC", "Proveedor", "Período", "Factura", "Importe $", "Estado", "Remitos", "Cantidades", "Avisos"],
      filas, [null, "numero", null, null, null, null, "numero"]));
  vaciar(document.getElementById("migracion-resultado"), el("div", { clase: "panel" }, ...partes));
}

// --- Montos (sin float: todo en centavos enteros) ---------------------------

function formatoPesos(centavos) {
  if (centavos === null || centavos === undefined || centavos === "") return "";
  const negativo = centavos < 0;
  const absoluto = Math.abs(Math.trunc(centavos));
  const pesos = Math.floor(absoluto / 100).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  const resto = String(absoluto % 100).padStart(2, "0");
  return (negativo ? "-" : "") + pesos + "," + resto;
}

/** "1.224.990,50" o "1224990.50" → 122499050; "" → null; inválido → NaN. */
function pesosACentavos(texto) {
  let t = String(texto ?? "").trim().replace(/\$|\s/g, "");
  if (!t) return null;
  if (t.includes(",")) t = t.replace(/\./g, "").replace(",", ".");
  const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(t);
  if (!m) return NaN;
  return Number(m[1]) * 100 + Number((m[2] || "0").padEnd(2, "0"));
}

function campoFormulario(id, etiqueta, control, ayuda) {
  control.id = id;
  const partes = [el("label", { for: id, texto: etiqueta }), control];
  if (ayuda) {
    control.setAttribute("aria-describedby", id + "-ayuda");
    partes.push(el("p", { id: id + "-ayuda", clase: "texto-suave", texto: ayuda }));
  }
  return el("div", { clase: "campo" }, ...partes);
}

function entrada(valor, atributos) {
  const nodo = el("input", Object.assign({ type: "text" }, atributos || {}));
  nodo.value = valor ?? "";
  return nodo;
}

function selector(valor, opciones) {
  const nodo = el("select", {}, ...opciones.map(([v, t]) => el("option", { value: v, texto: t })));
  nodo.value = valor ?? opciones[0][0];
  return nodo;
}

function casilla(id, etiqueta, marcada) {
  const control = el("input", { type: "checkbox", id });
  control.checked = !!marcada;
  return el("div", { clase: "campo campo-casilla" }, control, el("label", { for: id, texto: etiqueta }));
}

// --- Objeto con su artículo (chiquito, a la izquierda: «al servicio de…») -------------------------------------

const OPCIONES_ARTICULO = [["al", "al"], ["a la", "a la"], ["a los", "a los"], ["a las", "a las"]];

/** Campo «Objeto» con el selector de artículo a la izquierda, en el orden en que se lee en la autorización. */
function campoObjeto(idArticulo, idObjeto, articulo, objeto, etiqueta, ayuda) {
  const sel = selector(articulo || "al", OPCIONES_ARTICULO);
  sel.id = idArticulo;
  sel.className = "selector-articulo";
  sel.setAttribute("aria-label", "Artículo del objeto (sale solo según el objeto)");
  sel.title = "Artículo: «a la» si dice adquisición o provisión, «al» si dice servicio.";
  const texto = entrada(objeto || "", { id: idObjeto, clase: "entrada-objeto" });
  const partes = [el("label", { for: idObjeto, texto: etiqueta }), el("div", { clase: "objeto-con-articulo" }, sel, texto)];
  if (ayuda) partes.push(ayuda);
  return el("div", { clase: "campo campo-ancho" }, ...partes);
}

/** Ícono de PDF (SVG armado con el DOM, sin innerHTML). */
function iconoPdf() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", "18"], ["height", "18"], ["aria-hidden", "true"], ["focusable", "false"]]) svg.setAttribute(k, v);
  const hoja = document.createElementNS(ns, "path");
  hoja.setAttribute("d", "M6 2h8l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zm7 1.5V8h4.5");
  hoja.setAttribute("fill", "none"); hoja.setAttribute("stroke", "currentColor"); hoja.setAttribute("stroke-width", "1.8");
  hoja.setAttribute("stroke-linejoin", "round");
  const texto = document.createElementNS(ns, "text");
  texto.setAttribute("x", "12"); texto.setAttribute("y", "17.5"); texto.setAttribute("text-anchor", "middle");
  texto.setAttribute("font-size", "6.5"); texto.setAttribute("font-weight", "700"); texto.setAttribute("fill", "currentColor");
  texto.textContent = "PDF";
  svg.append(hoja, texto);
  return svg;
}

// --- Órdenes de compra -------------------------------------------------------

const ocEstado = { ficha: null, vista: "vigentes" };

// --- Listas: piezas comunes (cabecera en index.html, barra de vistas y tabla pareja con la fila entera clicable) ------

/** Barra de una lista: vistas [[clave, texto, cuenta]], la cantidad que se ve y, si hay, los botones de exporte. */
function barraLista(vistas, actual, alElegir, cuenta, exportes, rotulo) {
  return el("div", { clase: "barra-lista" },
    vistas ? el("div", { clase: "vistas", role: "tablist", "aria-label": rotulo || "Vistas" }, ...vistas.map(([clave, texto, n]) =>
      el("button", { type: "button", role: "tab", clase: "vista", "aria-selected": clave === actual ? "true" : "false",
        onclick: () => alElegir(clave) }, texto, n === undefined ? null : el("span", { clase: "vista-cuenta", texto: String(n) })))) : null,
    cuenta ? el("span", { clase: "cuenta-lista", texto: cuenta }) : null,
    exportes || null);
}

/** Tabla de lista: encabezados [texto, clase]; al final, la columna «›» que indica que la fila se abre. */
function tablaLista(encabezados, filas) {
  return el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-lista" },
    el("thead", {}, el("tr", {}, ...encabezados.map(([t, cl]) => el("th", { scope: "col", clase: cl || null, texto: t })),
      el("th", { scope: "col" }, el("span", { clase: "solo-lectores", texto: "Abrir" })))),
    el("tbody", {}, ...filas)));
}

/** Fila que se abre con un clic en cualquier parte (salvo si se está seleccionando texto para copiar). */
function filaLista(abrir, ...celdas) {
  return el("tr", { clase: "fila-clic", onclick: abrir }, ...celdas, el("td", { clase: "ir", "aria-hidden": "true", texto: "›" }));
}

/** Primera columna: «OC 4500… · PROVEEDOR» o «N° 6 · PROVEEDOR»; el enlace es lo que se enfoca con el teclado. */
function celdaPrincipal(texto, etiqueta, secundario, abrir, ...extra) {
  return el("td", { clase: "izq principal", title: secundario ? texto + " · " + secundario : null },
    el("button", { type: "button", clase: "enlace", texto, "aria-label": etiqueta, onclick: (e) => { e.stopPropagation(); abrir(); } }),
    secundario ? el("span", { clase: "sec", texto: " · " + secundario }) : null, ...extra);
}

const cuentaDe = (n, uno, varios) => n + " " + (n === 1 ? uno : varios);

function contenedorOC() {
  const seccion = document.getElementById("pantalla-oc");
  let raiz = document.getElementById("oc-raiz");
  if (!raiz) {
    const archivo = el("input", { type: "file", id: "oc-nueva-archivo", accept: "application/pdf,.pdf", multiple: true, hidden: true,
      "aria-label": "PDF de las OC nuevas (podés elegir varios)",
      onchange: (e) => { const archivos = Array.from(e.target.files); e.target.value = ""; if (archivos.length) procesarPdfsOC(archivos); } });
    vaciar(document.getElementById("oc-acciones"),
      el("button", { type: "button", clase: "secundario", texto: "Sin PDF: cargar a mano", title: "Para las OC escaneadas", onclick: mostrarAltaOC }),
      el("button", { type: "button", id: "oc-nueva", "aria-label": "Nueva OC desde su PDF",
        title: "Elegí uno o varios PDF de OC", onclick: () => archivo.click() }, iconoPdf(), "Nueva OC (PDF)"),
      archivo);
    const buscar = entrada("", { id: "oc-buscar", type: "search", placeholder: "N° de OC, SAP, proveedor u objeto", autocomplete: "off" });
    const tipo = Object.assign(selector("", [["", "Todos"], ["SERVICIO", "Servicio"], ["BIEN", "Bien"], ["PROVISION", "Provisión"]]),
      { id: "oc-tipo", onchange: () => cerrarFichaOC() });
    const filtros = el("form", { clase: "panel filtros-lista", id: "oc-filtros", novalidate: true,
      onsubmit: (e) => { e.preventDefault(); cerrarFichaOC(); } },
      el("div", { clase: "campo campo-buscar" }, el("label", { for: "oc-buscar", texto: "Buscar" }), buscar),
      el("div", { clase: "campo" }, el("label", { for: "oc-area", texto: "Área a cargo" }),
        Object.assign(selector("", [["", "Todas"]]), { id: "oc-area", onchange: () => cerrarFichaOC() })),
      el("div", { clase: "campo" }, el("label", { for: "oc-tipo", texto: "Tipo" }), tipo),
      casilla("oc-excluidas", "Mostrar excluidas", false),
      el("button", { type: "submit", texto: "Buscar" }));
    raiz = el("div", { id: "oc-raiz" }, filtros, el("div", { id: "oc-correo" }), el("div", { id: "oc-detalle" }),
      el("div", { id: "oc-lista" }));
    seccion.append(raiz);
    cargarOpcionesArea();
  }
  return raiz;
}

function cargarOC() {
  contenedorOC();
  if (ocEstado.ficha) {
    abrirFichaOC(ocEstado.ficha.oc.numero);
  } else {
    listarOC();
  }
}

// Vistas de la lista de OC: [clave, título, filtro]. «Vigentes»: no cerradas y con la vigencia sin terminar (los bienes, hasta
// que se consumen); «Por vencer»: terminan en los próximos 60 días.
const VISTAS_OC = [
  ["vigentes", "Vigentes", (oc, hoy) => !oc.cerrada && !oc.cerrada_sap && (oc.tipo === "BIEN" || !oc.vig_hasta || oc.vig_hasta >= hoy)],
  ["pendientes", "Acciones pendientes", (oc) => !oc.excluida && faltantesOC(oc).length > 0],
  ["por_vencer", "Por vencer", (oc, hoy, limite) => !oc.cerrada && !oc.cerrada_sap && oc.tipo !== "BIEN" && Boolean(oc.vig_hasta)
    && oc.vig_hasta >= hoy && oc.vig_hasta <= limite],
  ["todas", "Todas", () => true],
];

async function listarOC() {
  contenedorOC();
  modoFicha("pantalla-oc", Boolean(ocEstado.ficha));
  const lista = document.getElementById("oc-lista");
  lista.hidden = Boolean(ocEstado.ficha);  // con la ficha abierta, la lista queda oculta
  cargando(lista);
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const texto = document.getElementById("oc-buscar").value.trim();
  if (texto) parametros.set("q", texto);
  if (document.getElementById("oc-excluidas").checked) parametros.set("excluidas", "1");
  const area = document.getElementById("oc-area").value;
  if (area) parametros.set("area", area);
  const tipo = document.getElementById("oc-tipo").value;
  pintarBandejaCorreo();
  const todas = await api("GET", "/api/oc?" + parametros.toString());
  if (!todas) { vaciar(lista); return; }
  const ocs = tipo ? todas.filter((oc) => oc.tipo === tipo) : todas;
  if (!ocs.length) {
    vaciar(lista, el("p", { clase: "texto-suave", texto: texto || area || tipo
      ? "No hay OC que coincidan con la búsqueda."
      : "Todavía no hay OC. Importá un z_compras2 desde la pantalla Importar." }));
    return;
  }
  const hoy = hoyIso();
  const limite = new Date(Date.now() + 60 * 86400000).toISOString().slice(0, 10);
  // Al buscar se muestran todas (también las cerradas o consumidas), salvo que se elija otra vista para esa búsqueda;
  // y si la vista elegida queda vacía pero hay OC que coinciden, también se muestran todas.
  const elegida = texto && ocEstado.vistaBusqueda !== texto ? "todas" : ocEstado.vista;
  let vista = VISTAS_OC.find(([clave]) => clave === elegida) || VISTAS_OC[0];
  if (texto && !ocs.some((oc) => vista[2](oc, hoy, limite))) vista = VISTAS_OC.find(([clave]) => clave === "todas");
  const visibles = ocs.filter((oc) => vista[2](oc, hoy, limite));
  const ambos = estado.efector === "Ambos";
  const filas = visibles.map((oc) => {
    const abrir = () => abrirFichaOC(oc.numero);
    return filaLista(abrir,
      celdaPrincipal("OC " + oc.numero, "Ver la OC " + oc.numero, oc.razon_social, abrir),
      ambos ? el("td", { texto: (oc.efectores && oc.efectores.length ? oc.efectores : [oc.efector]).join(" · ") }) : null,
      el("td", { texto: TIPOS_OC_TEXTO[oc.tipo] || oc.tipo }),
      el("td", { clase: "izq recorte", title: oc.objeto || null, texto: oc.objeto || "—" }),
      el("td", { clase: "sin-corte", texto: vigenciaCorta(oc) }),
      el("td", { clase: "numero sin-corte", texto: formatoPesos(oc.importe_centavos) }),
      el("td", { clase: "col-etiquetas" }, observacionesOC(oc)));
  });
  const encabezados = [["OC", "izq"], ambos ? ["Efector"] : null, ["Tipo"], ["Objeto", "izq"], ["Vigencia"], ["Importe $"],
    ["Observaciones", "col-etiquetas"]].filter(Boolean);
  vaciar(lista,
    barraLista(VISTAS_OC.map(([clave, titulo, filtro]) => [clave, titulo, ocs.filter((oc) => filtro(oc, hoy, limite)).length]), vista[0],
      (clave) => { ocEstado.vista = clave; ocEstado.vistaBusqueda = texto; listarOC(); }, cuentaDe(visibles.length, "OC", "OC"),
      botonesExporte("seguimiento-oc", { efector: ambos ? "" : estado.efector, q: texto }, "del seguimiento de OC"), "Vistas de OC"),
    visibles.length ? tablaLista(encabezados, filas) : el("p", { clase: "texto-suave", texto: "No hay OC en esta vista." }));
}

const TIPOS_OC_TEXTO = { SERVICIO: "Servicio", BIEN: "Bien", PROVISION: "Provisión" };

/** "01/03/26 – 28/02/27" en un solo renglón; los bienes no tienen vigencia. */
function vigenciaCorta(oc) {
  if (oc.tipo === "BIEN") return "—";
  const corta = (iso) => (iso ? iso.slice(8, 10) + "/" + iso.slice(5, 7) + "/" + iso.slice(2, 4) : "");
  if (!oc.vig_desde && !oc.vig_hasta) return "—";
  return corta(oc.vig_desde) + " – " + (oc.vig_hasta ? corta(oc.vig_hasta) : "sin fin");
}

/** Lo obligatorio que le falta a la OC para crear expedientes o validaciones (PDF y, salvo centralizadas, concepto corto). */
function faltantesOC(oc) {
  // Las centralizadas no llevan textos SAP (el pago lo hace Nivel Central): solo hace falta el PDF.
  return [!oc.pdf_cargado && "el PDF de la OC",
    !oc.centralizada && !(oc.concepto_corto || "").trim() && "el concepto corto (Texto SAP)"].filter(Boolean);
}

/** Etiquetas de color (con su palabra) para lo que hay que tener en cuenta de la OC. */
function observacionesOC(oc) {
  const etiquetas = [];
  const etiqueta = (texto, tono, titulo) => etiquetas.push(el("span", { clase: "pastilla pastilla-" + tono, texto, title: titulo || null }));
  const faltan = faltantesOC(oc);
  if (faltan.length && !oc.excluida) etiqueta("Acciones pendientes", "pendiente", "Falta cargar " + faltan.join(" y "));
  if (oc.area) etiqueta(oc.area, "info", "Área a cargo (según el contacto de entrega del PDF)");
  if (oc.centralizada) etiqueta("Centralizada", "violeta", "Compra de Nivel Central");
  if (oc.comodato) etiqueta("Comodato", "info", "Tiene equipo en comodato");
  if (oc.renglones_otro_centro) {
    etiqueta(oc.renglones_otro_centro === oc.renglones ? "Otro centro" : "Otro centro " + oc.renglones_otro_centro + "/" + oc.renglones,
      "aviso", "Renglones de otro centro: se reciben y a veces no llevan factura");
  }
  if (oc.origen === "MANUAL") etiqueta("Manual", "neutra", "Cargada a mano o desde su PDF");
  if (oc.cerrada_sap) etiqueta("Cerrada en SAP", "neutra");
  else if (oc.cerrada) etiqueta("Cerrada · consumida", "exito", "Todos los renglones ya se consumieron: no hay meses por validar");
  if (oc.excluida) etiqueta("Excluida", "error");
  return etiquetas.length ? el("div", { clase: "etiquetas" }, ...etiquetas) : "—";
}

async function abrirFichaOC(numero) {
  contenedorOC();
  const detalle = document.getElementById("oc-detalle");
  cargando(detalle);
  const ficha = await api("GET", "/api/oc/" + encodeURIComponent(numero));
  if (!ficha) { vaciar(detalle); return; }
  ocEstado.ficha = ficha;
  pintarFichaOC(ficha);
  const titulo = document.getElementById("oc-ficha-titulo");
  if (titulo) titulo.focus();
}

function cerrarFichaOC() {
  ocEstado.ficha = null;
  modoFicha("pantalla-oc", false);
  notarLugar();
  document.getElementById("oc-lista").hidden = false;
  vaciar(document.getElementById("oc-detalle"));
  listarOC();
}

const CAMPOS_OC_FORM = [
  ["objeto", "Objeto (como va en la autorización)", "texto"],
  ["objeto_articulo", "Artículo del objeto", "articulo"],
  ["concepto_corto", "Concepto corto (Texto SAP)", "texto"],
  ["dia_inicio_periodo", "Día de inicio del período (1 = mes calendario)", "dia"],
  ["tipo", "Tipo", "tipo"],
  ["comodato", "Tiene equipo en comodato", "casilla"],
  ["centralizada", "Es centralizada", "casilla"],
  ["ca", "CA (licitación-año)", "texto"],
  ["expediente_contratacion", "Expediente de contratación (GDE)", "gde"],
  ["gde_pdf_oc", "N° GDE del PDF de la OC", "gde"],
  ["leyenda_cv", "Leyenda del CV (solo centralizadas: va en «Observaciones» del certificado de validación)", "texto"],
  ["doc_requerida_central", "Documentación respaldatoria de cada validación (una por renglón; va en la Nota a Central)", "lista"],
  ["vig_desde", "Vigencia desde", "fecha"],
  ["vig_hasta", "Vigencia hasta", "fecha"],
  ["excluida", "Excluir esta OC (no aparece en las listas)", "casilla"],
  ["motivo_exclusion", "Motivo de la exclusión", "texto"],
];

const CAMPOS_PERIODO_OC = ["dia_inicio_periodo", "vig_desde", "vig_hasta", "prorroga"];

function controlCampoOC(campo, tipo, valor) {
  const id = "oc-campo-" + campo;
  if (tipo === "casilla") return casilla(id, null, valor);
  let control;
  if (tipo === "articulo") control = selector(valor, [["al", "al"], ["a la", "a la"], ["a los", "a los"], ["a las", "a las"]]);
  else if (tipo === "tipo") control = selector(valor, [["SERVICIO", "Servicio"], ["BIEN", "Bien"], ["PROVISION", "Provisión"]]);
  else if (tipo === "dia") control = entrada(valor, { type: "number", min: "1", max: "28", inputmode: "numeric" });
  else if (tipo === "fecha") control = entrada(valor, { type: "date" });
  else if (tipo === "lista") {
    control = el("textarea", { rows: "4", clase: "texto-normal", placeholder: "Remito\nPlanilla de entregas firmada\nInforme del servicio" });
    control.value = (Array.isArray(valor) ? valor : []).join("\n");
  } else control = entrada(valor, tipo === "gde" ? { clase: "mono" } : {});
  control.id = id;
  return control;
}

function valorCampoOC(campo, tipo) {
  const control = document.getElementById("oc-campo-" + campo);
  if (tipo === "casilla") return control.checked ? 1 : 0;
  if (tipo === "dia") return control.value === "" ? null : Number(control.value);
  if (tipo === "fecha") return control.value || null;
  if (tipo === "lista") return control.value.split("\n").map((x) => x.trim()).filter(Boolean);
  return control.value;
}

/** Pastilla para un renglón de otro centro: se recibe, pero casi nunca lleva factura del efector. */
function marcaOtroCentro(r) {
  if (r.central) {
    return el("span", { clase: "pastilla pastilla-violeta marca-otro-centro", texto: "Centralizada · centro " + r.centro,
      title: "Renglón de Nivel Central (centro " + r.centro + ")." });
  }
  if (!r.otro_centro) return null;
  return el("span", { clase: "pastilla pastilla-aviso marca-otro-centro", texto: "Otro centro " + r.centro,
    title: "Renglón del centro " + r.centro + ": a veces se recibe sin factura del efector." });
}

function pintarFichaOC(ficha) {
  const { oc, proveedor, renglones, expedientes } = ficha;
  const ocCompleta = Object.assign({}, oc, { pdf_cargado: Boolean(ficha.pdf_oc), renglones_otro_centro: 0 });
  const faltan = faltantesOC(ocCompleta);

  const central = Boolean(oc.centralizada);
  const efectores = oc.efectores && oc.efectores.length ? oc.efectores : [oc.efector];
  const titulo = faltan.length ? "Primero cargá " + faltan.join(" y ") + "." : null;
  // Centralizada: no se crea un expediente de pago sino una validación por efector (HBI y CASPH por separado).
  const nuevoExp = central
    ? el("div", { clase: "acciones" }, ...efectores.map((ef) => el("button", { type: "button", disabled: faltan.length > 0,
      texto: "Nueva validación" + (efectores.length > 1 ? " " + ef : ""), title: titulo || "Validar un período de " + ef,
      onclick: () => nuevaValidacionCentralizada(oc.numero, ef) })))
    : el("button", { type: "button", texto: "Nuevo expediente", disabled: faltan.length > 0,
      title: titulo || "Crear un expediente de pago para esta OC", onclick: () => nuevoExpedienteDesdeOC(oc) });
  const etiquetas = observacionesOC(ocCompleta);
  const cabecera = el("div", { clase: "cabecera-oc" },
    el("div", { clase: "cabecera-oc-texto" },
      el("p", { clase: "sobretitulo", texto: "Orden de compra · " + efectores.join(" y ") + " · " + (TIPOS_OC_TEXTO[oc.tipo] || oc.tipo)
        + (central ? " · centralizada" : "") }),
      el("h2", { id: "oc-ficha-titulo", clase: "titulo-oc", tabindex: "-1", texto: "OC " + oc.numero }),
      el("p", { clase: "subtitulo-oc", texto: (proveedor ? proveedor.razon_social : "Proveedor sin cargar") + " · SAP " + oc.sap }),
      typeof etiquetas === "string" ? null : el("div", { clase: "etiquetas etiquetas-izq" }, ...etiquetas.childNodes)),
    el("div", { clase: "acciones cabecera-oc-acciones" },
      nuevoExp,
      el("button", { type: "button", clase: "secundario", onclick: () => abrirDialogoEditarOC(oc.numero) },
        iconoLapiz(), "Editar datos y PDF")));
  const pendiente = faltan.length
    ? el("div", { clase: "mensaje mensaje-pendiente" },
      el("p", { texto: "Para " + (central ? "validar" : "crear expedientes") + " falta cargar " + faltan.join(" y ") + "." }),
      el("button", { type: "button", texto: "Completar ahora", onclick: () => abrirDialogoEditarOC(oc.numero) }))
    : null;

  const consumo = el("div", { id: "oc-consumo" });
  const editables = expedientes.filter((x) => x.estado !== "ANULADO" && !x.consumo_remitos);
  const partes = [
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Volver a la lista", onclick: cerrarFichaOC })),
    cabecera,
    pendiente,
    resumenDatosOC(oc, ficha.pdf_oc, ficha),
  ];
  // Consumo: en una centralizada que validan los dos efectores, una tabla por efector (cada uno con su cantidad).
  const porEfector = central && efectores.length > 1;
  const consumos = porEfector ? efectores.map((ef) => [ef, el("div", { id: "oc-consumo-" + ef })]) : [[null, consumo]];
  partes.push(
    el("h3", { texto: "Renglones y consumo" }),
    el("div", { clase: "acciones" },
      el("button", { type: "button", clase: "secundario", texto: "Cargar consumo a mano", disabled: !editables.length,
        title: editables.length ? "Para los meses facturados que no tienen remitos cargados"
          : "Todos los expedientes ya tienen el consumo de sus remitos",
        onclick: () => abrirDialogoConsumoManual(ficha) }),
      porEfector ? null : botonesExporte("consumo-oc", { oc: oc.numero }, "del consumo de la OC " + oc.numero)));
  for (const [ef, destino] of consumos) {
    if (ef) partes.push(el("h4", { texto: "Consumo " + ef }), botonesExporte("consumo-oc", { oc: oc.numero, efector: ef },
      "del consumo de " + ef + " de la OC " + oc.numero));
    partes.push(destino);
  }
  // Edición de un renglón (lápiz de cada fila del consumo) y, en las OC cargadas a mano, «Agregar renglón».
  partes.push(el("div", { id: "oc-renglon-edicion" }));
  if (oc.origen === "MANUAL") {
    partes.push(el("div", { clase: "acciones" },
      el("button", { type: "button", clase: "secundario", texto: "Agregar renglón", onclick: () => editarRenglon(null) })));
  }
  partes.push(el("h3", { texto: central ? "Validaciones de esta OC" : "Expedientes de esta OC" }));
  const origenConsumo = (x) => (x.consumo_remitos ? "De los remitos"
    : (Object.keys(x.consumo_manual || {}).length ? "Cargado a mano" : "Sin consumo"));
  partes.push(expedientes.length
    ? tablaExpedientesOC(expedientes, origenConsumo, central)
    : el("p", { clase: "texto-suave", texto: central ? "Todavía no hay validaciones de esta OC." : "Todavía no hay expedientes para esta OC." }));
  vaciar(document.getElementById("oc-detalle"), el("div", { clase: "panel" }, ...partes));
  document.getElementById("oc-lista").hidden = true;
  modoFicha("pantalla-oc", true);
  notarLugar();
  const bandeja = document.getElementById("oc-correo");
  if (bandeja) bandeja.hidden = true;
  for (const [ef, destino] of consumos) pintarConsumoOC(oc.numero, destino, ef, renglones, central);
}

// Estados en los que el expediente ya está terminado: se puede ver, no tramitar.
const ESTADOS_TERMINADOS = new Set(["COMPLETO", "ENVIADO", "CONTABILIZADO", "CERRADO", "FINALIZADO", "ANULADO"]);

/** «Expedientes de esta OC»: cada fila abre el expediente («Tramitar» si sigue en curso, «Visualizar» si terminó). */
function tablaExpedientesOC(expedientes, origenConsumo, central) {
  const encabezados = central ? ["N°", "Efector", "Período", "Estado", "N° de nota", "Consumo", ""]
    : ["N°", "Tipo", "Período", "Estado", "Factura", "Importe $", "Consumo", ""];
  const filas = expedientes.map((x) => {
    const terminado = ESTADOS_TERMINADOS.has(x.estado);
    // En curso, se abre en el primer paso que le falta: remitos, factura o controles.
    const sinConsumo = !x.consumo_remitos && !Object.keys(x.consumo_manual || {}).length;
    // El expediente común se abre en el paso que le corresponde según su estado (pasoSegunEstado).
    const paso = !central && x.tipo === "COMUN" ? null
      : terminado ? 1 : (sinConsumo ? 2 : (central ? (x.numero_cv ? 4 : 3) : (!x.factura ? 3 : 4)));
    const abrir = () => abrirExpedienteDesdeOC(x.id, paso);
    const boton = el("button", { type: "button", clase: terminado ? "secundario" : null, texto: terminado ? "Visualizar" : "Tramitar",
      "aria-label": (terminado ? "Visualizar" : "Tramitar") + " el expediente " + x.id,
      onclick: (e) => { e.stopPropagation(); abrir(); } });
    const estadoTexto = central ? (ESTADOS_CENTRALIZADA_TEXTO[x.estado] || x.estado) : (ESTADOS_TEXTO[x.estado] || x.estado);
    const celdas = central
      ? [el("td", { texto: x.efector || "" }), el("td", { texto: x.periodo || "" }),
        el("td", {}, el("span", { clase: "pastilla pastilla-" + (TONO_ESTADO[x.estado] || "neutra"), texto: estadoTexto })),
        el("td", { clase: "mono copiable", title: "Un clic selecciona el número entero", texto: x.numero_nota || "—" })]
      : [el("td", { texto: x.tipo }), el("td", { texto: x.periodo || "" }),
        el("td", {}, el("span", { clase: "pastilla pastilla-" + (TONO_ESTADO[x.estado] || "neutra"), texto: estadoTexto })),
        el("td", { clase: "mono copiable", texto: x.factura || "" }),
        el("td", { clase: "numero", texto: x.importe_centavos === null || x.importe_centavos === undefined ? "—" : formatoPesos(x.importe_centavos) })];
    // Sin clic en la fila: así se pueden seleccionar y copiar el N° de nota o la factura; se abre con el botón.
    return el("tr", {},
      el("td", { clase: "numero", texto: String(x.id) }),
      ...celdas,
      el("td", { texto: origenConsumo(x) }),
      el("td", {}, boton));
  });
  return el("div", { clase: "tabla-desplazable" }, el("table", {},
    el("thead", {}, el("tr", {}, ...encabezados.map((t) => el("th", { scope: "col", texto: t })))),
    el("tbody", {}, ...filas)));
}

/** Abre el expediente en la pantalla Expedientes, en el paso indicado. */
function abrirExpedienteDesdeOC(id, paso) {
  limpiarAvisos();
  Object.assign(expEstado, { exp: { id }, ficha: null, paso, sugerido: null, fuera: [], sii: null });
  mostrarPantalla("pantalla-expedientes", false);
}

/** "2026-09" → "09/2026"; las columnas especiales tienen su nombre. */
function textoPeriodo(periodo) {
  if (periodo === "unica") return "Consumido";
  if (/^\d{4}-\d{2}$/.test(periodo)) return periodo.slice(5, 7) + "/" + periodo.slice(0, 4);
  return periodo === "sin_periodo" ? "Sin período" : periodo;
}

/** Precio unitario con un globito (al pasar el cursor o con el foco) que muestra el importe del renglón, arriba,
 * sin tapar el precio. */
function precioConImporte(precio, importe) {
  if (precio === null || precio === undefined) return "—";
  if (importe === null || importe === undefined) return formatoPesos(precio);
  return el("span", { clase: "con-globo", tabindex: "0", "data-globo": "Importe del renglón: $ " + formatoPesos(importe) },
    formatoPesos(precio), el("span", { clase: "solo-lectores", texto: " (importe del renglón: $ " + formatoPesos(importe) + ")" }));
}

/** Lo que antes estaba en la tabla «Renglones» y no es consumo: código, desglose, entregas en SAP y reparto por efector. */
function detallesRenglon(r, central) {
  const partes = [];
  if (r.codigo) partes.push("Cód. " + r.codigo);
  if (r.desglose_cantidad) partes.push(r.desglose_cantidad + " " + r.desglose_unidad + " × $ " + formatoPesos(r.desglose_precio_centavos));
  else if (r.revisar_desglose) partes.push("Revisar desglose");
  if (r.sap_entregado !== undefined && r.sap_entregado !== null && (Number(r.sap_entregado) || r.exceso_sap)) {
    partes.push("SAP: entregado " + r.sap_entregado + " / por entregar " + r.sap_por_entregar + (r.exceso_sap ? " (exceso)" : ""));
  }
  if (central) {
    const reparto = r.por_efector || {};
    partes.push(Object.keys(reparto).length
      ? ["HBI", "CASPH"].filter((e) => reparto[e] !== undefined).map((e) => e + " " + textoCantidad(reparto[e])).join(" · ")
      : "Sin repartir entre HBI y CASPH");
  }
  return partes.length ? el("span", { clase: "detalle-renglon", texto: partes.join(" · ") }) : null;
}

/** Renglones y consumo: renglón × período, con precio unitario, total, saldo, % consumido y el lápiz para editar el
 * renglón (`renglones` son los de la ficha, con precio, importe, desglose y subrenglones). */
async function pintarConsumoOC(numero, destino, efector, renglones, central) {
  cargando(destino);
  const consumo = await api("GET", "/api/oc/" + encodeURIComponent(numero) + "/consumo" + (efector ? "?efector=" + efector : ""));
  if (!consumo) { vaciar(destino); return; }
  const { periodos, filas } = consumo.grilla;
  const porPos = Object.fromEntries(consumo.renglones.map((r) => [r.pos, r]));
  const deLaFicha = Object.fromEntries((renglones || []).map((r) => [String(r.pos), r]));
  if (!filas.length) { vaciar(destino, el("p", { clase: "texto-suave", texto: "La OC no tiene renglones." })); return; }
  const encabezados = ["Rgl.", "Descripción", "Cantidad OC", "Precio unit. $", ...periodos.map(textoPeriodo), "Total consumido",
    "Saldo", "%", ""];
  const cuerpo = [];
  filas.forEach((f) => {
    const r = porPos[f.pos] || {};
    const rf = deLaFicha[String(f.pos)] || null;
    const total = Number(r.validado || 0);
    cuerpo.push(el("tr", { clase: f.agotado ? "fila-agotada" : (f.por_agotarse ? "fila-por-agotarse" : (rf && rf.otro_centro ? "fila-otro-centro" : null)) },
      el("td", { clase: "numero", texto: f.pos }),
      el("td", { clase: "izq" }, f.descripcion, rf && (rf.otro_centro || rf.central) ? " " : null, rf ? marcaOtroCentro(rf) : null,
        rf ? detallesRenglon(rf, central) : null),
      el("td", { clase: "numero sin-corte", texto: textoCantidad(f.cantidad_oc) + (f.unidad ? " " + f.unidad : "") }),
      el("td", { clase: "numero sin-corte" }, rf ? precioConImporte(rf.precio_centavos, rf.importe_centavos) : "—"),
      ...periodos.map((p) => {
        const valor = f.celdas[p];
        return el("td", { clase: "numero" + (valor && valor !== "0" ? "" : " celda-vacia"), texto: valor && valor !== "0" ? textoCantidad(valor) : "·" });
      }),
      el("td", { clase: "numero", texto: textoCantidad(String(Math.round(total * 10000) / 10000)) }),
      el("td", { clase: "numero", texto: textoCantidad(f.saldo) }),
      el("td", { clase: "numero" }, el("span", { clase: "pastilla pastilla-" + (f.agotado ? "error" : (f.por_agotarse ? "aviso" : "neutra")),
        texto: (r.pct_consumido ?? 0) + " %" + (f.agotado ? " · agotado" : (f.por_agotarse ? " · por agotarse" : "")) })),
      el("td", {}, rf ? botonLapiz("Editar el renglón " + f.pos, () => editarRenglon(rf)) : null)));
    // Subrenglones (1-10, 1-20…): van en el certificado; se muestran debajo de su renglón.
    for (const sub of (rf && rf.subrenglones) || []) {
      cuerpo.push(el("tr", { clase: "fila-subrenglon" },
        el("td", { clase: "numero sin-corte", texto: f.pos + "-" + sub.pos }),
        el("td", { clase: "izq", texto: sub.descripcion || "" }),
        el("td", { clase: "numero sin-corte", texto: textoCantidad(sub.cantidad) + (sub.unidad ? " " + sub.unidad : "") }),
        el("td", { clase: "numero sin-corte", texto: sub.precio_centavos ? formatoPesos(sub.precio_centavos) : "" }),
        el("td", { colspan: String(periodos.length + 4) })));
    }
  });
  vaciar(destino, el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-consumo" },
    el("thead", {}, el("tr", {}, ...encabezados.map((t) => el("th", { scope: "col", clase: t === "Descripción" ? "izq" : null, texto: t },
      t ? null : el("span", { clase: "solo-lectores", texto: "Editar" }))))),
    el("tbody", {}, ...cuerpo))),
  el("p", { clase: "nota-pie", texto: "Cada mes suma lo de los remitos de sus expedientes, o lo cargado a mano si el mes no tiene remitos. «·» = sin consumo. "
    + "Pasá el cursor por el precio unitario para ver el importe del renglón." }));
}

/** Consumo de los meses ya facturados que no tienen remitos cargados (p. ej. los migrados del seguimiento). */
function abrirDialogoConsumoManual(ficha) {
  const { oc, renglones } = ficha;
  const editables = ficha.expedientes.filter((x) => x.estado !== "ANULADO" && !x.consumo_remitos);
  const anterior = document.getElementById("dialogo-consumo-oc");
  if (anterior) anterior.remove();
  const filas = editables.map((x) => el("tr", { "data-exp": String(x.id) },
    el("td", { clase: "sin-corte", texto: x.periodo ? textoPeriodo(x.periodo) : "Sin período" }),
    el("td", { texto: String(x.id) }),
    el("td", { clase: "sin-corte", texto: x.factura || "—" }),
    ...renglones.map((r) => el("td", {}, entrada(textoCantidad((x.consumo_manual || {})[String(r.pos)]), {
      inputmode: "decimal", clase: "entrada-chica", "data-pos": String(r.pos),
      "aria-label": "Consumo del renglón " + r.pos + " en el expediente " + x.id + (x.periodo ? " (" + x.periodo + ")" : "") })))));
  const guardar = el("button", { type: "button", texto: "Guardar consumo" });
  const dialogo = el("dialog", { id: "dialogo-consumo-oc", clase: "dialogo", "aria-labelledby": "consumo-manual-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "consumo-manual-titulo", texto: "Cargar consumo a mano — OC " + oc.numero }),
      el("p", { clase: "texto-suave", texto: "Para los meses que ya tienen factura pero no remitos cargados. Lo que pongas cuenta como "
        + "consumido en ese período; vacío = sin consumo. Si después se cargan los remitos, manda lo de los remitos." })),
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-renglones-dialogo" },
      el("thead", {}, el("tr", {},
        el("th", { scope: "col", texto: "Período" }), el("th", { scope: "col", texto: "Exp." }), el("th", { scope: "col", texto: "Factura" }),
        ...renglones.map((r) => el("th", { scope: "col", title: r.descripcion },
          "Rgl. " + r.pos, el("span", { clase: "th-detalle", texto: (r.desglose_cantidad ? r.desglose_unidad : r.unidad) || "" }))))),
      el("tbody", {}, ...filas))),
    el("div", { clase: "acciones dialogo-acciones" }, guardar,
      el("button", { type: "button", clase: "secundario", texto: "Cerrar", onclick: () => dialogo.close() })));
  guardar.addEventListener("click", async () => {
    guardar.disabled = true;
    let guardados = 0;
    for (const fila of dialogo.querySelectorAll("tbody tr")) {
      const x = editables.find((e) => String(e.id) === fila.dataset.exp);
      const cantidades = {};
      let cambio = false;
      for (const input of fila.querySelectorAll("input")) {
        const valor = input.value.trim();
        if (valor) cantidades[input.dataset.pos] = valor;
        if (valor !== textoCantidad((x.consumo_manual || {})[input.dataset.pos])) cambio = true;
      }
      if (!cambio) continue;
      const exp = await api("PUT", "/api/expedientes/" + x.id + "/consumo-manual", { version: x.version, cantidades });
      if (!exp) {
        avisoEnDialogo(dialogo, "Expediente " + x.id + ": " + ultimoError());
        guardar.disabled = false;
        return;
      }
      const nueva = (exp.datos && exp.datos.consumo_manual) || {};
      Object.assign(x, { version: exp.version, consumo_manual: nueva });
      guardados += 1;
    }
    dialogo.close();
    mostrarAviso(guardados ? "Consumo guardado en " + guardados + (guardados === 1 ? " expediente." : " expedientes.") : "No había cambios para guardar.",
      guardados ? "exito" : "aviso");
  });
  dialogo.addEventListener("close", () => { dialogo.remove(); abrirFichaOC(oc.numero); });
  document.body.append(dialogo);
  dialogo.showModal();
  const primero = dialogo.querySelector("tbody input");
  if (primero) primero.focus();
}

/** Crea el expediente de la OC (si tiene su PDF y el concepto corto) y abre el asistente. */
async function nuevoExpedienteDesdeOC(oc) {
  limpiarAvisos();
  const exp = await api("POST", "/api/expedientes", { tipo: oc.centralizada ? "CENTRALIZADA" : "COMUN", oc: oc.numero });
  if (!exp) return;
  Object.assign(expEstado, { exp, ficha: null, paso: 2, sugerido: null, fuera: [], sii: null });
  mostrarPantalla("pantalla-expedientes");
  mostrarAviso("Expediente " + exp.id + " creado para la OC " + oc.numero + ". Seguí con los remitos.", "exito");
}

// --- PDF de la OC ------------------------------------------------------------
// Antes de validar, cada OC se carga desde su PDF digital: objeto, cantidades, unidades y subrenglones (los servicios
// medidos en meses), que en el z_compras2 suelen venir mal. Se compara con lo cargado y se aplica solo lo marcado.

const CAMPOS_MONEDA_PDF = new Set(["precio_centavos", "importe_centavos", "desglose_precio_centavos"]);

function valorPdf(campo, valor) {
  if (valor === null || valor === undefined || valor === "") return "—";
  if (campo === "centralizada") return valor ? "Sí" : "No";
  if (CAMPOS_MONEDA_PDF.has(campo)) return "$ " + formatoPesos(valor);
  if (campo === "cantidad" || campo === "desglose_cantidad") return String(valor).replace(".", ",");
  return String(valor);
}

function textoCargaPdf(pdf) {
  return "Datos tomados del PDF el " + formatoFechaHora(pdf.fecha) + " por " + pdf.usuario
    + (pdf.archivo ? " (" + pdf.archivo + ")" : "") + ".";
}

/** Panel para subir el PDF de la OC; `alTerminar(ficha)` se llama después de aplicar los cambios. */
function seccionPdfOC(ficha, alTerminar, opciones = {}) {
  const { oc, pdf_oc: pdf } = ficha;
  const prefijo = "pdf-" + oc.numero;
  const archivo = el("input", { type: "file", accept: "application/pdf,.pdf" });
  const texto = el("textarea", { rows: "6", spellcheck: "false" });
  texto.id = prefijo + "-texto";
  const revision = el("div", { id: prefijo + "-revision", "aria-live": "polite" });
  const formulario = el("form", { clase: "formulario", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); leerPdfOC(oc.numero, archivo, texto, revision, alTerminar); } },
    campoFormulario(prefijo + "-archivo", "PDF digital de la OC (el firmado en GDE)", archivo,
      "Se lee el texto del PDF; no sirve un escaneo."),
    el("details", {}, el("summary", { texto: "¿El PDF no se puede leer? Pegá su texto" }),
      el("div", { clase: "campo campo-ancho" }, el("label", { for: texto.id, texto: "Texto de la OC copiado del visor de PDF" }), texto)),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: pdf ? "Volver a leer el PDF" : "Leer y comparar" })));
  const estadoPdf = pdf
    ? el("p", { clase: "texto-suave", texto: "✓ " + textoCargaPdf(pdf) })
    : el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto:
      "Todavía no se cargó el PDF de esta OC. Subilo antes de validar: de ahí salen el objeto de la contratación, "
      + "las cantidades y los subrenglones." }));
  return el("section", { clase: "panel seccion-pdf-oc", "aria-labelledby": prefijo + "-titulo" },
    el("h3", { id: prefijo + "-titulo", texto: "PDF de la OC" + (opciones.obligatorio ? " *" : "") }), estadoPdf, formulario, revision);
}

async function leerPdfOC(numero, archivo, texto, destino, alTerminar) {
  limpiarAvisos();
  const ventana = destino.closest("dialog");
  const datos = new FormData();
  if (archivo.files[0]) datos.append("archivo", archivo.files[0], archivo.files[0].name);
  else if (texto.value.trim()) datos.append("texto", texto.value);
  else {
    if (ventana) avisoEnDialogo(ventana, "Elegí el PDF de la OC o pegá su texto.");
    else mostrarAviso("Elegí el PDF de la OC o pegá su texto.", "error");
    return;
  }
  cargando(destino);
  const comparacion = await api("POST", "/api/oc/" + encodeURIComponent(numero) + "/pdf", datos);
  vaciar(destino);
  if (!comparacion) { if (ventana) avisoEnDialogo(ventana, ultimoError()); return; }
  abrirColaPdf([{ tipo: "comparar", archivo: comparacion.archivo || "texto pegado", comparacion }], alTerminar);
}

function casillaTomar(id, etiqueta, marcada) {
  const control = el("input", { type: "checkbox", id, "aria-label": etiqueta });
  control.checked = !!marcada;
  return control;
}

function pintarRevisionPdf(destino, comparacion, alTerminar, opciones = {}) {
  const { oc, leido } = comparacion;
  const partes = [el("h4", { id: "pdf-revision-titulo", tabindex: "-1", texto: "Lo que dice el PDF de la OC " + oc.numero })];
  const resumen = [leido.razon_social && leido.razon_social + (leido.sap ? " (SAP " + leido.sap + ")" : ""),
    leido.procedimiento, leido.importe_total_centavos !== null && leido.importe_total_centavos !== undefined
      ? "importe total $ " + formatoPesos(leido.importe_total_centavos) : "",
    leido.prorroga ? "prórroga: " + leido.prorroga : ""].filter(Boolean).join(" · ");
  if (resumen) partes.push(el("p", { texto: resumen }));
  if (comparacion.avisos.length) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso", role: "status" },
      el("ul", { clase: "lista-avisos" }, ...comparacion.avisos.map((a) => el("li", { texto: a })))));
  }

  // Datos de la OC (el artículo va chiquito a la izquierda del objeto, no en una fila propia)
  const hayObjeto = comparacion.campos_oc.some((c) => c.campo === "objeto" && c.distinto);
  const filasOc = comparacion.campos_oc.filter((c) => !(c.campo === "objeto_articulo" && hayObjeto)).map((c) => {
    const id = "pdf-oc-" + c.campo;
    let valorNuevo = el("span", { texto: valorPdf(c.campo, c.pdf) });
    if (!c.distinto) {
      // igual en el gestor y en el PDF: solo se muestra
    } else if (c.campo === "objeto") {
      const editor = entrada(c.pdf, { id: id + "-valor", "aria-label": "Objeto a guardar", clase: "entrada-objeto" });
      const articulo = selector(leido.objeto_articulo || "al", OPCIONES_ARTICULO);
      articulo.id = "pdf-oc-objeto_articulo-valor";
      articulo.className = "selector-articulo";
      articulo.setAttribute("aria-label", "Artículo del objeto a guardar");
      valorNuevo = el("div", {}, el("div", { clase: "objeto-con-articulo" }, articulo, editor), leido.objeto_completo
        ? el("details", {}, el("summary", { texto: "Texto completo del PDF" }), el("p", { clase: "texto-suave", texto: leido.objeto_completo }))
        : null);
    } else if (c.campo === "objeto_articulo") {
      valorNuevo = selector(c.pdf, [["al", "al"], ["a la", "a la"], ["a los", "a los"], ["a las", "a las"]]);
      valorNuevo.id = id + "-valor";
      valorNuevo.setAttribute("aria-label", "Artículo del objeto a guardar");
    }
    const tomar = c.distinto
      ? casillaTomar(id, "Tomar del PDF: " + c.etiqueta, c.automatico || !c.manual || c.actual === "" || c.actual === null)
      : el("span", { clase: "texto-suave", texto: "Igual" });
    const nota = c.automatico ? " (automático)" : c.campo === "objeto" ? " (revisalo)" : c.manual ? " (editado a mano)" : "";
    return el("tr", {}, el("td", {}, tomar), el("th", { scope: "row", texto: c.etiqueta + nota }),
      el("td", { texto: valorPdf(c.campo, c.actual) }), el("td", {}, valorNuevo));
  });
  partes.push(el("h5", { texto: "Datos de la OC" }),
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-revision" },
      el("thead", {}, el("tr", {}, ...["Tomar", "Dato", "En el gestor", "En el PDF"].map((t) => el("th", { scope: "col", texto: t })))),
      el("tbody", {}, ...filasOc))));

  // Renglones
  const filasRenglones = [];
  for (const r of comparacion.renglones) {
    const subrenglones = r.subrenglones.map((s) => "Subrenglón " + s.pos + ": " + valorPdf("cantidad", s.cantidad) + " " + s.unidad
      + (s.precio_centavos !== null ? " × $ " + formatoPesos(s.precio_centavos) : "")
      + (s.importe_centavos !== null ? " = $ " + formatoPesos(s.importe_centavos) : "")).join(" · ");
    const encabezado = el("th", { scope: "row", rowspan: String(Math.max(1, r.existe ? r.diferencias.length : 1)) },
      el("span", { texto: "Renglón " + r.pos }), el("br"), el("span", { clase: "texto-suave", texto: r.descripcion }),
      subrenglones ? el("p", { clase: "texto-suave subrenglones", texto: subrenglones }) : null);
    if (!r.existe) {
      const p = r.propuesta;
      filasRenglones.push(el("tr", {},
        el("td", {}, casillaTomar("pdf-r" + r.pos + "-nuevo", "Agregar el renglón " + r.pos + " del PDF", true)), encabezado,
        el("td", { texto: "Renglón nuevo" }), el("td", { texto: "No está en el gestor" }),
        el("td", { texto: p.cantidad + " " + p.unidad + " × $ " + formatoPesos(p.precio_centavos) + " = $ " + formatoPesos(p.importe_centavos)
          + (p.desglose_cantidad ? " (desglose " + p.desglose_cantidad + " " + p.desglose_unidad + " × $ " + formatoPesos(p.desglose_precio_centavos) + ")" : "") })));
      continue;
    }
    if (!r.diferencias.length) {
      filasRenglones.push(el("tr", {}, el("td", {}, el("span", { clase: "texto-suave", texto: "Igual" })), encabezado,
        el("td", { colspan: "3", texto: "Sin diferencias con el gestor." })));
      continue;
    }
    r.diferencias.forEach((d, i) => {
      const celdas = [el("td", {}, casillaTomar("pdf-r" + r.pos + "-" + d.campo, "Tomar del PDF: renglón " + r.pos + ", " + d.etiqueta, true))];
      if (i === 0) celdas.push(encabezado);
      celdas.push(el("td", { texto: d.etiqueta }), el("td", { texto: valorPdf(d.campo, d.actual) }), el("td", { texto: valorPdf(d.campo, d.pdf) }));
      filasRenglones.push(el("tr", {}, ...celdas));
    });
  }
  partes.push(el("h5", { texto: "Renglones" }),
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-revision" },
      el("thead", {}, el("tr", {}, ...["Tomar", "Renglón", "Dato", "En el gestor", "En el PDF"].map((t) => el("th", { scope: "col", texto: t })))),
      el("tbody", {}, ...filasRenglones))));

  if (!opciones.sinBotones) {
    partes.push(el("div", { clase: "acciones" },
      el("button", { type: "button", texto: "Aplicar lo marcado", onclick: () => aplicarPdfOC(destino, comparacion, alTerminar) }),
      el("button", { type: "button", clase: "secundario", texto: "Descartar", onclick: () => vaciar(destino) })));
  }
  vaciar(destino, el("div", { clase: "revision-pdf" }, ...partes));
  document.getElementById("pdf-revision-titulo").focus();
}

function subrenglonPdf(s) {
  return { pos: s.pos, cantidad: String(s.cantidad), unidad: s.unidad || "", descripcion: s.descripcion || "",
    precio_centavos: s.precio_centavos ?? null };
}

async function aplicarPdfOC(destino, comparacion, alTerminar) {
  limpiarAvisos();
  const marcado = (id) => { const c = document.getElementById(id); return !!(c && c.checked); };
  const cambiosOc = {};
  const selArticulo = document.getElementById("pdf-oc-objeto_articulo-valor");
  const actualArticulo = (comparacion.campos_oc.find((c) => c.campo === "objeto_articulo") || {}).actual;
  if (selArticulo && marcado("pdf-oc-objeto") && selArticulo.value !== actualArticulo) cambiosOc.objeto_articulo = selArticulo.value;
  for (const c of comparacion.campos_oc) {
    if (c.campo === "objeto_articulo" && selArticulo) continue;
    if (!c.distinto || !marcado("pdf-oc-" + c.campo)) continue;
    const editor = document.getElementById("pdf-oc-" + c.campo + "-valor");
    cambiosOc[c.campo] = editor ? editor.value.trim() : c.pdf;
  }
  if ("objeto" in cambiosOc && !cambiosOc.objeto) { mostrarAviso("El objeto no puede quedar vacío.", "error"); errorAlaVentana(); return false; }
  const renglones = [];
  for (const r of comparacion.renglones) {
    if (!r.existe) {
      if (marcado("pdf-r" + r.pos + "-nuevo")) {
        const cambios = Object.fromEntries(Object.entries(r.propuesta).filter(([, v]) => v !== null && v !== ""));
        renglones.push({ pos: r.pos, version: null, cambios });
      }
      continue;
    }
    const cambios = {};
    for (const d of r.diferencias) if (marcado("pdf-r" + r.pos + "-" + d.campo)) cambios[d.campo] = d.pdf;
    if (Object.keys(cambios).length) renglones.push({ pos: r.pos, version: r.version, cambios });
  }
  estado.recargar = () => vaciar(destino);
  // Los subrenglones del PDF (1-10, 1-20…) se guardan siempre: son los que van en el certificado.
  const subrenglones = Object.fromEntries(comparacion.renglones.filter((r) => (r.subrenglones || []).length)
    .map((r) => [r.pos, r.subrenglones.map(subrenglonPdf)]));
  const ficha = await api("POST", "/api/oc/" + encodeURIComponent(comparacion.oc.numero) + "/pdf/aplicar", {
    version: comparacion.oc.version, archivo: comparacion.archivo || "", leido: comparacion.leido, oc: cambiosOc, renglones,
    subrenglones, correo_adjunto: comparacion.correo_adjunto || null });
  if (!ficha) { errorAlaVentana(); return false; }
  const cantidad = Object.keys(cambiosOc).length + renglones.length;
  await alTerminar(ficha);
  if (colaPdf.dialogo) return true;
  mostrarAviso(cantidad
    ? "Datos del PDF aplicados a la OC " + ficha.oc.numero + "."
    : "Quedó registrado que la OC " + ficha.oc.numero + " coincide con su PDF.", "exito");
}

/** Ícono de lápiz (SVG, decorativo). */
function iconoLapiz() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of [["viewBox", "0 0 24 24"], ["width", "16"], ["height", "16"], ["aria-hidden", "true"], ["focusable", "false"]]) svg.setAttribute(k, v);
  const trazo = document.createElementNS(ns, "path");
  trazo.setAttribute("d", "M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4");
  trazo.setAttribute("fill", "none"); trazo.setAttribute("stroke", "currentColor"); trazo.setAttribute("stroke-width", "1.8");
  trazo.setAttribute("stroke-linejoin", "round"); trazo.setAttribute("stroke-linecap", "round");
  svg.append(trazo);
  return svg;
}

/** Botón chiquito con un lápiz (44 px de alto igual, por accesibilidad). */
function botonLapiz(etiqueta, alHacerClic) {
  return el("button", { type: "button", clase: "secundario boton-lapiz", "aria-label": etiqueta, title: etiqueta, onclick: alHacerClic }, iconoLapiz());
}

/** Datos de la OC en modo lectura (lo demás —GDE del PDF, concepto corto, día de inicio— se ve al editar). */
function resumenDatosOC(oc, pdf, ficha) {
  const fecha = (iso) => (iso ? iso.slice(8, 10) + "/" + iso.slice(5, 7) + "/" + iso.slice(0, 4) : "");
  const dato = (etiqueta, valor, clase) => el("div", { clase: "dato" + (clase ? " " + clase : "") },
    el("dt", { texto: etiqueta }), el("dd", { texto: valor === null || valor === undefined || valor === "" ? "—" : String(valor) }));
  const datos = [dato("Objeto", oc.objeto ? "Corresponde " + oc.objeto_articulo + " " + oc.objeto : "", "dato-ancho")];
  if (oc.tipo !== "BIEN") {
    datos.push(dato("Vigencia", oc.vig_desde || oc.vig_hasta
      ? (oc.vig_desde ? fecha(oc.vig_desde) : "") + (oc.vig_hasta ? " al " + fecha(oc.vig_hasta) : " (sin fin)") : ""));
  }
  datos.push(
    dato("Fecha de la OC", fecha(oc.fecha_oc)),
    dato("CA", oc.ca),
    dato("Expediente de contratación", oc.expediente_contratacion, "dato-mono"),
    dato("PDF de la OC", pdf ? "Cargado el " + formatoFechaHora(pdf.fecha) : "Falta cargarlo"),
    dato("Origen", oc.origen === "MANUAL" ? "Cargada a mano / desde su PDF" : "Importada de SAP" + (oc.cerrada_sap ? " (cerrada en SAP)" : "")));
  if (ficha && ficha.area) datos.push(datoAreaOC(ficha));
  if (oc.centralizada) datos.push(dato("Leyenda del CV", oc.leyenda_cv, "dato-ancho"));
  if (oc.excluida) datos.push(dato("Excluida", oc.motivo_exclusion || "sí", "dato-ancho"));
  return el("dl", { clase: "datos-oc", "aria-label": "Datos de la OC " + oc.numero }, ...datos);
}

/** Datos extra de la OC (objeto JSON: por ejemplo `periodo_dia_inicio` de las centralizadas). */
function extrasDeOC(oc) {
  let extras = oc.extras_cv || {};
  if (typeof extras === "string") { try { extras = JSON.parse(extras || "{}"); } catch { extras = {}; } }
  return extras && typeof extras === "object" ? extras : {};
}

async function abrirDialogoEditarOC(numero) {
  limpiarAvisos();
  const ficha = await api("GET", "/api/oc/" + encodeURIComponent(numero));
  if (!ficha) return;
  const anterior = document.getElementById("dialogo-editar-oc");
  if (anterior) anterior.remove();
  let oc = ficha.oc;
  const manuales = new Set(oc.campos_manuales || []);
  const OBLIGATORIOS = new Set(["concepto_corto"]);
  const etiquetaDe = (campo, etiqueta) => etiqueta + (OBLIGATORIOS.has(campo) ? " *" : "") + (manuales.has(campo) ? " (editado a mano)" : "");
  const bloque = (campo) => {
    const [, etiqueta, tipo] = CAMPOS_OC_FORM.find(([c]) => c === campo);
    const control = controlCampoOC(campo, tipo, oc[campo]);
    if (tipo === "casilla") { control.querySelector("label").textContent = etiquetaDe(campo, etiqueta); return control; }
    return el("div", { clase: "campo", "data-campo": campo }, el("label", { for: control.id, texto: etiquetaDe(campo, etiqueta) }), control);
  };
  const periodo = el("div", { clase: "grilla-dialogo" }, bloque("vig_desde"), bloque("vig_hasta"), bloque("dia_inicio_periodo"));
  const extras = extrasDeOC(oc);
  const leyenda = el("div", {},
    el("div", { clase: "campo campo-casilla" },
      el("input", { type: "checkbox", id: "oc-periodo-dia-inicio", checked: Boolean(extras.periodo_dia_inicio) }),
      el("label", { for: "oc-periodo-dia-inicio",
        texto: "Validar desde el día de inicio, no por mes calendario (del 21/10 al 20/11 = noviembre; si la vigencia arranca el 29, del 29 al 28)" })),
    bloque("leyenda_cv"), bloque("doc_requerida_central"));
  const exclusion = el("div", { clase: "grilla-dialogo" }, bloque("excluida"), bloque("motivo_exclusion"));
  const estadoGuardado = el("div", { id: "editar-oc-estado", "aria-live": "polite" });
  const encabezado = el("div", { clase: "dialogo-encabezado" },
    el("h2", { id: "editar-oc-titulo", texto: "Editar OC " + oc.numero + (ficha.proveedor ? " — " + ficha.proveedor.razon_social : "") }),
    el("p", { clase: "texto-suave", texto: "Lo que cambies queda marcado como cargado a mano: la importación del z_compras2 no lo pisa." }));
  const seccionPdf = seccionPdfOC(ficha, () => { dialogo.close(); abrirDialogoEditarOC(numero); }, { obligatorio: true });
  const formulario = el("form", { method: "dialog", clase: "formulario", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); guardarDialogoOC(dialogo, () => oc, (nueva) => { oc = nueva; }); } },
    campoObjeto("oc-campo-objeto_articulo", "oc-campo-objeto", oc.objeto_articulo, oc.objeto, etiquetaDe("objeto", "Objeto (como va en la autorización)")),
    el("div", { clase: "grilla-dialogo" }, bloque("tipo"), bloque("concepto_corto"), bloque("comodato"), bloque("centralizada")),
    periodo,
    el("div", { clase: "grilla-dialogo" }, bloque("ca"), bloque("expediente_contratacion"), bloque("gde_pdf_oc")),
    leyenda,
    exclusion,
    el("div", { clase: "dialogo-acciones dialogo-pie" },
      el("div", { clase: "acciones" },
        el("button", { type: "submit", texto: "Guardar cambios" }),
        el("button", { type: "button", clase: "secundario", texto: "Cerrar", onclick: () => dialogo.close() })),
      el("p", { clase: "nota-pie", texto: "Los campos señalados con (*) son obligatorios para crear expedientes de la OC. "
        + "Podés cerrar sin completarlos: la OC queda con «Acciones pendientes»." })));
  const dialogo = el("dialog", { id: "dialogo-editar-oc", clase: "dialogo dialogo-mediano", "aria-labelledby": "editar-oc-titulo" },
    encabezado, estadoGuardado, seccionPdf, formulario);
  const actualizarVisibles = () => {
    periodo.hidden = document.getElementById("oc-campo-tipo").value === "BIEN";
    leyenda.hidden = !document.getElementById("oc-campo-centralizada").checked;
  };
  dialogo.addEventListener("change", (e) => {
    if (["oc-campo-tipo", "oc-campo-centralizada"].includes(e.target.id)) actualizarVisibles();
    if (formulario.contains(e.target)) vaciar(estadoGuardado);
  });
  dialogo.addEventListener("close", () => {
    dialogo.remove();
    if (ocEstado.ficha && ocEstado.ficha.oc.numero === numero) abrirFichaOC(numero);
  });
  document.body.append(dialogo);
  actualizarVisibles();
  dialogo.showModal();
  document.getElementById("oc-campo-objeto").focus();
}

/** Guarda lo cambiado en la ventana y muestra la confirmación ahí mismo (la ventana queda abierta). */
async function guardarDialogoOC(dialogo, ocActual, alGuardar) {
  const oc = ocActual();
  const estadoGuardado = document.getElementById("editar-oc-estado");
  const cambios = {};
  for (const [campo, , tipo] of CAMPOS_OC_FORM) {
    const control = document.getElementById("oc-campo-" + campo);
    if (!control || control.closest("[hidden]")) continue;
    const valor = valorCampoOC(campo, tipo);
    const actual = oc[campo] ?? (tipo === "fecha" || tipo === "dia" ? null : tipo === "lista" ? [] : "");
    if (tipo === "lista" ? JSON.stringify(valor) !== JSON.stringify(actual) : valor !== actual) cambios[campo] = valor;
  }
  const casillaDia = document.getElementById("oc-periodo-dia-inicio");
  if (casillaDia && !casillaDia.closest("[hidden]")) {
    const extras = extrasDeOC(oc);
    if (casillaDia.checked !== Boolean(extras.periodo_dia_inicio)) cambios.extras_cv = { ...extras, periodo_dia_inicio: casillaDia.checked };
  }
  if (!Object.keys(cambios).length) {
    vaciar(estadoGuardado, el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: "No hay cambios para guardar." })));
    return;
  }
  limpiarAvisos();
  estado.recargar = () => { dialogo.close(); abrirDialogoEditarOC(oc.numero); };
  const ficha = await api("PUT", "/api/oc/" + encodeURIComponent(oc.numero), { version: oc.version, cambios });
  if (!ficha) {
    const error = document.querySelector("#avisos .mensaje-error p");
    vaciar(estadoGuardado, el("div", { clase: "mensaje mensaje-error", role: "alert" },
      el("p", { texto: error ? error.textContent : "No se pudo guardar." })));
    return;
  }
  limpiarAvisos();
  alGuardar(ficha.oc);
  const nombres = Object.keys(cambios).map((c) => {
    const def = CAMPOS_OC_FORM.find(([k]) => k === c);
    return def ? def[1].replace(/ \(.*$/, "") : c;
  });
  vaciar(estadoGuardado, el("div", { clase: "mensaje mensaje-exito", role: "status" },
    el("p", { texto: "✓ Guardado: " + nombres.join(", ") + "." })));
  estadoGuardado.scrollIntoView({ block: "nearest" });
  if (document.getElementById("oc-lista")) listarOC();
}

function editarRenglon(renglon) {
  const nuevo = renglon === null;
  const r = renglon || {};
  const contenedor = document.getElementById("oc-renglon-edicion");
  const campos = [];
  if (nuevo) {
    campos.push(
      campoFormulario("rg-descripcion", "Descripción", entrada("")),
      campoFormulario("rg-codigo", "Código (vacío si es un servicio)", entrada("")),
      campoFormulario("rg-cantidad", "Cantidad", entrada("1", { inputmode: "decimal" })),
      campoFormulario("rg-unidad", "Unidad", entrada("UN")),
      campoFormulario("rg-precio", "Precio unitario $", entrada("", { inputmode: "decimal" }), "Por ejemplo 1.224.990,00"));
  }
  campos.push(
    campoFormulario("rg-desglose-cantidad", "Desglose: cantidad (por ejemplo 9 meses)", entrada(r.desglose_cantidad, { inputmode: "decimal" })),
    campoFormulario("rg-desglose-unidad", "Desglose: unidad", entrada(r.desglose_unidad || (nuevo ? "" : ""))),
    campoFormulario("rg-desglose-precio", "Desglose: precio por unidad $", entrada(formatoPesos(r.desglose_precio_centavos), { inputmode: "decimal" })),
    casilla("rg-correctivo", "Es un renglón de mantenimiento correctivo", r.es_correctivo));
  if (!nuevo && ocEstado.ficha && ocEstado.ficha.oc.centralizada) {
    const reparto = r.por_efector || {};
    campos.push(el("fieldset", { clase: "campo campo-ancho editor-subrenglones" },
      el("legend", { texto: "Cantidad de cada efector (OC centralizada)" }),
      el("p", { clase: "texto-suave", texto: "En la misma unidad que el consumo (" + (r.desglose_unidad || r.unidad || "unidades")
        + "). Si el renglón es de un solo efector, poné 0 en el otro. Vacío los dos = toda la cantidad para cada uno." }),
      el("div", { clase: "grilla-dialogo" },
        campoFormulario("rg-ef-HBI", "HBI", entrada(textoCantidad(reparto.HBI), { inputmode: "decimal" })),
        campoFormulario("rg-ef-CASPH", "CASPH", entrada(textoCantidad(reparto.CASPH), { inputmode: "decimal" })))));
  }
  if (!nuevo) campos.push(editorSubrenglones(r));
  const formulario = el("form", { clase: "panel formulario", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); guardarRenglon(renglon); } },
    el("h3", { id: "rg-titulo", tabindex: "-1", texto: nuevo ? "Nuevo renglón" : "Renglón " + r.pos + ": " + r.descripcion }),
    ...campos,
    el("div", { clase: "acciones" },
      el("button", { type: "submit", texto: nuevo ? "Agregar renglón" : "Guardar renglón" }),
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => vaciar(contenedor) })));
  vaciar(contenedor, formulario);
  document.getElementById("rg-titulo").focus();
}

/** Subrenglones del renglón (1-10, 1-20…): descripción, cantidad y unidad, como van en el certificado. */
function editorSubrenglones(r) {
  const cuerpo = el("tbody", { id: "rg-subrenglones" });
  const fila = (s) => el("tr", {},
    el("td", {}, entrada(s.pos ?? "", { "data-campo": "pos", inputmode: "numeric", clase: "entrada-mini", "aria-label": "Subrenglón" })),
    el("td", {}, entrada(s.descripcion || "", { "data-campo": "descripcion", "aria-label": "Descripción del subrenglón" })),
    el("td", {}, entrada(textoCantidad(s.cantidad), { "data-campo": "cantidad", inputmode: "decimal", clase: "entrada-chica",
      "aria-label": "Cantidad del subrenglón" })),
    el("td", {}, entrada(s.unidad || "", { "data-campo": "unidad", clase: "entrada-mini", "aria-label": "Unidad del subrenglón" })),
    el("td", {}, el("button", { type: "button", clase: "secundario", texto: "Quitar", onclick: (e) => e.target.closest("tr").remove() })));
  for (const s of r.subrenglones || []) cuerpo.append(fila(s));
  for (const [k, s] of (r.subrenglones || []).entries()) cuerpo.children[k].dataset.precio = s.precio_centavos ?? "";
  return el("fieldset", { clase: "campo campo-ancho editor-subrenglones" },
    el("legend", { texto: "Subrenglones (van así en el certificado de validación)" }),
    el("p", { clase: "texto-suave", texto: "Lo entregado se asigna en orden: primero se completa el primero y después el siguiente." }),
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-renglones-dialogo" },
      el("thead", {}, el("tr", {}, ...["Sub.", "Descripción", "Cantidad", "Unidad", ""].map((t) => el("th", { scope: "col", texto: t })))),
      cuerpo)),
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "+ Subrenglón",
      onclick: () => { const n = cuerpo.children.length; cuerpo.append(fila({ pos: (n + 1) * 10, unidad: r.desglose_unidad || "" })); } })));
}

/** Subrenglones del editor, o null si hay un dato mal (ya avisado). */
function subrenglonesDelEditor() {
  const filas = document.querySelectorAll("#rg-subrenglones tr");
  const lista = [];
  for (const f of filas) {
    const v = (c) => f.querySelector('[data-campo="' + c + '"]').value.trim();
    if (!v("pos") && !v("cantidad") && !v("descripcion")) continue;
    if (!/^\d+$/.test(v("pos"))) { mostrarAviso("El número de subrenglón debe ser un número (por ejemplo 10).", "error"); return null; }
    if (!/^\d+([.,]\d+)?$/.test(v("cantidad"))) { mostrarAviso("Revisá la cantidad del subrenglón " + v("pos") + ".", "error"); return null; }
    const precio = f.dataset.precio;
    lista.push({ pos: Number(v("pos")), cantidad: v("cantidad").replace(",", "."), unidad: v("unidad").toUpperCase(),
      descripcion: v("descripcion"), precio_centavos: precio === undefined || precio === "" ? null : Number(precio) });
  }
  return lista.sort((a, b) => a.pos - b.pos);
}

async function guardarRenglon(renglon) {
  limpiarAvisos();
  const { oc } = ocEstado.ficha;
  const valor = (id) => document.getElementById(id).value.trim();
  const precioDesglose = pesosACentavos(valor("rg-desglose-precio"));
  if (Number.isNaN(precioDesglose)) { mostrarAviso("El precio del desglose no es un importe válido.", "error"); return; }
  const datos = {
    desglose_cantidad: valor("rg-desglose-cantidad") || null,
    desglose_unidad: valor("rg-desglose-unidad") || null,
    desglose_precio_centavos: precioDesglose,
    es_correctivo: document.getElementById("rg-correctivo").checked ? 1 : 0,
  };
  estado.recargar = () => abrirFichaOC(oc.numero);
  let ficha;
  if (renglon === null) {
    const precio = pesosACentavos(valor("rg-precio"));
    if (precio === null || Number.isNaN(precio)) { mostrarAviso("Escribí el precio unitario del renglón.", "error"); return; }
    if (datos.desglose_cantidad === null) { delete datos.desglose_cantidad; delete datos.desglose_unidad; delete datos.desglose_precio_centavos; }
    Object.assign(datos, { descripcion: valor("rg-descripcion"), codigo: valor("rg-codigo"), cantidad: valor("rg-cantidad"),
      unidad: valor("rg-unidad"), precio_centavos: precio });
    ficha = await api("POST", "/api/oc/" + encodeURIComponent(oc.numero) + "/renglones", datos);
  } else {
    const cambios = {};
    for (const [campo, nuevoValor] of Object.entries(datos)) {
      if ((renglon[campo] ?? null) !== nuevoValor) cambios[campo] = nuevoValor;
    }
    const subrenglones = subrenglonesDelEditor();
    if (subrenglones === null) return;
    const cambioSub = JSON.stringify(subrenglones) !== JSON.stringify((renglon.subrenglones || []).map(subrenglonPdf));
    const reparto = {};
    for (const ef of ["HBI", "CASPH"]) {
      const control = document.getElementById("rg-ef-" + ef);
      const texto = control ? control.value.trim().replace(",", ".") : "";
      if (texto && !/^\d+(\.\d+)?$/.test(texto)) { mostrarAviso("La cantidad de " + ef + " no es un número.", "error"); return; }
      if (texto) reparto[ef] = texto;
    }
    const anterior = renglon.por_efector || {};
    const cambioReparto = Boolean(document.getElementById("rg-ef-HBI"))
      && ["HBI", "CASPH"].some((ef) => (reparto[ef] ?? "") !== (anterior[ef] ?? ""));
    if (!Object.keys(cambios).length && !cambioSub && !cambioReparto) { mostrarAviso("No hay cambios para guardar.", "aviso"); return; }
    let version = renglon.version;
    if (Object.keys(cambios).length) {
      ficha = await api("PUT", "/api/oc/" + encodeURIComponent(oc.numero) + "/renglones/" + renglon.pos, { version, cambios });
      if (!ficha) return;
      version = ficha.renglones.find((x) => x.pos === renglon.pos).version;
    }
    if (cambioSub) {
      ficha = await api("PUT", "/api/oc/" + encodeURIComponent(oc.numero) + "/renglones/" + renglon.pos + "/subrenglones",
        { version, subrenglones });
      if (!ficha) return;
      version = ficha.renglones.find((x) => x.pos === renglon.pos).version;
    }
    if (cambioReparto) {
      ficha = await api("PUT", "/api/oc/" + encodeURIComponent(oc.numero) + "/renglones/" + renglon.pos + "/efectores",
        { version, por_efector: reparto });
    }
  }
  if (!ficha) return;
  ocEstado.ficha = ficha;
  pintarFichaOC(ficha);
  mostrarAviso("Renglón guardado.", "exito");
}

function mostrarAltaOC() {
  limpiarAvisos();
  ocEstado.ficha = null;
  const detalle = document.getElementById("oc-detalle");
  const efector = estado.efector === "CASPH" ? "CASPH" : "HBI";
  const formulario = el("form", { clase: "panel formulario", novalidate: true, onsubmit: crearOC },
    el("h2", { id: "oc-alta-titulo", tabindex: "-1", texto: "Nueva OC cargada a mano" }),
    el("p", { clase: "texto-suave", texto: "Para OC que todavía no aparecen en el z_compras2. Todos los datos quedan como cargados a mano." }),
    campoFormulario("alta-numero", "N° de OC", entrada("", { inputmode: "numeric" })),
    campoFormulario("alta-efector", "Efector", selector(efector, [["HBI", "HBI"], ["CASPH", "CASPH"]])),
    campoFormulario("alta-sap", "N° SAP del proveedor", entrada("", { inputmode: "numeric" })),
    campoFormulario("alta-razon", "Razón social (si el proveedor es nuevo)", entrada("")),
    campoFormulario("alta-fecha", "Fecha de la OC", entrada("", { type: "date" })),
    campoFormulario("alta-desde", "Vigencia desde", entrada("", { type: "date" })),
    campoFormulario("alta-hasta", "Vigencia hasta", entrada("", { type: "date" })),
    campoFormulario("alta-ca", "CA (licitación-año, por ejemplo 195-2025)", entrada("")),
    campoFormulario("alta-expediente", "Expediente de contratación (GDE)", entrada("", { clase: "mono" })),
    campoObjeto("alta-articulo", "alta-objeto", "al", "", "Objeto"),
    campoFormulario("alta-concepto", "Concepto corto (Texto SAP)", entrada("")),
    campoFormulario("alta-dia", "Día de inicio del período", entrada("1", { type: "number", min: "1", max: "28" })),
    el("h3", { texto: "Renglón 1" }),
    campoFormulario("alta-descripcion", "Descripción", entrada("")),
    campoFormulario("alta-cantidad", "Cantidad", entrada("1", { inputmode: "decimal" })),
    campoFormulario("alta-precio", "Precio unitario $", entrada("", { inputmode: "decimal" })),
    campoFormulario("alta-desglose-cantidad", "Desglose: cantidad (opcional, por ejemplo 9)", entrada("", { inputmode: "decimal" })),
    campoFormulario("alta-desglose-unidad", "Desglose: unidad", entrada("MES")),
    campoFormulario("alta-desglose-precio", "Desglose: precio por unidad $", entrada("", { inputmode: "decimal" })),
    el("div", { clase: "acciones" },
      el("button", { type: "submit", texto: "Crear OC" }),
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => vaciar(detalle) })));
  vaciar(detalle, formulario);
  document.getElementById("oc-alta-titulo").focus();
}

async function crearOC(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const valor = (id) => document.getElementById(id).value.trim();
  const precio = pesosACentavos(valor("alta-precio"));
  const precioDesglose = pesosACentavos(valor("alta-desglose-precio"));
  if (precio === null || Number.isNaN(precio)) { mostrarAviso("Escribí el precio unitario del renglón 1.", "error"); return; }
  if (Number.isNaN(precioDesglose)) { mostrarAviso("El precio del desglose no es un importe válido.", "error"); return; }
  const renglon = { pos: 1, descripcion: valor("alta-descripcion"), cantidad: valor("alta-cantidad") || "1", precio_centavos: precio };
  if (valor("alta-desglose-cantidad")) {
    Object.assign(renglon, { desglose_cantidad: valor("alta-desglose-cantidad"),
      desglose_unidad: valor("alta-desglose-unidad") || "MES", desglose_precio_centavos: precioDesglose });
  }
  const datos = {
    numero: valor("alta-numero"), efector: valor("alta-efector"), sap: valor("alta-sap"), razon_social: valor("alta-razon"),
    fecha_oc: valor("alta-fecha") || null, vig_desde: valor("alta-desde") || null, vig_hasta: valor("alta-hasta") || null,
    ca: valor("alta-ca"), expediente_contratacion: valor("alta-expediente"), objeto: valor("alta-objeto"),
    objeto_articulo: valor("alta-articulo"), concepto_corto: valor("alta-concepto"),
    dia_inicio_periodo: Number(valor("alta-dia") || "1"), renglones: [renglon],
  };
  const ficha = await api("POST", "/api/oc", datos);
  if (!ficha) return;
  ocEstado.ficha = ficha;
  pintarFichaOC(ficha);
  mostrarAviso("OC " + ficha.oc.numero + " creada.", "exito");
  listarOC();
}

// --- Área a cargo de la OC (sale del «Contacto de entrega» del PDF) ---------------------------------------------

async function cargarOpcionesArea() {
  const datos = await apiSilenciosa("/api/parametros");
  const control = document.getElementById("oc-area");
  if (!datos || !control) return;
  const areas = Object.keys((datos.parametros || {}).areas_responsables || {}).sort();
  const elegido = control.value;
  vaciar(control, ...[["", "Todas"], ...areas.map((a) => [a, a]), ["Sin área", "Sin área"]]
    .map(([v, t]) => el("option", { value: v, texto: t })));
  control.value = elegido;
}

/** «Área a cargo» en los datos de la ficha: el área, de dónde sale y un lápiz para cambiarla. */
function datoAreaOC(ficha) {
  const info = ficha.area;
  const contactos = (info.contactos || []).map((c) => [c.nombre, c.correo].filter(Boolean).join(" · ")).join("; ");
  const origen = info.manual
    ? "Fijada a mano" + (info.automatica && info.automatica !== info.area ? " (según el PDF: " + info.automatica + ")" : "")
    : (contactos ? "Según el contacto de entrega del PDF" : "El PDF todavía no se cargó o no trae contacto de entrega");
  return el("div", { clase: "dato dato-ancho" },
    el("dt", { texto: "Área a cargo" }),
    el("dd", {},
      el("div", { clase: "oc-con-lapiz" },
        el("span", { texto: info.area || "Sin área" }),
        botonLapiz("Cambiar el área a cargo de la OC " + ficha.oc.numero, () => abrirDialogoAreaOC(ficha))),
      el("span", { clase: "texto-suave dato-nota", texto: origen + (contactos ? ". Contacto de entrega: " + contactos : "") })));
}

function abrirDialogoAreaOC(ficha) {
  const anterior = document.getElementById("dialogo-area-oc");
  if (anterior) anterior.remove();
  const info = ficha.area;
  const automatica = info.automatica ? "Automática (según el PDF: " + info.automatica + ")" : "Automática (según el PDF: sin área)";
  const control = selector(info.manual || "", [["", automatica], ...(ficha.areas_disponibles || []).map((a) => [a, a]),
    ["Sin área", "Sin área"]]);
  control.id = "area-oc-valor";
  const dialogo = el("dialog", { id: "dialogo-area-oc", clase: "dialogo dialogo-mediano", "aria-labelledby": "area-oc-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "area-oc-titulo", texto: "Área a cargo de la OC " + ficha.oc.numero }),
      el("p", { clase: "texto-suave", texto: "Normalmente sale sola del contacto de entrega del PDF, comparado con los responsables "
        + "de cada área (se editan en Configuración). Elegí otra solo si esa no corresponde." })),
    el("div", { clase: "dialogo-cuerpo" }, campoFormulario("area-oc-valor", "Área", control)),
    el("div", { clase: "acciones dialogo-acciones" },
      el("button", { type: "button", texto: "Guardar", onclick: async () => {
        estado.recargar = () => { dialogo.close(); abrirFichaOC(ficha.oc.numero); };
        const nueva = await api("PUT", "/api/oc/" + encodeURIComponent(ficha.oc.numero) + "/area",
          { version: info.version, area: control.value });
        if (!nueva) { avisoEnDialogo(dialogo, ultimoError()); return; }
        dialogo.close();
        ocEstado.ficha = nueva;
        pintarFichaOC(nueva);
        mostrarAviso("Área a cargo: " + (nueva.area.area || "sin área") + ".", "exito");
      } }),
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() })));
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
}

// --- Bandeja «OC recibidas por mail» (NOTIFICACION OC en Gmail) -----------------------------------------------

async function pintarBandejaCorreo() {
  const destino = document.getElementById("oc-correo");
  if (!destino) return;
  if (ocEstado.ficha) { destino.hidden = true; return; }
  const [lista, conf] = [await apiSilenciosa("/api/correo/oc"), await apiSilenciosa("/api/correo/estado")];
  if (!lista || !conf || ocEstado.ficha) { vaciar(destino); return; }
  destino.hidden = false;
  const nuevas = lista.filter((x) => x.estado === "NUEVO");
  const buscar = el("button", { type: "button", clase: "secundario", texto: "Buscar mails ahora", onclick: async () => {
    buscar.disabled = true;
    buscar.textContent = "Buscando…";
    const resultado = await api("POST", "/api/correo/revisar", {});
    buscar.disabled = false;
    if (!resultado) { buscar.textContent = "Buscar mails ahora"; return; }
    mostrarAviso(resultado.nuevos ? (resultado.nuevos === 1 ? "Llegó 1 OC nueva por mail." : "Llegaron " + resultado.nuevos + " OC nuevas por mail.")
      : "No hay OC nuevas en el correo.", resultado.nuevos ? "exito" : "aviso");
    pintarBandejaCorreo();
    actualizarContadores();
  } });
  if (!conf.configurado && !lista.length) {
    vaciar(destino, el("p", { clase: "texto-suave nota-correo" }, "Las OC que manda Compras por mail («" + conf.asunto
      + "») pueden llegar solas: ", el("button", { type: "button", clase: "enlace", texto: "configurá el correo",
      onclick: () => mostrarPantalla("pantalla-configuracion", true) }), "."));
    return;
  }
  const estadoCorreo = conf.error
    ? el("div", { clase: "mensaje mensaje-error" }, el("p", { texto: "No se pudo leer el correo: " + conf.error }))
    : el("p", { clase: "texto-suave", texto: conf.configurado
      ? (conf.ultima_revision ? "Correo revisado por última vez el " + formatoFechaHora(conf.ultima_revision) + ". " : "")
        + (conf.revisar_solo ? "Se revisa automáticamente cada " + conf.minutos + " minutos." : "Se revisa con el botón «Buscar mails ahora».")
      : "El correo no está configurado en esta PC." });
  if (!lista.length) {
    vaciar(destino, el("div", { clase: "bandeja-correo bandeja-vacia" }, estadoCorreo,
      conf.configurado ? el("div", { clase: "acciones" }, buscar) : null));
    return;
  }
  const filas = lista.map((x) => {
    const ver = el("a", { clase: "boton-enlace", href: "/api/correo/adjuntos/" + x.id + "/pdf", target: "_blank", rel: "noopener",
      texto: "Ver PDF", "aria-label": "Ver el PDF " + (x.archivo || "") });
    const descartar = el("button", { type: "button", clase: "secundario", texto: "Descartar", "aria-label": "Descartar " + (x.archivo || "el mail"),
      onclick: async () => {
        const hecho = await api("POST", "/api/correo/adjuntos/" + x.id + "/estado", { version: x.version, estado: "DESCARTADO" });
        if (!hecho) return;
        mostrarAviso("Descartado de la bandeja (el mail sigue en el correo).", "exito");
        pintarBandejaCorreo();
        actualizarContadores();
      } });
    const revisar = x.estado === "NUEVO" ? el("button", { type: "button", texto: x.oc_existe ? "Comparar" : "Revisar y crear",
      onclick: () => revisarAdjuntos([x]) }) : null;
    const situacion = x.estado === "ILEGIBLE"
      ? el("span", { clase: "pastilla pastilla-error", texto: "No se pudo leer", title: x.detalle })
      : (x.oc_existe
        ? el("span", { clase: "pastilla pastilla-" + (x.pdf_cargado ? "neutra" : "info"), texto: x.pdf_cargado ? "Ya está, con PDF" : "Ya está, sin PDF" })
        : el("span", { clase: "pastilla pastilla-exito", texto: "OC nueva" }));
    return el("tr", {},
      el("td", { clase: "sin-corte", texto: fechaCorta(x.fecha_mail) || "—" }),
      el("td", { texto: x.numero_oc || "—" }),
      el("td", { clase: "izq" }, x.razon_social || x.asunto || "—",
        x.estado === "ILEGIBLE" && x.detalle ? el("span", { clase: "texto-suave dato-nota", texto: x.detalle }) : null),
      el("td", {}, situacion),
      el("td", {}, el("div", { clase: "acciones acciones-celda" }, revisar, x.ruta ? ver : null, descartar)));
  });
  vaciar(destino, el("div", { clase: "panel bandeja-correo" },
    el("div", { clase: "bandeja-encabezado" },
      el("h2", { clase: "titulo-chico", texto: "OC recibidas por mail (" + lista.length + ")" }),
      el("div", { clase: "acciones" },
        nuevas.length > 1 ? el("button", { type: "button", texto: "Revisar las " + nuevas.length, onclick: () => revisarAdjuntos(nuevas) }) : null,
        conf.configurado ? buscar : null)),
    estadoCorreo,
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-lista" },
      el("thead", {}, el("tr", {}, ...[["Mail"], ["OC"], ["Proveedor / asunto", "izq"], ["Situación"], [""]]
        .map(([t, c]) => el("th", { scope: "col", clase: c || null, texto: t })))),
      el("tbody", {}, ...filas)))));
}

/** Abre la misma ventana de «Nueva OC» («Confirmar datos (i/n)») con los PDF bajados del mail. */
async function revisarAdjuntos(adjuntos) {
  limpiarAvisos();
  await leerColaPdf(adjuntos.map((x) => ({ tipo: "leyendo", archivo: x.archivo || "OC " + x.numero_oc, correoId: x.id })));
}

// --- Nueva OC desde su PDF: se lee el PDF y se confirman los datos en una ventana ------------------------------

// --- Revisión de PDF de OC en una ventana: una o varias, «Confirmar datos (2/5)» ---------------------------------
// Cada PDF es una OC nueva (se confirman sus datos y se crea) o una que ya está (se compara y se aplica lo marcado).

const colaPdf = { items: [], i: 0, dialogo: null, alTerminar: null };

/** Lee los PDF elegidos en «Nueva OC» y abre la ventana para revisarlos uno por uno. */
async function procesarPdfsOC(archivos) {
  limpiarAvisos();
  await leerColaPdf(archivos.map((f) => ({ tipo: "leyendo", archivo: f.name, file: f })));
}

/** Formulario con el PDF del ítem: el archivo elegido o el adjunto guardado de un mail («OC recibidas por mail»). */
function formularioPdfItem(item) {
  const datos = new FormData();
  if (item.file) datos.append("archivo", item.file, item.file.name);
  else datos.append("correo_adjunto", String(item.correoId));
  return datos;
}

async function leerColaPdf(items, alTerminar) {
  abrirColaPdf(items, alTerminar || null);
  for (let n = 0; n < items.length; n++) {
    const item = items[n];
    if (colaPdf.dialogo) pintarLeyendo(n + 1, items.length, item.archivo);
    const respuesta = await api("POST", "/api/oc/pdf", formularioPdfItem(item));
    if (!respuesta) { Object.assign(item, { tipo: "error", error: ultimoError() }); continue; }
    if (!respuesta.existe) { Object.assign(item, { tipo: "nueva", leido: respuesta.leido }); continue; }
    const comparacion = await api("POST", "/api/oc/" + encodeURIComponent(respuesta.leido.numero) + "/pdf", formularioPdfItem(item));
    if (comparacion) {
      if (item.correoId) comparacion.correo_adjunto = item.correoId;
      Object.assign(item, { tipo: "comparar", comparacion });
    } else Object.assign(item, { tipo: "error", error: ultimoError() });
  }
  limpiarAvisos();
  if (colaPdf.dialogo) mostrarItemCola();
}

function ultimoError() {
  const aviso = document.querySelector("#avisos .mensaje-error p");
  const texto = aviso ? aviso.textContent : "No se pudo leer el PDF.";
  limpiarAvisos();
  return texto;
}

/** Copia el último error de la página a la ventana abierta (los avisos de atrás quedan tapados). */
function errorAlaVentana() {
  if (!colaPdf.dialogo) return;
  avisoEnDialogo(colaPdf.dialogo, ultimoError());
}

function abrirColaPdf(items, alTerminar) {
  if (colaPdf.dialogo) colaPdf.dialogo.close();
  const dialogo = el("dialog", { id: "dialogo-pdf-oc", clase: "dialogo", "aria-labelledby": "cola-titulo" });
  Object.assign(colaPdf, { items, i: 0, dialogo, alTerminar });
  dialogo.addEventListener("close", () => {
    dialogo.remove();
    if (colaPdf.dialogo === dialogo) colaPdf.dialogo = null;
    const hubo = items.some((x) => x.resultado === "creada" || x.resultado === "actualizada");
    if (hubo && items.some((x) => x.correoId)) { pintarBandejaCorreo(); actualizarContadores(); }
    if (hubo && !alTerminar && document.getElementById("oc-lista")) {
      const creadas = items.filter((x) => x.resultado === "creada");
      if (items.length === 1 && creadas.length === 1) abrirFichaOC(creadas[0].leido.numero);
      else if (ocEstado.ficha) abrirFichaOC(ocEstado.ficha.oc.numero); else listarOC();
    }
  });
  document.body.append(dialogo);
  dialogo.showModal();
  if (items.some((x) => x.tipo === "leyendo")) pintarLeyendo(1, items.length, items[0].archivo);
  else mostrarItemCola();
}

function encabezadoCola(titulo, detalle) {
  const total = colaPdf.items.length;
  return el("div", { clase: "dialogo-encabezado" },
    el("h2", { id: "cola-titulo", tabindex: "-1", texto: titulo }),
    detalle ? el("p", { clase: "texto-suave", texto: detalle }) : null,
    total > 1 ? el("div", { clase: "barra-progreso", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(total),
      "aria-valuenow": String(Math.min(colaPdf.i, total)) },
      el("span", { style: "width:" + Math.round(100 * Math.min(colaPdf.i, total) / total) + "%" })) : null);
}

function pintarLeyendo(n, total, archivo) {
  vaciar(colaPdf.dialogo, encabezadoCola("Leyendo los PDF (" + n + "/" + total + ")…", archivo), el("p", { texto: "Cargando…" }));
}

function siguienteDeCola(resultado) {
  const item = colaPdf.items[colaPdf.i];
  item.resultado = resultado;
  colaPdf.i += 1;
  if (colaPdf.items.length === 1 && colaPdf.dialogo) {
    colaPdf.dialogo.close();
    const numero = (item.leido && item.leido.numero) || (item.comparacion && item.comparacion.oc.numero) || "";
    if (resultado === "creada") mostrarAviso("Se creó la OC " + numero + " con los datos confirmados.", "exito");
    if (resultado === "actualizada") mostrarAviso("Se aplicó lo marcado del PDF a la OC " + numero + ".", "exito");
    return;
  }
  mostrarItemCola();
}

function mostrarItemCola() {
  const dialogo = colaPdf.dialogo;
  if (!dialogo) return;
  const { items, i } = colaPdf;
  if (i >= items.length) { pintarResumenCola(); return; }
  const item = items[i];
  const paso = items.length > 1 ? " (" + (i + 1) + "/" + items.length + ")" : "";
  const saltear = el("button", { type: "button", clase: "secundario", texto: items.length > 1 ? "Saltear" : "Cancelar",
    onclick: () => (items.length > 1 ? siguienteDeCola("salteada") : dialogo.close()) });
  const cancelarResto = items.length > 1 && i < items.length - 1
    ? el("button", { type: "button", clase: "enlace", texto: "Cancelar las que faltan", onclick: () => {
      for (let k = i; k < items.length; k++) items[k].resultado = items[k].resultado || "salteada";
      colaPdf.i = items.length; mostrarItemCola(); } })
    : null;
  if (item.tipo === "error") {
    vaciar(dialogo, encabezadoCola("No se pudo leer el PDF" + paso, item.archivo),
      el("div", { clase: "mensaje mensaje-error", role: "alert" }, el("p", { texto: item.error })),
      el("div", { clase: "acciones dialogo-acciones" },
        el("button", { type: "button", texto: items.length > 1 ? "Seguir" : "Cerrar",
          onclick: () => (items.length > 1 ? siguienteDeCola("error") : dialogo.close()) }), cancelarResto));
    document.getElementById("cola-titulo").focus();
    return;
  }
  if (item.tipo === "nueva") {
    const leido = item.leido;
    const crear = el("button", { type: "button", texto: items.length > 1 && i < items.length - 1 ? "Crear OC y seguir" : "Crear OC",
      onclick: async () => {
        crear.disabled = true;
        const ficha = await crearNuevaOC(dialogo, leido, item.archivo, item.correoId);
        crear.disabled = false;
        if (ficha) siguienteDeCola("creada");
      } });
    vaciar(dialogo, encabezadoCola("Confirmar datos" + paso + " — OC nueva " + (leido.numero || ""),
      item.archivo + ": revisá lo que se leyó del PDF y corregí lo que haga falta."),
      formularioNuevaOC(leido),
      el("div", { clase: "acciones dialogo-acciones" }, crear, saltear, cancelarResto));
    const objeto = document.getElementById("noc-objeto");
    if (objeto) objeto.focus();
    return;
  }
  // OC que ya está en el gestor: comparación con el PDF.
  const comparacion = item.comparacion;
  const cuerpo = el("div", {});
  const aplicar = el("button", { type: "button", texto: items.length > 1 && i < items.length - 1 ? "Aplicar y seguir" : "Aplicar lo marcado",
    onclick: async () => {
      aplicar.disabled = true;
      const ok = await aplicarPdfOC(cuerpo, comparacion, async (ficha) => {
        if (colaPdf.alTerminar) await colaPdf.alTerminar(ficha);
      });
      aplicar.disabled = false;
      if (ok) siguienteDeCola("actualizada");
    } });
  vaciar(dialogo, encabezadoCola("Confirmar datos" + paso + " — OC " + comparacion.oc.numero + " (ya está en el gestor)",
    item.archivo + ": tildá lo que querés tomar del PDF."), cuerpo,
    el("div", { clase: "acciones dialogo-acciones" }, aplicar, saltear, cancelarResto));
  pintarRevisionPdf(cuerpo, comparacion, null, { sinBotones: true });
}

function pintarResumenCola() {
  const dialogo = colaPdf.dialogo;
  const textos = { creada: "Creada", actualizada: "Actualizada", salteada: "Salteada", error: "No se pudo leer" };
  const tonos = { creada: "exito", actualizada: "info", salteada: "neutra", error: "error" };
  const cuenta = (r) => colaPdf.items.filter((x) => x.resultado === r).length;
  const filas = colaPdf.items.map((x) => el("tr", {},
    el("td", { clase: "izq", texto: x.archivo }),
    el("td", { texto: (x.leido && x.leido.numero) || (x.comparacion && x.comparacion.oc.numero) || "—" }),
    el("td", {}, el("span", { clase: "pastilla pastilla-" + (tonos[x.resultado] || "neutra"), texto: textos[x.resultado] || "Salteada" }))));
  vaciar(dialogo, encabezadoCola("Listo",
      [cuenta("creada") + " creadas", cuenta("actualizada") + " actualizadas", cuenta("salteada") + " salteadas",
        cuenta("error") ? cuenta("error") + " sin leer" : ""].filter(Boolean).join(" · ")),
    el("div", { clase: "tabla-desplazable" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", { scope: "col", clase: "izq", texto: "Archivo" }), el("th", { scope: "col", texto: "OC" }),
        el("th", { scope: "col", texto: "Resultado" }))),
      el("tbody", {}, ...filas))),
    el("div", { clase: "acciones dialogo-acciones" }, el("button", { type: "button", texto: "Cerrar", onclick: () => dialogo.close() })));
  document.getElementById("cola-titulo").focus();
}

function textoCantidad(valor) {
  return valor === null || valor === undefined ? "" : String(valor).replace(".", ",");
}

/** Formulario de la OC nueva con lo leído del PDF (va dentro de la ventana de revisión). */
function formularioNuevaOC(leido) {
  const efectorPorDefecto = leido.efector || (estado.efector === "CASPH" ? "CASPH" : "HBI");
  const tipo = selector(leido.tipo || "SERVICIO", [["SERVICIO", "Servicio"], ["BIEN", "Bien"], ["PROVISION", "Provisión"]]);
  const campo = (id, etiqueta, control, ayuda) => campoFormulario("noc-" + id, etiqueta, control, ayuda);
  const periodo = el("div", { clase: "grilla-dialogo", id: "noc-periodo" },
    campo("desde", "Vigencia desde", entrada(leido.vig_desde || "", { type: "date" })),
    campo("hasta", "Vigencia hasta", entrada(leido.vig_hasta || "", { type: "date" })),
    campo("dia", "Día de inicio del período", entrada(String(leido.dia_inicio_periodo || 1), { type: "number", min: "1", max: "28" }),
      "Sale del día en que arranca la vigencia (1 = mes calendario)."));
  const mostrarPeriodo = () => { periodo.hidden = tipo.value === "BIEN"; };
  const centralizada = casilla("noc-centralizada", "Es centralizada (UOC: Nivel central)", leido.centralizada === 1);

  const filas = (leido.renglones || []).map((r) => {
    const d = r.desglose || {};
    const celda = (campoR, valor, atributos) => el("td", {}, entrada(valor ?? "", Object.assign({
      "data-campo": campoR, "aria-label": campoR.replace(/_/g, " ") + " del renglón " + r.pos }, atributos || {})));
    return el("tr", { "data-pos": String(r.pos) },
      el("td", { clase: "numero", texto: String(r.pos) }),
      celda("codigo", r.codigo, { clase: "entrada-chica" }),
      celda("descripcion", r.descripcion),
      celda("cantidad", textoCantidad(r.cantidad), { inputmode: "decimal", clase: "entrada-chica" }),
      celda("unidad", r.unidad, { clase: "entrada-mini" }),
      celda("precio", formatoPesos(r.precio_centavos), { inputmode: "decimal", clase: "entrada-plata" }),
      celda("importe", formatoPesos(r.importe_centavos), { inputmode: "decimal", clase: "entrada-plata" }),
      celda("desglose_cantidad", textoCantidad(d.cantidad), { inputmode: "decimal", clase: "entrada-chica" }),
      celda("desglose_unidad", d.unidad || "", { clase: "entrada-mini" }),
      celda("desglose_precio", d.precio_centavos ? formatoPesos(d.precio_centavos) : "", { inputmode: "decimal", clase: "entrada-plata" }));
  });

  const avisos = (leido.avisos || []).length
    ? el("div", { clase: "mensaje mensaje-aviso" }, el("ul", { clase: "lista-avisos" }, ...leido.avisos.map((a) => el("li", { texto: a }))))
    : null;
  const textoCompleto = leido.objeto_completo
    ? el("details", {}, el("summary", { texto: "Texto completo del objeto en el PDF" }), el("p", { clase: "texto-suave", texto: leido.objeto_completo }))
    : null;

  const formulario = el("form", { clase: "formulario", novalidate: true, onsubmit: (e) => e.preventDefault() },
    avisos,
    el("div", { clase: "grilla-dialogo" },
      campo("numero", "N° de OC", entrada(leido.numero || "", { inputmode: "numeric" })),
      campo("efector", "Efector", selector(efectorPorDefecto, [["HBI", "HBI"], ["CASPH", "CASPH"]])),
      campo("tipo", "Tipo", tipo),
      campo("fecha", "Fecha de la OC", entrada(leido.fecha_oc || "", { type: "date" }))),
    el("div", { clase: "grilla-dialogo" },
      campo("sap", "N° SAP del proveedor", entrada(leido.sap || "", { inputmode: "numeric" })),
      campo("razon", "Razón social", entrada(leido.razon_social || ""))),
    campoObjeto("noc-articulo", "noc-objeto", leido.objeto_articulo, leido.objeto, "Objeto de la contratación (revisalo)", textoCompleto),
    periodo,
    el("div", { clase: "grilla-dialogo" },
      campo("ca", "CA (licitación-año)", entrada(leido.ca || "")),
      campo("expediente", "Expediente de contratación (GDE)", entrada(leido.expediente_contratacion || "", { clase: "mono" })),
      campo("gde", "N° GDE del PDF de la OC", entrada(leido.gde_pdf_oc || "", { clase: "mono" }))),
    el("div", { clase: "grilla-dialogo" },
      campo("concepto", "Concepto corto (Texto SAP)", entrada(""), "Opcional: lo podés completar después."),
      centralizada),
    el("h3", { texto: "Renglones" }),
    el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-renglones-dialogo" },
      el("thead", {}, el("tr", {}, ...["Rgl.", "Código", "Descripción", "Cantidad", "Unidad", "Precio $", "Importe $",
        "Desglose: cant.", "Unidad", "Precio $"].map((t) => el("th", { scope: "col", texto: t })))),
      el("tbody", {}, ...filas))),
  );
  formulario.addEventListener("change", (e) => { if (e.target === tipo) mostrarPeriodo(); });
  setTimeout(mostrarPeriodo, 0);
  return formulario;
}

/** Crea la OC con lo confirmado en la ventana; devuelve la ficha o null (el error queda en la ventana). */
async function crearNuevaOC(dialogo, leido, archivo, correoId) {
  const valor = (id) => document.getElementById("noc-" + id).value.trim();
  const renglones = [];
  for (const fila of dialogo.querySelectorAll("tbody tr")) {
    const v = (campoR) => fila.querySelector('[data-campo="' + campoR + '"]').value.trim();
    const pos = Number(fila.dataset.pos);
    const precio = pesosACentavos(v("precio"));
    const importe = pesosACentavos(v("importe"));
    if (precio === null || Number.isNaN(precio)) { avisoEnDialogo(dialogo, "Revisá el precio del renglón " + pos + "."); return null; }
    if (Number.isNaN(importe)) { avisoEnDialogo(dialogo, "Revisá el importe del renglón " + pos + "."); return null; }
    const renglon = { pos, codigo: v("codigo"), descripcion: v("descripcion"), cantidad: v("cantidad") || "1", unidad: v("unidad"),
      precio_centavos: precio };
    if (importe !== null) renglon.importe_centavos = importe;
    if (v("desglose_cantidad")) {
      const precioDesglose = pesosACentavos(v("desglose_precio"));
      if (precioDesglose === null || Number.isNaN(precioDesglose)) { avisoEnDialogo(dialogo, "Revisá el precio del desglose del renglón " + pos + "."); return null; }
      Object.assign(renglon, { desglose_cantidad: v("desglose_cantidad"), desglose_unidad: v("desglose_unidad") || "MES",
        desglose_precio_centavos: precioDesglose });
    }
    renglones.push(renglon);
  }
  const tipo = valor("tipo");
  const datos = {
    numero: valor("numero"), efector: valor("efector"), sap: valor("sap"), razon_social: valor("razon"),
    fecha_oc: valor("fecha") || null, tipo, ca: valor("ca"), expediente_contratacion: valor("expediente"),
    gde_pdf_oc: valor("gde"), objeto: valor("objeto"), objeto_articulo: document.getElementById("noc-articulo").value,
    concepto_corto: valor("concepto"), centralizada: document.getElementById("noc-centralizada").checked ? 1 : 0, renglones,
  };
  if (tipo !== "BIEN") {
    Object.assign(datos, { vig_desde: valor("desde") || null, vig_hasta: valor("hasta") || null,
      dia_inicio_periodo: Number(valor("dia") || "1") });
  }
  if (!datos.objeto) { avisoEnDialogo(dialogo, "Falta el objeto de la contratación."); return null; }
  const cabecera = Object.fromEntries(Object.entries(leido).filter(([k]) => k !== "renglones" && k !== "avisos"));
  const subrenglones = Object.fromEntries((leido.renglones || []).filter((r) => (r.subrenglones || []).length)
    .map((r) => [r.pos, r.subrenglones.map(subrenglonPdf)]));
  const ficha = await api("POST", "/api/oc/desde-pdf", { oc: datos, archivo: archivo || "", leido: cabecera, subrenglones,
    correo_adjunto: correoId || null });
  if (!ficha) { errorAlaVentana(); return null; }
  limpiarAvisos();
  return ficha;
}

/** Mensaje de error dentro de la ventana (los avisos de la página quedan tapados por el fondo del diálogo). */
function avisoEnDialogo(dialogo, texto) {
  let caja = dialogo.querySelector(".dialogo-error");
  if (!caja) {
    caja = el("div", { clase: "mensaje mensaje-error dialogo-error", role: "alert" }, el("p"));
    dialogo.querySelector(".dialogo-encabezado").after(caja);
  }
  caja.querySelector("p").textContent = texto;
  caja.scrollIntoView({ block: "nearest" });
}

// --- Expedientes: lista ------------------------------------------------------

const ESTADOS_TEXTO = {
  BORRADOR: "Borrador", CONTROLADO: "Controlado", EN_FIRMA: "En firma", FIRMADO: "Firmado", COMPLETO: "Completo", ENVIADO: "Enviado",
  CONTABILIZADO: "Contabilizado", CERRADO: "Cerrado", PENDIENTE: "Pendiente", ANULADO: "Anulado",
  RECIBIDO_MANTENIMIENTO: "Recibido de Mantenimiento", INFORME_ECONOMICO: "Informe económico", DEVUELTO: "Devuelto",
  PARA_FACTURAR: "Para facturar", ARMADO: "Armado", EN_DTO_ECONOMICO_CONTABLE: "En Dto. Económico Contable",
  FINALIZADO: "Finalizado",
};
const TONO_ESTADO = {
  BORRADOR: "", CONTROLADO: "info", EN_FIRMA: "violeta", FIRMADO: "violeta", COMPLETO: "exito", ENVIADO: "info", CONTABILIZADO: "exito",
  CERRADO: "exito", FINALIZADO: "exito", PENDIENTE: "aviso", ANULADO: "error", DEVUELTO: "aviso",
  RECIBIDO_MANTENIMIENTO: "info", INFORME_ECONOMICO: "info", PARA_FACTURAR: "info", ARMADO: "info",
  EN_DTO_ECONOMICO_CONTABLE: "violeta",
};

/** Estado del expediente como pastilla: la palabra siempre está; el color solo acompaña. */
function pastillaEstado(estadoExp) {
  const tono = TONO_ESTADO[estadoExp];
  return el("span", { clase: "pastilla" + (tono ? " pastilla-" + tono : ""), texto: ESTADOS_TEXTO[estadoExp] || estadoExp });
}

// Las centralizadas no son expedientes de pago: se validan desde «Centralizadas» o la ficha de la OC.
const TIPOS_EXPEDIENTE = [["COMUN", "Común"], ["CORRECTIVO", "Correctivo"], ["EVENTUAL", "Pago eventual"]];

const expEstado = { exp: null, ficha: null, paso: 1, sugerido: null, fuera: [], sii: null };

function cargarExpedientes() {
  if (expEstado.exp) {
    abrirExpediente(expEstado.exp.id, expEstado.paso);
  } else {
    mostrarLista();
  }
}

function mostrarLista() {
  expEstado.exp = null;
  expEstado.ficha = null;
  document.getElementById("asistente").hidden = true;
  document.getElementById("expedientes-lista-bloque").hidden = false;
  modoFicha("pantalla-expedientes", false);
  notarLugar();
  estado.recargar = cargarExpedientes;
  listarPendientes();
  pintarServiciosCasph();
  listarExpedientes();
}

async function listarExpedientes() {
  const lista = document.getElementById("expedientes-lista");
  cargando(lista);
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  for (const [clave, id] of [["estado", "filtro-estado"], ["periodo", "filtro-periodo"], ["sap", "filtro-sap"]]) {
    const valor = document.getElementById(id).value.trim();
    if (valor) parametros.set(clave, valor);
  }
  const todos = await api("GET", "/api/expedientes?" + parametros.toString());
  if (!todos) { vaciar(lista); return; }
  // Buscar: N°, OC, proveedor o factura (sin tildes ni mayúsculas).
  const buscado = normalizarBusqueda(document.getElementById("filtro-texto").value);
  const expedientes = buscado ? todos.filter((x) => normalizarBusqueda([x.id, x.oc, x.razon_social, x.factura, x.sap].join(" "))
    .includes(buscado)) : todos;
  if (!expedientes.length) {
    vaciar(lista, el("p", { clase: "texto-suave", texto: "No hay expedientes con esos filtros." }));
    return;
  }
  const cuentas = Object.fromEntries(VISTAS_EXPEDIENTES.map(([clave, , filtro]) => [clave, expedientes.filter(filtro).length]));
  const vista = VISTAS_EXPEDIENTES.find(([clave]) => clave === expEstado.vista) || VISTAS_EXPEDIENTES[0];
  const visibles = expedientes.filter(vista[2]);
  vaciar(lista,
    barraLista(VISTAS_EXPEDIENTES.map(([clave, texto]) => [clave, texto, cuentas[clave]]), vista[0],
      (clave) => { expEstado.vista = clave; listarExpedientes(); }, cuentaDe(visibles.length, "expediente", "expedientes"),
      botonesExporte("expedientes", {
        efector: estado.efector === "Ambos" ? "" : estado.efector,
        estado: document.getElementById("filtro-estado").value.trim(),
        periodo: document.getElementById("filtro-periodo").value.trim(),
        sap: document.getElementById("filtro-sap").value.trim(),
      }, "de todos los expedientes"),
      "Vistas de expedientes"),
    visibles.length ? tablaExpedientesLista(visibles) : el("p", { clase: "texto-suave", texto: "No hay expedientes en esta vista." }));
}

function normalizarBusqueda(texto) {
  return String(texto || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
}

// Inicio: cuántas alertas se ven de entrada en «Para hoy» (las más urgentes primero); el resto, en «Ver N más».
const ALERTAS_A_LA_VISTA = 8;

// Vistas guardadas de la lista: [clave, título, filtro].
const VISTAS_EXPEDIENTES = [
  ["en_curso", "En curso", (x) => !ESTADOS_TERMINADOS.has(x.estado) && x.estado !== "ANULADO"],
  ["a_la_firma", "A la firma", (x) => x.instancia && x.instancia.texto === "A la firma"],
  ["para_entregar", "Para entregar", (x) => ["FIRMADO", "COMPLETO"].includes(x.estado) && !x.entrega_id],
  ["con_consultas", "Con consultas", (x) => x.comunicaciones_pendientes > 0],
  ["todos", "Todos", () => true],
];

/** Tabla de expedientes: «N° 6 · PROVEEDOR», OC, período, factura, importe, instancia, avance y consultas. */
function tablaExpedientesLista(expedientes) {
  const filas = expedientes.map((x) => {
    const abrir = () => abrirExpedienteDesdeOC(x.id, null);
    const avance = x.avance || [];
    const hechas = avance.filter(Boolean).length;
    const actual = avance.indexOf(false);
    return filaLista(abrir,
      celdaPrincipal("N° " + x.id, "Abrir el expediente " + x.id, x.razon_social || "Sin proveedor", abrir,
        x.anotaciones_importantes ? signoAtencion(x.anotaciones_importantes) : null),
      el("td", { clase: "mono", texto: x.oc || "—" }),
      el("td", { texto: x.periodo || "—" }),
      el("td", { clase: "mono sin-corte", texto: x.factura || "—" }),
      el("td", { clase: "numero sin-corte", texto: x.importe_centavos == null ? "—" : formatoPesos(x.importe_centavos) }),
      el("td", {}, x.instancia ? pastillaInstancia(x.instancia) : pastillaEstado(x.estado)),
      el("td", { title: hechas + " de " + avance.length + " etapas" }, el("span", { clase: "avance", role: "img",
        "aria-label": hechas + " de " + avance.length + " etapas hechas" },
      ...avance.map((h, i) => el("i", { clase: h ? "hecha" : i === actual ? "actual" : null })))),
      el("td", {}, x.comunicaciones_pendientes ? el("span", { clase: "pastilla pastilla-aviso", texto: String(x.comunicaciones_pendientes) })
        : el("span", { clase: "texto-suave", texto: "—" })));
  });
  return tablaLista([["Expediente", "izq"], ["OC"], ["Período"], ["Factura"], ["Importe $"], ["Instancia"], ["Avance"], ["Consultas"]], filas);
}

// --- Expedientes: asistente ------------------------------------------------

/** Anular (no se borra nada): queda en estado Anulado con su motivo y deja de contar para consumo y duplicados. */
function abrirDialogoAnular() {
  const exp = expEstado.exp;
  if (!exp) return;
  const anterior = document.getElementById("dialogo-anular");
  if (anterior) anterior.remove();
  const motivo = el("textarea", { id: "anular-motivo", rows: "3" });
  const cosa = exp.tipo === "CENTRALIZADA" ? "validación" : "expediente";
  const confirmar = el("button", { type: "button", clase: "boton-peligro-lleno", texto: "Anular " + cosa + " " + exp.id });
  const dialogo = el("dialog", { id: "dialogo-anular", clase: "dialogo dialogo-mediano", "aria-labelledby": "anular-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "anular-titulo", texto: "Anular " + (cosa === "validación" ? "la validación " : "el expediente ") + exp.id }),
      el("p", { clase: "texto-suave", texto: "No se borra: queda en estado «Anulado» con el motivo, deja de contar para el consumo "
        + "de la OC y para los controles de factura repetida, y se puede consultar igual." })),
    el("div", { clase: "campo campo-ancho" },
      el("label", { for: "anular-motivo", texto: "Motivo (obligatorio)" }), motivo,
      el("p", { clase: "texto-suave", texto: "Por ejemplo: «Duplicado del expediente 118»." })),
    el("div", { clase: "acciones dialogo-acciones" }, confirmar,
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() })));
  confirmar.addEventListener("click", async () => {
    const texto = motivo.value.trim();
    if (!texto) { avisoEnDialogo(dialogo, "Escribí el motivo de la anulación."); motivo.focus(); return; }
    confirmar.disabled = true;
    estado.recargar = () => { dialogo.close(); abrirExpediente(exp.id, expEstado.paso); };
    const anulado = await api("POST", "/api/expedientes/" + exp.id + "/anular", { version: exp.version, motivo: texto });
    confirmar.disabled = false;
    if (!anulado) { avisoEnDialogo(dialogo, ultimoError()); return; }
    dialogo.close();
    mostrarLista();
    mostrarAviso("Expediente " + exp.id + " anulado: " + texto, "exito");
  });
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
  motivo.focus();
}

/** Carpeta de la documentación del expediente: la ruta, «Abrir carpeta» (en el explorador de esta PC) y el lápiz para cambiarla. */
function pintarCarpeta(editando) {
  const caja = document.getElementById("asistente-carpeta");
  const exp = expEstado.exp;
  caja.hidden = !exp || !exp.datos;
  if (caja.hidden) { vaciar(caja); return; }
  const ruta = exp.datos.carpeta || "";
  if (!editando && !ruta) {
    vaciar(caja, el("button", { type: "button", clase: "secundario", texto: "+ Carpeta de la documentación",
      onclick: () => { pintarCarpeta(true); document.getElementById("carpeta-ruta").focus(); } }));
    return;
  }
  if (editando) {
    const campo = entrada(ruta, { id: "carpeta-ruta", clase: "mono", autocomplete: "off", spellcheck: "false",
      placeholder: "Por ejemplo C:\\Users\\...\\Expedientes\\2026\\EFIA 08-26" });
    vaciar(caja, el("form", { clase: "formulario carpeta-form", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      limpiarAvisos();
      estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
      const actualizado = await api("PUT", "/api/expedientes/" + exp.id + "/carpeta", { version: exp.version, carpeta: campo.value });
      if (!actualizado) return;
      expEstado.exp = actualizado;
      pintarEncabezadoAsistente();
      mostrarAviso(actualizado.datos.carpeta ? "Carpeta guardada." : "Carpeta quitada.", "exito");
    } },
    campoFormulario("carpeta-ruta", "Carpeta de la documentación", campo,
      "Copiá la ruta desde el explorador (clic derecho en la carpeta → «Copiar como ruta», o la barra de direcciones) y pegala acá."),
    el("div", { clase: "acciones" }, el("button", { type: "submit", clase: "secundario", texto: "Guardar carpeta" }),
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => pintarCarpeta(false) }))));
    return;
  }
  vaciar(caja, el("div", { clase: "acciones" },
    el("button", { type: "button", texto: "Abrir carpeta", title: ruta, onclick: async () => {
      limpiarAvisos();
      if (await api("POST", "/api/expedientes/" + exp.id + "/carpeta/abrir", {})) mostrarAviso("Se abrió la carpeta en el explorador.", "exito");
    } }),
    el("span", { clase: "mono texto-suave ruta-carpeta", texto: ruta }),
    botonLapiz("Cambiar la carpeta de la documentación", () => pintarCarpeta(true))));
}

function mostrarAsistente() {
  document.getElementById("expedientes-lista-bloque").hidden = true;
  document.getElementById("asistente").hidden = false;
  modoFicha("pantalla-expedientes", true);
}

/** Con un registro abierto (expediente, OC, entrega, proveedor) la cabecera de la lista queda solo con el título. */
function modoFicha(seccion, abierta) {
  document.getElementById(seccion).classList.toggle("con-ficha", Boolean(abierta));
}

function iniciales(texto) {
  const palabras = String(texto || "").replace(/[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9 ]/g, " ").split(/\s+/)
    .filter((p) => p && !["SA", "SRL", "S", "A", "R", "L", "DE", "Y"].includes(p.toUpperCase()));
  return ((palabras[0] || "?")[0] + ((palabras[1] || "")[0] || "")).toUpperCase();
}

function tarjetaResumen(rotulo, valor, nota, mono) {
  return el("div", { clase: "tarjeta-resumen" },
    el("div", { clase: "tarjeta-rotulo", texto: rotulo }),
    valor instanceof Node ? el("div", { clase: "tarjeta-valor" }, valor)
      : el("div", { clase: "tarjeta-valor" + (mono ? " mono" : "") + (valor ? "" : " texto-suave"), texto: valor || "—" }),
    nota ? el("div", { clase: "tarjeta-nota", texto: nota }) : null);
}

function pastillaInstancia(instancia) {
  return el("span", { clase: "pastilla pastilla-" + (instancia.tono || "neutra"), texto: instancia.texto });
}

/** Cabecera del registro: título, resumen (factura, remitos, EX, instancia), solapas y la columna de detalles. */
function pintarEncabezadoAsistente() {
  const { exp, ficha } = expEstado;
  const titulo = document.getElementById("asistente-titulo");
  const resumen = document.getElementById("asistente-resumen");
  const tarjetas = document.getElementById("asistente-tarjetas");
  const detalles = document.getElementById("asistente-detalles");
  pintarCarpeta();
  if (!exp || !exp.datos) {
    document.getElementById("asistente-anular").hidden = true;
    document.getElementById("asistente-avatar").textContent = "+";
    titulo.textContent = "Nuevo expediente";
    resumen.textContent = "Elegí el tipo y la OC para empezar.";
    vaciar(tarjetas); vaciar(detalles); vaciar(document.getElementById("asistente-solapas")); vaciar(document.getElementById("asistente-aviso"));
    vaciar(document.getElementById("asistente-actividad"));
    return;
  }
  const central = exp.tipo === "CENTRALIZADA";
  // Una validación centralizada no es un expediente: se valida y se manda la Nota a Central.
  document.getElementById("asistente-volver").textContent = central ? "‹ Volver a Centralizadas" : "‹ Volver a la lista";
  document.getElementById("asistente-anular").textContent = central ? "Anular validación…" : "Anular expediente…";
  document.getElementById("asistente-avatar").textContent = iniciales(exp.razon_social);
  vaciar(titulo, document.createTextNode(exp.razon_social || "Sin proveedor"), " ",
    exp.instancia && !central ? pastillaInstancia(exp.instancia)
      : el("span", { clase: "pastilla pastilla-" + (TONO_ESTADO[exp.estado] || "neutra"), texto: ESTADOS_CENTRALIZADA_TEXTO[exp.estado] || exp.estado }),
    exp.anotaciones_importantes ? " " : null,
    exp.anotaciones_importantes ? el("button", { type: "button", clase: "atencion-chip", onclick: () => mostrarSolapa("anotaciones"),
      title: "Ver las anotaciones importantes" }, signoAtencion(exp.anotaciones_importantes),
    exp.anotaciones_importantes === 1 ? "1 anotación importante" : exp.anotaciones_importantes + " anotaciones importantes") : null);
  document.getElementById("asistente-anular").hidden = exp.estado === "ANULADO";
  resumen.textContent = [
    (central ? "Validación " : "Expediente ") + exp.id,
    exp.oc ? "OC " + exp.oc : "sin OC",
    exp.periodo ? nombrePeriodo(exp.periodo) : "período sin definir",
    ficha && ficha.oc ? ({ BIEN: "Bien", SERVICIO: "Servicio", PROVISION: "Provisión" }[ficha.oc.tipo] || "") : "",
    central ? "centralizada · " + exp.efector : "",
    ficha && ficha.oc && ficha.oc.comodato ? "con comodato" : "",
  ].filter(Boolean).join(" · ");
  // Resumen: lo que se mira todos los días mientras el trámite tarda.
  const datos = exp.datos;
  const factura = datos.factura || {};
  const remitos = (datos.remitos || []).filter((r) => !r.es_equipo_comodato);
  const gde = datos.gde || {};
  const instancia = exp.instancia || { texto: ESTADOS_TEXTO[exp.estado] || exp.estado, tono: TONO_ESTADO[exp.estado] };
  // Expediente común de una OC centralizada (creado antes de que el programa lo impidiera): se ofrece convertirlo.
  vaciar(document.getElementById("asistente-aviso"), exp.oc_centralizada ? el("div", { clase: "mensaje mensaje-aviso" },
    el("p", { texto: "La OC " + exp.oc + " es centralizada: no lleva expediente de pago (la factura y el SII los hace Nivel Central). "
      + "Se valida con remitos, certificado, documentación respaldatoria y la Nota a Central." }),
    el("button", { type: "button", texto: "Pasar a validación centralizada", onclick: async () => {
      if (!window.confirm("¿Pasar el expediente " + exp.id + " a validación centralizada? Se conservan los remitos y el período.")) return;
      limpiarAvisos();
      const nuevo = await api("POST", "/api/expedientes/" + exp.id + "/a-centralizada", { version: exp.version });
      if (!nuevo) return;
      mostrarAviso("El expediente " + exp.id + " ahora es una validación centralizada.", "exito");
      abrirExpediente(exp.id, 2);
    } })) : null);
  if (central) {
    const c = datos.centralizada || {};
    const requeridos = (ficha && ficha.oc && ficha.oc.doc_requerida_central) || [];
    const reunidos = requeridos.filter((d) => (c.documentos || {})[d]).length;
    vaciar(tarjetas,
      tarjetaResumen(remitos.length > 1 ? "Remitos" : "Remito", remitos.length ? remitos[0].numero : "",
        remitos.length ? (remitos.length > 1 ? "+" + (remitos.length - 1) + " más" : "1 remito") : "Falta cargar", true),
      tarjetaResumen("CV firmado (IF)", c.numero_cv || "", c.numero_cv ? "Firmado" : "Sin firmar", true),
      tarjetaResumen("Documentación", requeridos.length ? reunidos + " de " + requeridos.length : "",
        requeridos.length ? (reunidos === requeridos.length ? "Completa" : "Falta reunir") : "Sin lista en la OC"),
      tarjetaResumen("Nota a Central", c.numero_nota || "",
        c.fecha_envio ? "Enviada el " + fechaCorta(c.fecha_envio) : (exp.estado === "ENVIADO" ? "Enviada" : "Sin enviar"), true));
  } else vaciar(tarjetas,
    tarjetaResumen("Factura", factura.numero || "", factura.numero ? [factura.centavos != null ? "$ " + formatoPesos(factura.centavos) : "",
      factura.fecha ? fechaCorta(factura.fecha) : ""].filter(Boolean).join(" · ") : "Falta cargar", true),
    tarjetaResumen(remitos.length > 1 ? "Remitos" : "Remito", remitos.length ? remitos[0].numero : "",
      remitos.length ? (remitos.length > 1 ? "+" + (remitos.length - 1) + " más · " : "") + (remitos[0].fecha ? fechaCorta(remitos[0].fecha) : "sin fecha")
        : "Falta cargar", true),
    tarjetaResumen("Expediente (EX)", gde.expediente ? gde.expediente.replace(/-\s*-?INSSJP.*$/, "") : "",
      gde.expediente ? "Caratulado" : "Sin caratular", true),
    tarjetaResumen("Instancia", pastillaInstancia(instancia), instancia.detalle || ""));
  // Solapas: Trámite · Comunicaciones · Anotaciones · Historial
  const solapas = [["tramite", "Trámite"], ["comunicaciones", "Comunicaciones"], ["anotaciones", "Anotaciones"], ["historial", "Historial"]];
  vaciar(document.getElementById("asistente-solapas"), ...solapas.map(([clave, texto]) => el("button", {
    type: "button", role: "tab", "aria-selected": (expEstado.solapa || "tramite") === clave ? "true" : "false",
    onclick: () => mostrarSolapa(clave) }, texto,
  clave === "comunicaciones" && exp.comunicaciones_pendientes
    ? el("span", { clase: "pastilla pastilla-aviso solapa-cuenta", texto: exp.comunicaciones_pendientes + " sin responder" }) : null,
  clave === "anotaciones" && exp.anotaciones_importantes ? signoAtencion(exp.anotaciones_importantes, "solapa-cuenta") : null,
  clave === "anotaciones" && !exp.anotaciones_importantes && exp.anotaciones_abiertas
    ? el("span", { clase: "pastilla pastilla-neutra solapa-cuenta", texto: String(exp.anotaciones_abiertas) }) : null)));
  // Detalles (columna derecha)
  const oc = ficha && ficha.oc ? ficha.oc : {};
  const tramite = datos.tramite || {};
  const dato = (rotulo, ...valor) => el("div", { clase: "atributo" }, el("dt", { texto: rotulo }), el("dd", {}, ...valor));
  vaciar(detalles, el("h3", { clase: "lateral-titulo", texto: "Detalles" }), el("dl", { clase: "atributos" },
    dato("Proveedor", exp.sap ? el("button", { type: "button", clase: "enlace", texto: exp.razon_social || "SAP " + exp.sap,
      onclick: () => abrirProveedor(exp.sap) }) : "—", exp.sap ? el("span", { clase: "texto-suave bloque", texto: "SAP " + exp.sap }) : null),
    dato("OC", exp.oc ? el("button", { type: "button", clase: "enlace mono", texto: exp.oc,
      onclick: () => { ocEstado.ficha = { oc: { numero: exp.oc } }; mostrarPantalla("pantalla-oc", true); } }) : "—"),
    oc.objeto ? dato("Objeto", oc.objeto) : null,
    dato("Período", exp.periodo ? nombrePeriodo(exp.periodo) : "—", " ",
      exp.periodo ? el("span", { clase: "pastilla pastilla-" + (exp.periodo_manual ? "exito" : "aviso"),
        texto: exp.periodo_manual ? "Confirmado" : "Sugerido" }) : null),
    dato("Importe", factura.centavos != null ? "$ " + formatoPesos(factura.centavos) : "—"),
    dato("Efector", exp.efector),
    dato("Tipo", central ? "Validación centralizada" : (TIPOS_EXPEDIENTE.find(([v]) => v === exp.tipo) || [null, exp.tipo])[1]),
    dato("Estado", ESTADOS_TEXTO[exp.estado] || exp.estado),
    exp.entrega_id ? dato("Entrega", el("button", { type: "button", clase: "enlace", texto: "Ver la entrega",
      onclick: () => { entEstado.abierta = exp.entrega_id; mostrarPantalla("pantalla-entregas", true); } })) : null,
    tramite.factura_sap_doc ? dato("Factura SAP", el("span", { clase: "mono", texto: documentosSap(tramite) }), " ",
      pastillaFacturaSap(tramite)) : null));
  const historial = (datos.historial || []).slice(-4).reverse();
  vaciar(document.getElementById("asistente-actividad"), el("h3", { clase: "lateral-titulo", texto: "Actividad reciente" }),
    el("dl", { clase: "atributos" }, ...historial.map((h) => dato(formatoFechaHora(h.fecha),
      (ACCIONES_HISTORIAL[h.accion] || h.accion.charAt(0) + h.accion.slice(1).toLowerCase().replace(/_/g, " "))))));
  mostrarSolapa(expEstado.solapa || "tramite", true);
}

function nombrePeriodo(periodo) {
  const [anio, mes] = String(periodo).split("-").map(Number);
  return mes ? MESES_NOMBRE[mes - 1].replace(/^./, (c) => c.toUpperCase()) + " " + anio : periodo;
}

/** Solapas del registro: el trámite (etapas), las comunicaciones del expediente y su historial completo. */
function mostrarSolapa(clave, sinPintar) {
  expEstado.solapa = clave;
  document.getElementById("asistente-tramite").hidden = clave !== "tramite";
  document.querySelector('nav[aria-label="Etapas del expediente"]').hidden = clave !== "tramite";
  document.getElementById("asistente-comunicaciones").hidden = clave !== "comunicaciones";
  document.getElementById("asistente-historial").hidden = clave !== "historial";
  document.getElementById("asistente-anotaciones").hidden = clave !== "anotaciones";
  for (const boton of document.querySelectorAll("#asistente-solapas button")) {
    boton.setAttribute("aria-selected", boton.textContent.toLowerCase().startsWith(clave === "tramite" ? "trámite" : clave) ? "true" : "false");
  }
  if (sinPintar) return;
  const exp = expEstado.exp;
  if (clave === "comunicaciones") {
    panelComunicaciones(document.getElementById("asistente-comunicaciones"),
      { expediente_id: exp.id, sap: exp.sap, titulo: "Comunicaciones del expediente " + exp.id,
        alCambiar: async () => { const nuevo = await api("GET", "/api/expedientes/" + exp.id); if (nuevo) { expEstado.exp = nuevo; pintarEncabezadoAsistente(); } } });
  } else if (clave === "anotaciones") {
    panelAnotaciones(document.getElementById("asistente-anotaciones"));
  } else if (clave === "historial") {
    const historial = (exp.datos.historial || []).slice().reverse();
    vaciar(document.getElementById("asistente-historial"), el("div", { clase: "panel" }, el("h3", { texto: "Historial" }),
      tabla(["Fecha", "Usuario", "Acción", "Estado"], historial.map((h) => [formatoFechaHora(h.fecha), h.usuario,
        (ACCIONES_HISTORIAL[h.accion] || h.accion) + (h.motivo ? " (" + h.motivo + ")" : ""),
        (h.desde ? (ESTADOS_TEXTO[h.desde] || h.desde) + " → " : "") + (ESTADOS_TEXTO[h.estado] || h.estado)]))));
  }
}

// Validación centralizada: 4 pasos propios (no hay factura, SII ni autorización: eso lo hace Nivel Central).
// Sin paso «OC y período»: el período se elige arriba de los remitos (los contenedores siguen siendo 2 a 5).
const PASOS_CENTRALIZADA = { 2: "1. Remitos y certificado", 3: "2. CV firmado",
  4: "3. Documentación respaldatoria", 5: "4. Nota a Central" };
const ESTADOS_CENTRALIZADA_TEXTO = { BORRADOR: "En curso", CONTROLADO: "En curso", EN_FIRMA: "En curso", FIRMADO: "CV firmado",
  ENVIADO: "Validado", ANULADO: "Anulada" };

function esCentralizada() {
  return Boolean(expEstado.exp && expEstado.exp.tipo === "CENTRALIZADA");
}

// Pasos del asistente: [contenedor, título]. El expediente común sigue el orden real del trámite (sin paso «OC y
// período»: el período se elige arriba de los remitos, el contenedor 1 queda para el alta); los demás tipos,
// el asistente clásico. Los contenedores 8 a 14 son los pasos nuevos del trámite (los 4 a 7 quedan para los clásicos).
const PASOS_TRAMITE = [
  [2, "1. Remitos"], [8, "2. Certificado de validación"], [9, "3. Ingreso en SAP"],
  [3, "4. Factura y SII"], [10, "5. Caratulación"], [11, "6. Carga en GDE"], [12, "7. Factura en SAP"],
  [14, "8. Cierre"],
];
// Qué etapa del resumen (negocio.ETAPAS) corresponde a cada paso del trámite.
const ETAPA_DE_PASO = { 2: "remitos", 8: "cv", 9: "ingreso_sap", 3: "factura", 10: "caratulacion", 11: "gde", 12: "factura_sap", 14: "cierre" };
const PASOS_CLASICOS = [[1, "1. OC y período"], [2, "2. Remitos"], [3, "3. Factura y SII"], [4, "4. Controles"],
  [5, "5. Textos"], [6, "6. Documentos"], [7, "7. Estado"]];
// Pasos del asistente clásico que en el trámite viven en otro lado (controles → caratulación, GDE, estado → cierre).
const PASO_CLASICO_EN_TRAMITE = { 4: 10, 5: 10, 6: 11, 7: 14 };

function esTramite() {
  return Boolean(expEstado.exp && expEstado.exp.tipo === "COMUN");
}

function pasosDelAsistente() {
  if (esCentralizada()) return Object.entries(PASOS_CENTRALIZADA).map(([n, t]) => [Number(n), t]);
  return esTramite() ? PASOS_TRAMITE : PASOS_CLASICOS;
}

function tituloPaso(n, porDefecto) {
  const paso = pasosDelAsistente().find(([m]) => m === n);
  return paso ? paso[1] : porDefecto;
}

/** Botón para seguir al paso que viene en el orden del asistente. */
function botonSiguiente(clase) {
  const pasos = pasosDelAsistente();
  const i = pasos.findIndex(([n]) => n === expEstado.paso);
  const siguiente = i >= 0 ? pasos[i + 1] : null;
  if (!siguiente) return null;
  return el("button", { type: "button", clase: clase === undefined ? "secundario" : clase, texto: "Seguir: " + siguiente[1],
    onclick: () => { limpiarAvisos(); mostrarPaso(siguiente[0]); } });
}

/** Paso en el que conviene abrir un expediente común según lo que ya tiene hecho. */
function pasoSegunEstado(exp) {
  if (!exp || exp.tipo !== "COMUN") return 1;
  const tramite = exp.datos.tramite || {};
  const gde = exp.datos.gde || {};
  if (exp.estado === "BORRADOR") {
    if (!(exp.datos.remitos || []).length) return 2;
    if (!tramite.cv_en_firma && !gde.cv) return 8;
    if (!tramite.ingreso_sap) return 9;
    if (!(exp.datos.factura || {}).numero) return 3;
    return 10;
  }
  if (exp.estado === "CONTROLADO" || exp.estado === "EN_FIRMA") return gde.factura && !tramite.factura_sap ? 12 : 11;
  return 14;
}

function mostrarPaso(paso) {
  if (!expEstado.exp && paso !== 1) paso = 1;
  const pasos = pasosDelAsistente();
  if (esTramite() && PASO_CLASICO_EN_TRAMITE[paso]) paso = PASO_CLASICO_EN_TRAMITE[paso];
  if (!pasos.some(([n]) => n === paso)) paso = expEstado.exp ? pasos[0][0] : 1;
  expEstado.paso = paso;
  for (let n = 1; n <= 14; n++) document.getElementById("asistente-paso-" + n).hidden = n !== paso;
  if (expEstado.solapa && expEstado.solapa !== "tramite") mostrarSolapa("tramite", true);
  const lista = document.getElementById("asistente-pasos");
  const etapas = esTramite() && expEstado.exp && expEstado.exp.etapas
    ? Object.fromEntries(expEstado.exp.etapas.map((e) => [e.clave, e])) : null;
  lista.classList.toggle("etapas", Boolean(etapas));
  vaciar(lista, ...pasos.map(([n, texto], i) => {
    const etapa = etapas ? etapas[ETAPA_DE_PASO[n]] : null;
    const nombre = etapas ? texto.replace(/^\d+\.\s*/, "") : texto;
    return el("li", { clase: etapa && etapa.hecha ? "hecha" : null },
      el("button", { type: "button", disabled: !expEstado.exp && n !== 1, "aria-current": n === paso ? "step" : null,
        title: etapa ? etapa.detalle : null, onclick: () => { limpiarAvisos(); mostrarPaso(n); } },
      etapas ? el("span", { clase: "etapa-n", "aria-hidden": "true", texto: etapa && etapa.hecha ? "✓" : String(i + 1) }) : null,
      el("span", { clase: "etapa-nombre" }, nombre,
        etapa ? el("span", { clase: "etapa-det", texto: (etapa.hecha ? "Hecho · " : "") + etapa.detalle }) : null)));
  }));
  const pintores = esCentralizada()
    ? { 1: pintarPaso1, 2: pintarPaso2, 3: pintarPasoCvFirmado, 4: pintarPasoDocumentacionCentral, 5: pintarPasoNotaCentral }
    : { 1: pintarPaso1, 2: pintarPaso2, 3: pintarPaso3, 4: pintarPaso4, 5: pintarPaso5, 6: pintarPaso6, 7: pintarPaso7,
      8: pintarPasoCertificado, 9: pintarPasoIngresoSap, 10: pintarPasoCaratulacion, 11: pintarPasoGde,
      12: pintarPasoFacturaSap, 14: pintarPasoCierre };
  if (pintores[paso]) pintores[paso]();
}

/** Paso 3 de una validación centralizada: el N° de IF del certificado de validación firmado. */
function pintarPasoCvFirmado() {
  const contenedor = document.getElementById("asistente-paso-3");
  const central = expEstado.exp.datos.centralizada || {};
  const campo = entradaGde("central-cv", "N° de IF del certificado de validación firmado", central.numero_cv);
  vaciar(contenedor,
    el("h3", { texto: tituloPaso(3, "CV firmado").replace("CV firmado", "Certificado de validación firmado") }),
    el("p", { clase: "texto-suave", texto: "Bajá el certificado, hacelo firmar en GDE y cargá acá su número de IF." }),
    el("div", { clase: "acciones" }, botonCertificado("secundario")),
    el("form", { clase: "formulario", novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      if (await guardarCentral({ numero_cv: document.getElementById("central-cv").value.trim() }, "N° de IF guardado.")) mostrarPaso(3);
    } },
      campo,
      el("div", { clase: "acciones" },
        el("button", { type: "submit", texto: "Guardar N° de IF" }),
        botonSiguiente())));
}

/** Paso 4: la documentación respaldatoria de la validación (la lista sale de la OC y varía según el servicio). */
function pintarPasoDocumentacionCentral() {
  const contenedor = document.getElementById("asistente-paso-4");
  const exp = expEstado.exp;
  const central = exp.datos.centralizada || {};
  const marcados = central.documentos || {};
  const requeridos = (expEstado.ficha && expEstado.ficha.oc && expEstado.ficha.oc.doc_requerida_central) || [];
  const remitos = (exp.datos.remitos || []).length;
  const automaticos = [
    ["Remitos", remitos ? remitos + (remitos === 1 ? " remito cargado" : " remitos cargados") : "Faltan los remitos (paso 1)", remitos > 0],
    ["Certificado de validación firmado", central.numero_cv || "Falta el N° de IF (paso 2)", Boolean(central.numero_cv)],
  ];
  const casillas = requeridos.map((doc, i) => el("div", { clase: "campo campo-casilla" },
    el("input", { type: "checkbox", id: "doc-central-" + i, checked: Boolean(marcados[doc]), "data-doc": doc }),
    el("label", { for: "doc-central-" + i, texto: doc })));
  const reunidos = requeridos.filter((d) => marcados[d]).length;
  vaciar(contenedor,
    el("h3", { texto: tituloPaso(4, "Documentación respaldatoria") }),
    el("p", { clase: "texto-suave", texto: "Lo que hay que reunir para validar este servicio ante Nivel Central. La lista se carga en la OC "
      + "(lápiz → «Documentación respaldatoria») y va en la Nota a Central." }),
    el("ul", { clase: "lista-requisitos" }, ...automaticos.map(([nombre, detalle, ok]) => el("li", {},
      el("span", { clase: "pastilla pastilla-" + (ok ? "exito" : "aviso"), texto: ok ? "Listo" : "Falta" }), " ", el("strong", { texto: nombre }),
      el("span", { clase: "texto-suave", texto: " · " + detalle })))),
    requeridos.length
      ? el("form", { clase: "formulario panel", novalidate: true, onsubmit: async (e) => {
        e.preventDefault();
        const documentos = Object.fromEntries([...contenedor.querySelectorAll("[data-doc]")].map((c) => [c.dataset.doc, c.checked]));
        if (await guardarCentral({ documentos }, "Documentación guardada.")) mostrarPaso(4);
      } },
      el("h4", { texto: "Documentación del servicio (" + reunidos + " de " + requeridos.length + " reunida)" }),
      ...casillas,
      el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar" }), botonSiguiente()))
      : el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: "La OC no tiene cargada la documentación respaldatoria. "
        + "Cargala en la ficha de la OC (lápiz → «Documentación respaldatoria»), una por renglón." }),
      exp.oc ? el("button", { type: "button", clase: "secundario", texto: "Abrir la OC " + exp.oc,
        onclick: () => { ocEstado.ficha = { oc: { numero: exp.oc } }; mostrarPantalla("pantalla-oc", true); } }) : null));
}

/** Paso 5: la Nota a Central (para copiar), su número y la fecha de envío. Con eso queda «Validado». */
async function pintarPasoNotaCentral() {
  const contenedor = document.getElementById("asistente-paso-5");
  const central = expEstado.exp.datos.centralizada || {};
  cargando(contenedor);
  const nota = await api("GET", "/api/expedientes/" + expEstado.exp.id + "/nota-central");
  const partes = [el("h3", { texto: tituloPaso(5, "Nota a Central") })];
  if (nota) {
    partes.push(bloqueTexto("Referencia de la nota", nota.referencia, false), bloqueTexto("Nota a Central", nota.cuerpo, true));
  } else {
    partes.push(el("p", { clase: "texto-suave", texto: "Completá los datos que faltan (ver el mensaje de arriba) para generar la nota." }));
  }
  partes.push(el("form", { clase: "formulario panel", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    const numero = document.getElementById("central-nota").value.trim();
    const fecha = document.getElementById("central-envio").value;
    if (await guardarCentral({ numero_nota: numero, fecha_envio: fecha || null },
      numero && fecha ? "Nota enviada: la validación quedó «Validada»." : "Datos de la nota guardados.")) mostrarPaso(5);
  } },
    el("h4", { texto: "Envío" }),
    entradaGde("central-nota", "N° de la nota (GDE)", central.numero_nota),
    campoFormulario("central-envio", "Fecha de envío", entrada(central.fecha_envio || "", { type: "date" }),
      "Con el número y la fecha de envío, la validación queda «Validada»."),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar y dar por validado" }))));
  vaciar(contenedor, ...partes);
}

/** Guarda los datos de la validación centralizada (IF del CV, nota, fecha de envío) conservando los demás. */
async function guardarCentral(cambios, mensaje) {
  limpiarAvisos();
  const exp = expEstado.exp;
  const central = Object.assign({ numero_cv: "", numero_nota: "", fecha_envio: null, documentos: {} }, exp.datos.centralizada || {}, cambios);
  estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
  const actualizado = await api("PUT", "/api/expedientes/" + exp.id + "/centralizada", {
    version: exp.version, centralizada: { numero_cv: central.numero_cv || "", numero_nota: central.numero_nota || "",
      fecha_envio: central.fecha_envio || null, documentos: central.documentos || {} } });
  if (!actualizado) return null;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  mostrarAviso(mensaje, "exito");
  return actualizado;
}

function nuevoExpediente() {
  limpiarAvisos();
  expEstado.exp = null;
  expEstado.ficha = null;
  expEstado.sugerido = null;
  expEstado.fuera = [];
  expEstado.sii = null;
  mostrarAsistente();
  pintarEncabezadoAsistente();
  mostrarPaso(1);
  document.getElementById("asistente-titulo").focus();
}

async function abrirExpediente(id, paso) {
  mostrarAsistente();
  estado.recargar = () => abrirExpediente(id, expEstado.paso);
  const exp = await api("GET", "/api/expedientes/" + id);
  if (!exp) return;
  const mismo = expEstado.exp && expEstado.exp.id === exp.id && expEstado.exp.datos;
  if (!mismo) {
    expEstado.sugerido = null;
    expEstado.fuera = [];
    expEstado.sii = null;
  }
  // Solapa con la que se abre: la pedida (p. ej. «Responder» una consulta), la que estaba si es el mismo, o el trámite.
  const solapa = expEstado.solapaInicial || (mismo ? expEstado.solapa : null) || "tramite";
  expEstado.solapaInicial = null;
  expEstado.solapa = "tramite";
  expEstado.exp = exp;
  notarLugar();
  expEstado.ficha = exp.oc ? await api("GET", "/api/oc/" + encodeURIComponent(exp.oc)) : null;
  pintarEncabezadoAsistente();
  mostrarPaso(paso || pasoSegunEstado(exp));
  if (solapa !== "tramite") mostrarSolapa(solapa);
}

/** Guarda cambios del expediente con su versión; devuelve el expediente actualizado o null. */
async function guardarExpediente(cambios, mensaje) {
  const exp = expEstado.exp;
  estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
  const actualizado = await api("PUT", "/api/expedientes/" + exp.id, { version: exp.version, cambios });
  if (!actualizado) return null;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  if (mensaje) mostrarAviso(mensaje, "exito");
  return actualizado;
}

// Paso 1: tipo, OC y período.

async function pintarPaso1() {
  const contenedor = document.getElementById("asistente-paso-1");
  const exp = expEstado.exp;
  if (!exp) {
    const parametros = new URLSearchParams();
    if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
    const ocs = (await api("GET", "/api/oc?" + parametros.toString())) || [];
    const opciones = el("datalist", { id: "lista-oc" },
      ...ocs.map((oc) => el("option", { value: oc.numero, texto: oc.numero + " — " + oc.razon_social + (oc.objeto ? " — " + oc.objeto : "") })));
    const formulario = el("form", { clase: "formulario", novalidate: true, onsubmit: crearExpediente },
      el("h3", { texto: "1. Tipo y OC" }),
      campoFormulario("nuevo-tipo", "Tipo de expediente", selector("COMUN", TIPOS_EXPEDIENTE)),
      campoFormulario("nuevo-oc", "N° de OC", entrada("", { list: "lista-oc", inputmode: "numeric", autocomplete: "off" }),
        "Escribí el número o elegilo de la lista."),
      opciones,
      campoFormulario("nuevo-sap", "Proveedor SAP (solo pago eventual sin OC)", entrada("", { inputmode: "numeric", autocomplete: "off", clase: "entrada-corta" })),
      campoFormulario("nuevo-efector", "Efector (solo pago eventual sin OC)", selector(estado.efector === "CASPH" ? "CASPH" : "HBI", [["HBI", "HBI"], ["CASPH", "CASPH"]])),
      el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Crear expediente" })));
    vaciar(contenedor, formulario);
    return;
  }
  const partes = [el("h3", { texto: tituloPaso(1, "1. OC y período") })];
  const oc = expEstado.ficha ? expEstado.ficha.oc : null;
  partes.push(el("p", { texto: "Tipo " + exp.tipo + (oc ? " · OC " + oc.numero + " · " + (oc.objeto || "sin objeto cargado")
    + " · día de inicio del período " + oc.dia_inicio_periodo : "") }));
  if (expEstado.ficha) {
    partes.push(expEstado.ficha.pdf_oc
      ? el("p", { clase: "texto-suave", texto: "✓ PDF de la OC: " + textoCargaPdf(expEstado.ficha.pdf_oc) })
      : seccionPdfOC(expEstado.ficha, async (ficha) => { expEstado.ficha = ficha; pintarEncabezadoAsistente(); await pintarPaso1(); }));
  }
  partes.push(el("p", { texto: exp.periodo
    ? "Período: " + exp.periodo + " (del " + exp.periodo_desde + " al " + exp.periodo_hasta + ")"
      + (exp.periodo_manual ? " — corregido a mano" : " — sugerido por los remitos")
    : "Todavía no hay período: se sugiere con la fecha de los remitos (paso 2), y ahí lo confirmás o lo cambiás." }));
  if (expEstado.sugerido && expEstado.sugerido.periodo !== exp.periodo) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" },
      el("p", { texto: "Según los remitos, el período sugerido es " + expEstado.sugerido.periodo + "." }),
      el("button", { type: "button", texto: "Usar " + expEstado.sugerido.periodo, onclick: async () => {
        limpiarAvisos();
        const s = expEstado.sugerido;
        if (await guardarExpediente({ periodo: s.periodo, periodo_desde: s.desde, periodo_hasta: s.hasta, periodo_manual: 0 },
          "Período " + s.periodo + " guardado.")) pintarPaso1();
      } })));
  }
  partes.push(el("form", { clase: "formulario", novalidate: true, onsubmit: corregirPeriodo },
    campoFormulario("exp-periodo", "Corregir el período (AAAA-MM)", entrada(exp.periodo || "", { inputmode: "numeric", clase: "entrada-corta" }),
      "Al corregirlo a mano queda fijo: pegar más remitos ya no lo cambia."),
    el("div", { clase: "acciones" },
      el("button", { type: "submit", texto: "Guardar período" }),
      botonSiguiente())));
  vaciar(contenedor, ...partes);
}

async function crearExpediente(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const datos = { tipo: document.getElementById("nuevo-tipo").value, oc: document.getElementById("nuevo-oc").value.trim() };
  if (datos.tipo === "EVENTUAL" && !datos.oc) {
    datos.sap = document.getElementById("nuevo-sap").value.trim();
    datos.efector = document.getElementById("nuevo-efector").value;
  }
  const exp = await api("POST", "/api/expedientes", datos);
  if (!exp) return;
  mostrarAviso("Expediente " + exp.id + " creado.", "exito");
  await abrirExpediente(exp.id, 2);
}

async function corregirPeriodo(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const periodo = document.getElementById("exp-periodo").value.trim();
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(periodo)) {
    mostrarAviso("El período debe tener la forma AAAA-MM (por ejemplo 2026-08).", "error");
    return;
  }
  if (periodo === expEstado.exp.periodo) { mostrarAviso("No hay cambios para guardar.", "aviso"); return; }
  if (await guardarExpediente({ periodo }, "Período " + periodo + " guardado (corregido a mano).")) pintarPaso1();
}

// Paso 2: remitos.

function pintarPaso2() {
  const contenedor = document.getElementById("asistente-paso-2");
  const exp = expEstado.exp;
  const remitos = exp.datos.remitos;
  const nuevos = el("div", { id: "remitos-nuevos" }, tarjetaRemitoNuevo());
  const agregar = el("button", { type: "button", id: "remito-otro", clase: "secundario", texto: "+ Otro remito",
    onclick: () => { nuevos.append(tarjetaRemitoNuevo()); actualizarFilasRemito(); nuevos.lastElementChild.querySelector("input").focus(); } });
  const partes = [
    el("h3", { texto: tituloPaso(2, "2. Remitos") }),
    esCentralizada() || esTramite() ? panelPeriodo(exp) : null,
    el("form", { clase: "formulario", id: "remitos-form", novalidate: true, onsubmit: pegarRemitos },
      el("p", { clase: "texto-suave", texto: "Cargá cada remito con sus fechas y, ahí mismo, cuánto se entregó de cada renglón "
        + "de la OC (vacío = nada). Hasta " + MAX_REMITOS + " remitos por expediente." }),
      nuevos,
      el("div", { clase: "acciones" }, agregar, el("button", { type: "submit", texto: "Guardar remitos" }),
        el("span", { id: "remitos-cupo", clase: "texto-suave", "data-cargados": String(remitos.length) })),
      el("p", { clase: "nota-pie", texto: "Si cargás un número que ya está, se actualizan sus fechas (y sus cantidades, si las cargaste)." })),
  ];
  if (!remitos.length) {
    partes.push(el("p", { clase: "texto-suave", texto: "Todavía no hay remitos cargados." }));
  } else {
    partes.push(esCentralizada() || esTramite() ? null : panelPeriodo(exp), el("h3", { texto: "Remitos cargados (" + remitos.length + ")" }), tablaRemitosCargados(remitos),
      el("div", { clase: "acciones" },
        el("button", { type: "button", clase: "secundario", texto: "Ver y editar remitos", onclick: () => abrirDialogoRemitos(0) }),
        esTramite() ? null : botonCertificado("secundario"),
        botonSiguiente()));
  }
  vaciar(contenedor, ...partes);
  actualizarFilasRemito();
}

/** Texto corto de las cantidades de un remito: «R1: 2000 · R2: 650». */
function resumenCantidades(remito) {
  if (remito.es_equipo_comodato) return "Equipo en comodato";
  const items = (remito.items || []).filter((it) => String(it.cantidad ?? "").trim() !== "");
  return items.length ? items.map((it) => "R" + it.pos + ": " + it.cantidad).join(" · ") : "Sin cantidades";
}

function tablaRemitosCargados(remitos) {
  return el("div", { clase: "tabla-desplazable" }, el("table", {},
    el("thead", {}, el("tr", {}, ...["#", "N° de remito", "Fecha", "Firma", "Cantidades", ""]
      .map((t) => el("th", { scope: "col", texto: t })))),
    el("tbody", {}, ...remitos.map((r, i) => el("tr", { clase: "fila-clic", onclick: () => abrirDialogoRemitos(i) },
      el("td", { clase: "numero", texto: String(i + 1) }),
      el("td", { clase: "mono", texto: r.numero }),
      el("td", {}, r.fecha ? fechaCorta(r.fecha) : el("span", { clase: "pastilla pastilla-aviso", texto: "Falta la fecha" })),
      el("td", { texto: r.fecha_firma ? fechaCorta(r.fecha_firma) : "—" }),
      el("td", { texto: resumenCantidades(r) }),
      el("td", {}, botonLapiz("Ver y editar el remito " + r.numero, (e) => { e.stopPropagation(); abrirDialogoRemitos(i); })))))));
}

/** Tabla de los renglones de la OC con la cantidad de un remito: con entradas (editable) o en texto. */
function tablaCantidadesRemito(items, editable, etiquetaRemito, excluir) {
  const renglones = expEstado.ficha ? expEstado.ficha.renglones : [];
  if (!renglones.length) return el("p", { clase: "texto-suave", texto: "La OC no tiene renglones cargados." });
  const porPos = new Map((items || []).map((it) => [Number(it.pos), it]));
  // Al cargar: cuánto queda de cada renglón para este remito (saldo de la OC menos lo de los otros remitos del expediente).
  const disponible = (expEstado.exp && expEstado.exp.disponible_por_renglon) || {};
  const otros = consumoDeRemitos(excluir ?? -1);
  const queda = (pos) => (String(pos) in disponible ? Number(disponible[String(pos)]) - (otros.get(Number(pos)) || 0) : null);
  const columnas = ["Pos.", "Renglón de la OC", ...(editable ? ["Queda"] : []), "Cantidad"];
  const tabla = el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-cantidades", "data-excluir": String(excluir ?? -1) },
    el("thead", {}, el("tr", {}, ...columnas
      .map((t) => el("th", { scope: "col", clase: t === "Renglón de la OC" ? "izq" : null, texto: t })))),
    el("tbody", {}, ...renglones.map((r) => {
      const actual = (porPos.get(Number(r.pos)) || {}).cantidad ?? "";
      const resto = queda(r.pos);
      return el("tr", {},
        el("td", { clase: "numero", texto: r.pos }),
        el("td", { clase: "izq" }, (r.codigo ? r.codigo + " · " : "") + r.descripcion, r.otro_centro || r.central ? " " : null, marcaOtroCentro(r)),
        editable ? el("td", { clase: "numero texto-suave", texto: resto === null ? "—" : formatoCantidad(Math.max(resto, 0)) }) : null,
        el("td", {}, editable
          ? entrada(String(actual), { "data-pos": String(r.pos), inputmode: "decimal", clase: "entrada-corta",
            "aria-label": "Cantidad del renglón " + r.pos + " en " + etiquetaRemito, oninput: (e) => revisarExcesos(e.target) })
          : el("span", { clase: "numero", texto: actual === "" ? "—" : String(actual) })));
    }))));
  if (!editable) return tabla;
  return el("div", {}, tabla, el("p", { clase: "aviso-exceso", role: "alert", hidden: true }));
}

function formatoCantidad(n) {
  return String(Math.round(n * 1000) / 1000).replace(".", ",");
}

/** Cantidad por renglón de los remitos guardados del expediente (sin el de índice `excluir` ni los de comodato). */
function consumoDeRemitos(excluir) {
  const suma = new Map();
  ((expEstado.exp && expEstado.exp.datos.remitos) || []).forEach((r, i) => {
    if (i === excluir || r.es_equipo_comodato) return;
    for (const it of r.items || []) suma.set(Number(it.pos), (suma.get(Number(it.pos)) || 0) + (Number(it.cantidad) || 0));
  });
  return suma;
}

/** Revisa que las cantidades que se están cargando no se pasen de lo que queda de cada renglón. Marca las entradas,
 * muestra el aviso debajo de la tabla y devuelve los renglones excedidos ([{pos, suma, queda}]). */
function revisarExcesos(desde) {
  const nuevos = desde.closest("#remitos-nuevos") || (desde.id === "remitos-nuevos" ? desde : null);
  const contenedores = nuevos
    ? [...nuevos.querySelectorAll(":scope > fieldset")].filter((f) => !f.querySelector('[data-campo="es_equipo_comodato"]').checked)
    : [desde.closest(".cantidades-remito") || desde];
  const tabla = contenedores.length ? contenedores[0].querySelector("table[data-excluir]") : null;
  const excluir = nuevos || !tabla ? -1 : Number(tabla.dataset.excluir);
  const disponible = (expEstado.exp && expEstado.exp.disponible_por_renglon) || {};
  const guardado = consumoDeRemitos(excluir);
  const suma = new Map(guardado);
  const entradas = contenedores.flatMap((c) => [...c.querySelectorAll("[data-pos]")]);
  for (const control of entradas) {
    const texto = control.value.trim();
    if (RE_CANTIDAD.test(texto)) suma.set(Number(control.dataset.pos), (suma.get(Number(control.dataset.pos)) || 0) + Number(texto.replace(",", ".")));
  }
  const excesos = [];
  for (const [pos, total] of suma) {
    if (!(String(pos) in disponible)) continue;
    const queda = Number(disponible[String(pos)]);
    const previo = guardado.get(pos) || 0;
    if (total > queda + 1e-9) excesos.push({ pos, suma: total - previo, queda: queda - previo });
  }
  const excedidos = new Set(excesos.map((x) => x.pos));
  for (const control of entradas) {
    if (excedidos.has(Number(control.dataset.pos)) && control.value.trim()) control.setAttribute("aria-invalid", "true");
    else control.removeAttribute("aria-invalid");
  }
  const mensaje = excesos.length ? textoExcesos(excesos) : "";
  for (const c of contenedores) {
    const aviso = c.querySelector(".aviso-exceso");
    if (!aviso) continue;
    aviso.textContent = mensaje;
    aviso.hidden = !mensaje;
  }
  return excesos;
}

function textoExcesos(excesos) {
  return "⚠ Te pasás de la cantidad de la OC: " + excesos.map((x) => "en el renglón " + x.pos + " cargás " + formatoCantidad(x.suma)
    + " y quedan " + formatoCantidad(Math.max(x.queda, 0))).join("; ") + ". Corregí la cantidad para poder guardar.";
}

let contadorRemitoNuevo = 0;

/** Tarjeta para cargar un remito nuevo: número, fechas, comodato y, debajo, las cantidades de cada renglón. */
function tarjetaRemitoNuevo() {
  const n = ++contadorRemitoNuevo;
  const id = (campo) => "rn-" + n + "-" + campo;
  const comodato = el("input", { type: "checkbox", id: id("comodato"), "data-campo": "es_equipo_comodato" });
  const cantidades = el("div", { clase: "cantidades-remito" },
    el("p", { clase: "etiqueta-cantidades", texto: "Cantidades entregadas" }), tablaCantidadesRemito([], true, "el remito nuevo"));
  comodato.addEventListener("change", () => { cantidades.hidden = comodato.checked; revisarExcesos(comodato); });
  return el("fieldset", { clase: "panel remito-nuevo" },
    el("legend", { clase: "orden-remito" }),
    el("div", { clase: "grilla-remito" },
      campoFormulario(id("numero"), "N° de remito", entrada("", { "data-campo": "numero", clase: "mono", placeholder: "0001-00003354", autocomplete: "off" })),
      campoFormulario(id("fecha"), "Fecha del remito", entrada("", { "data-campo": "fecha", type: "date" })),
      campoFormulario(id("firma"), "Fecha de firma (si tiene)", entrada("", { "data-campo": "fecha_firma", type: "date" })),
      el("div", { clase: "campo campo-casilla" }, comodato, el("label", { for: id("comodato"), texto: "Equipo en comodato (sin cantidades)" }))),
    cantidades,
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario boton-quitar", texto: "Quitar",
      onclick: (e) => {
        const lista = e.target.closest("#remitos-nuevos");
        e.target.closest("fieldset").remove();
        if (!lista.children.length) lista.append(tarjetaRemitoNuevo());
        actualizarFilasRemito();
      } })));
}

/** Numera las tarjetas y respeta el máximo de remitos por expediente. */
function actualizarFilasRemito() {
  const lista = document.getElementById("remitos-nuevos");
  const cupo = document.getElementById("remitos-cupo");
  if (!lista || !cupo) return;
  const cargados = Number(cupo.dataset.cargados || 0);
  [...lista.children].forEach((tarjeta, i) => {
    tarjeta.querySelector(".orden-remito").textContent = "Remito " + (cargados + i + 1);
    tarjeta.querySelector(".boton-quitar").setAttribute("aria-label", "Quitar el remito " + (cargados + i + 1));
  });
  const boton = document.getElementById("remito-otro");
  if (boton) boton.disabled = cargados + lista.children.length >= MAX_REMITOS;
  cupo.textContent = cargados + " cargados · " + Math.max(0, MAX_REMITOS - cargados) + " disponibles";
}

const RE_CANTIDAD = /^\d+([.,]\d+)?$/;

/** Cantidades de las entradas [data-pos] de un contenedor: [{pos, cantidad}] sin las vacías; null si alguna no es válida. */
function cantidadesDe(contenedor) {
  const items = [];
  for (const control of contenedor.querySelectorAll("[data-pos]")) {
    const texto = control.value.trim();
    if (!texto) continue;
    if (!RE_CANTIDAD.test(texto)) { control.focus(); return null; }
    items.push({ pos: Number(control.dataset.pos), cantidad: texto.replace(",", ".") });
  }
  return items;
}

async function pegarRemitos(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const remitos = [];
  for (const tarjeta of document.querySelectorAll("#remitos-nuevos > fieldset")) {
    const valor = (campo) => tarjeta.querySelector('[data-campo="' + campo + '"]');
    const comodato = valor("es_equipo_comodato").checked;
    const items = comodato ? [] : cantidadesDe(tarjeta);
    const nombre = tarjeta.querySelector(".orden-remito").textContent;
    if (items === null) { mostrarAviso(nombre + ": hay una cantidad que no es un número.", "error"); return; }
    const remito = { numero: valor("numero").value.trim(), fecha: valor("fecha").value, fecha_firma: valor("fecha_firma").value,
      es_equipo_comodato: comodato, items };
    if (!remito.numero && !remito.fecha && !remito.fecha_firma && !items.length) continue;  // tarjeta vacía
    if (!remito.numero) { mostrarAviso("Falta el número del " + nombre.toLowerCase() + ".", "error"); valor("numero").focus(); return; }
    if (!remito.fecha) { mostrarAviso("Falta la fecha del remito " + remito.numero + ".", "error"); valor("fecha").focus(); return; }
    remitos.push(remito);
  }
  if (!remitos.length) { mostrarAviso("Cargá al menos un remito (número y fecha).", "error"); return; }
  const excesos = revisarExcesos(document.getElementById("remitos-nuevos"));
  if (excesos.length) { mostrarAviso(textoExcesos(excesos), "error"); return; }
  const sinCantidades = remitos.filter((r) => !r.es_equipo_comodato && !r.items.length).map((r) => r.numero);
  const exp = expEstado.exp;
  estado.recargar = () => abrirExpediente(exp.id, 2);
  const datos = await api("POST", "/api/expedientes/" + exp.id + "/remitos/pegar", { version: exp.version, remitos });
  if (!datos) return;
  expEstado.sugerido = datos.periodo_sugerido;
  expEstado.fuera = datos.fuera_de_periodo || [];
  delete datos.periodo_sugerido;
  delete datos.fuera_de_periodo;
  expEstado.exp = datos;
  pintarEncabezadoAsistente();
  pintarPaso2();
  mostrarAviso("Remitos guardados." + (datos.periodo_manual ? "" : (datos.periodo ? " Período sugerido: " + datos.periodo + "." : ""))
    + (sinCantidades.length ? " Sin cantidades: " + sinCantidades.join(", ") + " (las podés cargar con el lápiz)." : ""),
  sinCantidades.length ? "aviso" : "exito");
}

/** Ventana con los remitos cargados, uno por página: se ven en lectura y se editan con el lápiz; «Guardar» los guarda. */
function abrirDialogoRemitos(indice) {
  const anterior = document.getElementById("dialogo-remitos");
  if (anterior) anterior.remove();
  const vista = { pagina: indice || 0, editando: false };
  const cuerpo = el("div", { clase: "dialogo-cuerpo" });
  const subtitulo = el("p", { clase: "texto-suave" });
  const dialogo = el("dialog", { id: "dialogo-remitos", clase: "dialogo", "aria-labelledby": "remitos-titulo" },
    el("div", { clase: "dialogo-encabezado" }, el("h2", { id: "remitos-titulo", texto: "Remitos del expediente " + expEstado.exp.id }), subtitulo),
    cuerpo);
  const remitos = () => expEstado.exp.datos.remitos;

  const guardar = async (nuevos, mensaje) => {
    const exp = expEstado.exp;
    estado.recargar = () => { dialogo.close(); abrirExpediente(exp.id, 2); };
    const actualizado = await api("PUT", "/api/expedientes/" + exp.id, { version: exp.version, cambios: { datos: { remitos: nuevos } } });
    if (!actualizado) { avisoEnDialogo(dialogo, ultimoError()); return false; }
    expEstado.exp = actualizado;
    pintarEncabezadoAsistente();
    pintarPaso2();
    mostrarAviso(mensaje, "exito");
    return true;
  };

  const pintar = () => {
    const lista = remitos();
    if (!lista.length) { dialogo.close(); return; }
    vista.pagina = Math.min(vista.pagina, lista.length - 1);
    const i = vista.pagina;
    const r = lista[i];
    const error = dialogo.querySelector(".dialogo-error");
    if (error) error.remove();
    subtitulo.textContent = "Remito " + (i + 1) + " de " + lista.length + (vista.editando ? " · editando" : "");
    const paginas = el("div", { clase: "paginador" },
      el("button", { type: "button", clase: "secundario", texto: "‹ Anterior", disabled: vista.editando || i === 0,
        onclick: () => { vista.pagina -= 1; pintar(); } }),
      el("span", { clase: "texto-suave", texto: (i + 1) + " / " + lista.length }),
      el("button", { type: "button", clase: "secundario", texto: "Siguiente ›", disabled: vista.editando || i === lista.length - 1,
        onclick: () => { vista.pagina += 1; pintar(); } }));
    let contenido;
    let acciones;
    if (!vista.editando) {
      const dato = (etiqueta, valor) => el("div", { clase: "dato" }, el("dt", { texto: etiqueta }), el("dd", { texto: valor }));
      contenido = el("div", {},
        el("dl", { clase: "datos-oc datos-remito" },
          dato("N° de remito", r.numero),
          dato("Fecha del remito", r.fecha ? fechaCorta(r.fecha) : "Falta"),
          dato("Fecha de firma", r.fecha_firma ? fechaCorta(r.fecha_firma) : "—"),
          dato("Equipo en comodato", r.es_equipo_comodato ? "Sí" : "No"),
          dato("Aclara el período", r.aclara_periodo ? "Sí" : "No")),
        r.es_equipo_comodato ? el("p", { clase: "texto-suave", texto: "El remito del equipo en comodato no lleva cantidades." })
          : tablaCantidadesRemito(r.items, false, "el remito " + r.numero));
      acciones = el("div", { clase: "acciones dialogo-acciones" },
        el("button", { type: "button", clase: "boton-lapiz-texto", onclick: () => { vista.editando = true; pintar(); } },
          iconoLapiz(), " Editar"),
        el("button", { type: "button", clase: "secundario boton-peligro", texto: "Quitar este remito", onclick: async () => {
          if (!window.confirm("¿Quitar el remito " + r.numero + " del expediente?")) return;
          if (await guardar(remitos().filter((_, k) => k !== i), "Remito " + r.numero + " quitado.")) pintar();
        } }),
        el("button", { type: "button", clase: "secundario", texto: "Cerrar", onclick: () => dialogo.close() }));
    } else {
      const comodato = el("input", { type: "checkbox", id: "rm-comodato", checked: Boolean(r.es_equipo_comodato) });
      const aclara = el("input", { type: "checkbox", id: "rm-aclara", checked: Boolean(r.aclara_periodo) });
      const cantidades = el("div", { clase: "cantidades-remito", hidden: Boolean(r.es_equipo_comodato) },
        tablaCantidadesRemito(r.items, true, "el remito " + r.numero, i));
      comodato.addEventListener("change", () => { cantidades.hidden = comodato.checked; });
      contenido = el("div", {},
        el("div", { clase: "grilla-dialogo" },
          campoFormulario("rm-numero", "N° de remito", entrada(r.numero || "", { clase: "mono", autocomplete: "off" })),
          campoFormulario("rm-fecha", "Fecha del remito", entrada(r.fecha || "", { type: "date" })),
          campoFormulario("rm-firma", "Fecha de firma (si tiene)", entrada(r.fecha_firma || "", { type: "date" })),
          el("div", { clase: "campo campo-casilla" }, comodato, el("label", { for: "rm-comodato", texto: "Equipo en comodato" })),
          el("div", { clase: "campo campo-casilla" }, aclara, el("label", { for: "rm-aclara", texto: "Aclara el período" }))),
        cantidades);
      acciones = el("div", { clase: "acciones dialogo-acciones" },
        el("button", { type: "button", texto: "Guardar", onclick: async () => {
          const numero = document.getElementById("rm-numero").value.trim();
          if (!numero) { avisoEnDialogo(dialogo, "Falta el número del remito."); return; }
          if (remitos().some((x, k) => k !== i && x.numero === numero)) { avisoEnDialogo(dialogo, "El remito " + numero + " ya está cargado."); return; }
          const items = comodato.checked ? [] : cantidadesDe(cantidades);
          if (items === null) { avisoEnDialogo(dialogo, "Hay una cantidad que no es un número."); return; }
          const excesos = comodato.checked ? [] : revisarExcesos(cantidades);
          if (excesos.length) { avisoEnDialogo(dialogo, textoExcesos(excesos)); return; }
          const anteriores = new Map((r.items || []).map((it) => [Number(it.pos), it.codigo || ""]));
          const editado = Object.assign({}, r, {
            numero, fecha: document.getElementById("rm-fecha").value || null, fecha_firma: document.getElementById("rm-firma").value || null,
            es_equipo_comodato: comodato.checked, aclara_periodo: !comodato.checked && aclara.checked,
            items: items.map((it) => Object.assign(it, { codigo: anteriores.get(it.pos) || "" })),
          });
          const nuevos = remitos().map((x, k) => (k === i ? editado : x));
          if (await guardar(nuevos, "Remito " + numero + " guardado.")) { vista.editando = false; pintar(); }
        } }),
        el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => { vista.editando = false; pintar(); } }));
    }
    vaciar(cuerpo, paginas, contenido, acciones);
  };
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  pintar();
  dialogo.showModal();
}

const MAX_REMITOS = 20;
const MAX_ACLARACIONES = 5;
const MESES_NOMBRE = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
  "noviembre", "diciembre"];

function fechaCorta(iso) {
  return iso ? iso.slice(8, 10) + "/" + iso.slice(5, 7) + "/" + iso.slice(0, 4) : "";
}

/** Período del expediente: sugerido por la fecha de los remitos (bienes: el mes del remito; servicios: según la OC),
 * para confirmarlo o cambiarlo, y aviso de los remitos que no caen en él (ni por fecha ni por firma). */
function panelPeriodo(exp) {
  const partes = [];
  if (exp.periodo_desactualizado && !panelPeriodo.corrigiendo) {
    // Las fechas quedaron calculadas con una regla anterior: se vuelven a calcular con el mismo período.
    panelPeriodo.corrigiendo = true;
    guardarExpediente({ periodo: exp.periodo }, "Se corrigieron las fechas del período " + exp.periodo + ".")
      .then((ok) => { panelPeriodo.corrigiendo = false; if (ok) pintarPaso2(); });
  }
  if (!exp.periodo) {
    partes.push(el("p", { texto: "Todavía no hay período: se sugiere con la fecha de los remitos." }));
  } else {
    const [anio, mes] = exp.periodo.split("-").map(Number);
    partes.push(el("p", {},
      el("strong", { texto: "Período: " + MESES_NOMBRE[mes - 1] + " " + anio }),
      // Mes calendario (bienes, o servicios que van por mes): no hace falta mostrar las fechas.
      exp.periodo_mes_calendario ? " " : " (" + fechaCorta(exp.periodo_desde) + " al " + fechaCorta(exp.periodo_hasta) + ") ",
      el("span", { clase: "pastilla pastilla-" + (exp.periodo_manual ? "exito" : "aviso"),
        texto: exp.periodo_manual ? "Confirmado" : "Sugerido por los remitos" })));
  }
  const cambiar = entrada(exp.periodo || "", { id: "periodo-rapido", inputmode: "numeric", clase: "entrada-corta",
    placeholder: "AAAA-MM", "aria-label": "Período (AAAA-MM)" });
  partes.push(el("div", { clase: "acciones" },
    exp.periodo && !exp.periodo_manual ? el("button", { type: "button", texto: "Confirmar período", onclick: async () => {
      limpiarAvisos();
      if (await guardarExpediente({ periodo: exp.periodo }, "Período " + exp.periodo + " confirmado.")) pintarPaso2();
    } }) : null,
    cambiar,
    el("button", { type: "button", clase: "secundario", texto: "Cambiar período", onclick: async () => {
      limpiarAvisos();
      const periodo = cambiar.value.trim();
      if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(periodo)) { mostrarAviso("El período debe tener la forma AAAA-MM (por ejemplo 2026-09).", "error"); return; }
      if (await guardarExpediente({ periodo }, "Período " + periodo + " guardado.")) pintarPaso2();
    } })));
  const fuera = exp.remitos_fuera_de_periodo || [];
  if (fuera.length) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: (fuera.length === 1 ? "El remito " : "Los remitos ")
      + fuera.join(", ") + (fuera.length === 1 ? " no cae" : " no caen") + " en el período, ni por su fecha ni por la de firma. "
      + "Revisá el período o, si el remito lo aclara, marcá «Aclara el período»." })));
  }
  return el("section", { clase: "panel panel-periodo", "aria-label": "Período del expediente" }, ...partes);
}

// Paso 3: factura y SII.

const CAMPOS_FACTURA = [
  ["numero", "N° de factura (tal cual figura, por ejemplo 0003B00031812)", "texto"],
  ["fecha", "Fecha de emisión", "fecha"],
  ["centavos", "Importe total $", "pesos"],
  ["cae", "CAE", "texto"],
  ["vto_cae", "Vencimiento del CAE", "fecha"],
  ["destinatario", "Destinatario", "texto"],
  ["domicilio", "Domicilio del destinatario", "texto"],
  ["periodo_desde", "Período de la factura: desde (si lo indica)", "fecha"],
  ["periodo_hasta", "Período de la factura: hasta (si lo indica)", "fecha"],
];

// Una sola tabla para corroborar: cada dato con lo de la factura (editable), lo del SII y lo que debe ser.
// [clave, rótulo, campo de la factura (input) o función que lo lee, clave del SII, clave de lo esperado, tipo de comparación]
const FILAS_COMPROBANTES = [
  // El SII muestra el punto de venta con 4 dígitos aunque la factura tenga 5: se comparan los números, no los ceros.
  ["numero", "N° de comprobante", "numero", "nro_comprobante", null, "factura"],
  ["letra", "Letra / tipo de comprobante", (f) => letraFactura(f.numero), "tipo_comprobante", null, "letra"],
  ["fecha", "Fecha de emisión", "fecha", "fecha_emision", null, "texto"],
  ["centavos", "Importe total $", "centavos", "monto_centavos", null, "pesos"],
  ["cae", "CAE", "cae", "cae", null, "texto"],
  ["vto_cae", "Vencimiento del CAE", "vto_cae", null, null, "texto"],
  ["periodo", "Período (mes en que termina)", "periodo", "periodo", "periodo", "periodo"],
  ["oc", "Orden de compra", (f) => (f.menciona || {}).oc, "orden_compra", "oc", "sap"],
  ["cuit", "CUIT del proveedor", (f) => (expEstado.facturaPdf || {}).cuit_emisor, "cuit", "cuit", "digitos"],
  ["razon_social", "Razón social", null, "razon_social", "razon_social", "texto"],
  ["sap", "N° SAP del proveedor", null, "sap", "sap", "sap"],
  ["destinatario", "Destinatario", "destinatario", null, "destinatario", "texto"],
  ["domicilio", "Domicilio del destinatario", "domicilio", null, "domicilio", "domicilio"],
  ["area", "Área (SII)", null, "area", "area", "texto"],
  ["tipo_servicio", "Tipo de servicio (SII)", null, "tipo_servicio", "tipo_servicio", "texto"],
  ["concepto", "Concepto (SII)", null, "concepto", "concepto", "texto"],
  ["cod_tramite", "Código de trámite (SII)", null, "cod_tramite", null, "texto"],
];

function letraFactura(numero) {
  const m = /^\s*\d+\s*([A-Z])/i.exec(numero || "");
  return m ? m[1].toUpperCase() : "";
}

function controlFactura(campo, tipo, valor) {
  const atributos = { id: "fac-" + campo, "aria-label": (CAMPOS_FACTURA.find(([c]) => c === campo) || [, campo])[1] };
  if (tipo === "fecha") atributos.type = "date";
  if (tipo === "pesos") atributos.inputmode = "decimal";
  if (campo === "numero" || campo === "cae") atributos.clase = "mono";
  return entrada(tipo === "pesos" ? formatoPesos(valor) : valor, atributos);
}

/** Valor normalizado para comparar (null = no hay dato). */
function normalizarDato(valor, tipo) {
  if (valor === null || valor === undefined || valor === "") return null;
  const texto = String(valor).trim();
  if (!texto) return null;
  if (tipo === "factura") { const m = /^(\d+)\s*[A-Z]?\s*-?\s*(\d+)$/i.exec(texto); return m ? Number(m[1]) + "-" + Number(m[2]) : texto; }
  if (tipo === "letra") { const m = /([ABCM])\s*$/i.exec(texto); return m ? m[1].toUpperCase() : texto.toUpperCase(); }
  if (tipo === "digitos") return texto.replace(/\D/g, "");
  if (tipo === "sap") return texto.replace(/^0+/, "");
  if (tipo === "domicilio") return texto.toUpperCase().replace(/[ÚU]/g, "U").replace(/\s+/g, " ").slice(0, 8);
  // Texto: sin tildes, mayúsculas y sin signos («GRUPO EFIA S.R.L.» = «GRUPO EFIA SRL»).
  return texto.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function textoDato(valor, tipo) {
  if (valor === null || valor === undefined || valor === "") return "—";
  if (tipo === "pesos") return "$ " + formatoPesos(valor);
  if (/^\d{4}-\d{2}-\d{2}$/.test(String(valor))) return String(valor).split("-").reverse().join("/");
  return String(valor);
}

async function pintarPaso3() {
  const contenedor = document.getElementById("asistente-paso-3");
  const factura = expEstado.exp.datos.factura || {};
  let destino = { nombre: "INSSJP", domicilio: "PERU 169", localidad: "CABA" };
  const parametros = await api("GET", "/api/parametros");
  if (parametros && parametros.parametros.destinatario_factura) destino = parametros.parametros.destinatario_factura;
  const valores = Object.assign({ destinatario: destino.nombre, domicilio: destino.domicilio + " " + destino.localidad }, factura);
  expEstado.sii = null;
  expEstado.facturaPdf = null;
  expEstado.revision = null;
  const tiposFactura = Object.fromEntries(CAMPOS_FACTURA.map(([c, , t]) => [c, t]));
  const filas = FILAS_COMPROBANTES.map(([clave, rotulo, campoFactura, claveSii, claveEsperado]) => {
    let celdaFactura;
    if (clave === "periodo") {
      celdaFactura = el("td", { clase: "celda-periodo" },
        controlFactura("periodo_desde", "fecha", valores.periodo_desde), el("span", { clase: "texto-suave", texto: " al " }),
        controlFactura("periodo_hasta", "fecha", valores.periodo_hasta));
    } else if (typeof campoFactura === "string") {
      celdaFactura = el("td", {}, controlFactura(campoFactura, tiposFactura[campoFactura], valores[campoFactura]));
    } else {
      celdaFactura = el("td", { id: "cmp-fac-" + clave, clase: campoFactura ? null : "celda-no-aplica", texto: campoFactura ? "—" : "" });
    }
    return el("tr", { "data-clave": clave },
      el("th", { scope: "row", clase: "izq", texto: rotulo }),
      celdaFactura,
      el("td", { id: "cmp-sii-" + clave, clase: claveSii ? null : "celda-no-aplica", texto: claveSii ? "—" : "" }),
      el("td", { id: "cmp-esp-" + clave, clase: claveEsperado ? null : "celda-no-aplica", texto: claveEsperado ? "—" : "" }),
      el("td", { id: "cmp-est-" + clave }));
  });
  const archivoFactura = el("input", { type: "file", accept: "application/pdf,.pdf" });
  const archivoSii = el("input", { type: "file", accept: "application/pdf,.pdf" });
  // Si el expediente tiene carpeta, sus PDF se eligen de una lista y se leen sin subirlos.
  archivoFactura.carpeta = el("select", { id: "fac-pdf-carpeta" });
  archivoSii.carpeta = el("select", { id: "sii-pdf-carpeta" });
  const desdeCarpeta = el("div", { clase: "grilla-dialogo", hidden: true },
    campoFormulario("fac-pdf-carpeta", "Factura (de la carpeta del expediente)", archivoFactura.carpeta),
    campoFormulario("sii-pdf-carpeta", "Carga en el SII (de la carpeta del expediente)", archivoSii.carpeta));
  const tablaDatos = el("table", { clase: "tabla-comprobantes" },
    el("thead", {}, el("tr", {},
      el("th", { scope: "col", clase: "izq", texto: "Dato" }), el("th", { scope: "col", texto: "Factura" }),
      el("th", { scope: "col", texto: "Carga en el SII" }), el("th", { scope: "col", texto: "Debe ser (expediente)" }),
      el("th", { scope: "col", texto: "" }))),
    el("tbody", {}, ...filas));
  tablaDatos.addEventListener("input", actualizarComparacion);
  vaciar(contenedor,
    el("h3", { texto: tituloPaso(3, "3. Factura y SII") }),
    el("section", { clase: "panel seccion-pdf-oc", "aria-labelledby": "comprobantes-pdf-titulo" },
      el("h4", { id: "comprobantes-pdf-titulo", texto: "Cargar desde los PDF" }),
      el("p", { clase: "texto-suave", texto: "Subí el PDF de la factura y el de su carga en el SII: se completan los datos y se controlan "
        + "enseguida contra el expediente. Podés subir uno solo; lo que no se encuentre lo completás a mano en la tabla." }),
      desdeCarpeta,
      el("div", { clase: "grilla-dialogo" },
        campoFormulario("fac-pdf", "PDF de la factura", archivoFactura, "El PDF digital del proveedor (no un escaneo)."),
        campoFormulario("sii-pdf", "PDF de la carga en el SII", archivoSii, "La constancia «Factura de Proveedor» del SII.")),
      el("div", { clase: "acciones" },
        el("button", { type: "button", texto: "Leer y controlar", onclick: () => leerComprobantesPdf(archivoFactura, archivoSii) }),
        el("details", { clase: "pegar-sii" },
          el("summary", { texto: "¿El PDF del SII no se puede leer? Pegá su texto" }),
          el("div", { clase: "campo campo-ancho" },
            el("label", { for: "sii-texto", texto: "Texto de la factura cargada en el SII" }),
            el("textarea", { id: "sii-texto", rows: "6", spellcheck: "false" })),
          el("div", { clase: "acciones" },
            el("button", { type: "button", clase: "secundario", texto: "Analizar texto del SII", onclick: analizarSii }))))),
    el("form", { clase: "formulario", novalidate: true, onsubmit: guardarFactura },
      el("div", { clase: "encabezado-comprobantes" },
        el("h4", { texto: "Corroborar los datos" }),
        el("div", { id: "comprobantes-resumen", "aria-live": "polite" })),
      el("div", { id: "comprobantes-notas" }),
      el("div", { clase: "tabla-desplazable" }, tablaDatos),
      campoFormulario("sii-fecha-ingreso", "Fecha de ingreso al SII (*)",
        entrada((expEstado.exp.datos.sii || {}).fecha_ingreso || "", { type: "date" }),
        "Se escribe a mano (no sale del PDF). Es la fecha de contabilización al ingresar la factura en SAP (paso «Factura en SAP»)."),
      el("div", { clase: "acciones" },
        el("button", { type: "submit", texto: "Guardar factura y SII" }),
        el("button", { type: "button", clase: "secundario", texto: "Volver a controlar", onclick: () => revisarComprobantes() }),
        factura.numero || expEstado.exp.factura ? el("button", { type: "button", clase: "secundario boton-peligro", texto: "Quitar factura…",
          onclick: () => abrirDialogoQuitarFactura() }) : null,
        botonSiguiente())));
  actualizarComparacion();
  const siiGuardado = expEstado.exp.datos.sii || {};
  if (factura.numero || Object.entries(siiGuardado).some(([k, v]) => k !== "faltantes" && k !== "fecha_ingreso" && v)) revisarComprobantes(true);
  else vaciar(document.getElementById("comprobantes-resumen"),
    el("span", { clase: "texto-suave", texto: "Subí los PDF o completá la factura para controlarla." }));
  cargarPdfsDeCarpeta(archivoFactura, archivoSii, desdeCarpeta);
}

/** Completa las columnas SII / Debe ser y marca en cada fila si coincide. */
function actualizarComparacion() {
  const factura = facturaDelFormulario();
  const sii = expEstado.sii || expEstado.exp.datos.sii || {};
  const esperado = (expEstado.revision && expEstado.revision.esperado) || {};
  for (const [clave, , campoFactura, claveSii, claveEsperado, tipo] of FILAS_COMPROBANTES) {
    let valorFactura = null;
    // Período: el mes en que termina (así se carga en el SII cuando es un período específico).
    if (clave === "periodo") valorFactura = (factura.periodo_hasta || factura.periodo_desde || "").slice(0, 7) || null;
    else if (typeof campoFactura === "string") valorFactura = factura[campoFactura];
    else if (campoFactura) {
      valorFactura = campoFactura(factura);
      document.getElementById("cmp-fac-" + clave).textContent = textoDato(valorFactura, tipo);
    }
    const valorSii = claveSii ? sii[claveSii] : null;
    const valorEsperado = claveEsperado ? esperado[claveEsperado] : null;
    if (claveSii) document.getElementById("cmp-sii-" + clave).textContent = textoDato(valorSii, tipo === "pesos" ? "pesos" : "texto");
    if (claveEsperado) document.getElementById("cmp-esp-" + clave).textContent = textoDato(valorEsperado, "texto");
    const valores = [valorFactura, valorSii, valorEsperado].map((v) => normalizarDato(v, tipo === "pesos" ? "texto" : tipo)).filter((v) => v !== null);
    const estado = document.getElementById("cmp-est-" + clave);
    const fila = estado.closest("tr");
    fila.classList.remove("fila-distinta");
    if (valores.length < 2) {
      vaciar(estado, valores.length ? null : el("span", { clase: "pastilla pastilla-neutra", texto: "Sin dato" }));
    } else if (valores.every((v) => v === valores[0])) {
      vaciar(estado, el("span", { clase: "pastilla pastilla-exito", texto: "Coincide" }));
    } else {
      fila.classList.add("fila-distinta");
      vaciar(estado, el("span", { clase: "pastilla pastilla-error", texto: "No coincide" }));
    }
  }
}

/** Factura del formulario del paso 3 (centavos en int; NaN si el importe está mal escrito). */
function facturaDelFormulario() {
  const factura = Object.assign({}, expEstado.exp.datos.factura || {});
  for (const [campo, , tipo] of CAMPOS_FACTURA) {
    const control = document.getElementById("fac-" + campo);
    if (!control) continue;
    const valor = control.value.trim();
    factura[campo] = tipo === "pesos" ? pesosACentavos(valor) : (valor || null);
  }
  if (expEstado.facturaPdf && expEstado.facturaPdf.menciona) factura.menciona = expEstado.facturaPdf.menciona;
  return factura;
}

/** Lee los PDF elegidos (factura y/o SII), completa la tabla y controla enseguida. */
/** Lo elegido para leer: el PDF subido o, si no, el elegido de la carpeta del expediente (FormData o null). */
function pdfElegido(control) {
  const datos = new FormData();
  if (control.files[0]) {
    datos.append("archivo", control.files[0], control.files[0].name);
    return datos;
  }
  if (control.carpeta && control.carpeta.value) {
    datos.append("expediente", String(expEstado.exp.id));
    datos.append("archivo_carpeta", control.carpeta.value);
    return datos;
  }
  return null;
}

/** Llena las listas de PDF de la carpeta del expediente (si tiene), con el que parece de cada tipo ya elegido. */
async function cargarPdfsDeCarpeta(archivoFactura, archivoSii, bloque) {
  if (!expEstado.exp.datos.carpeta) return;
  const respuesta = await api("GET", "/api/expedientes/" + expEstado.exp.id + "/carpeta/pdfs");
  if (!respuesta) { limpiarAvisos(); return; }  // la carpeta no está en esta PC: queda la subida de siempre
  const opciones = (sugerido) => [el("option", { value: "", texto: respuesta.archivos.length ? "— Elegí un PDF —" : "(no hay PDF en la carpeta)" }),
    ...respuesta.archivos.map((n) => el("option", { value: n, texto: n, selected: sugerido === n }))];
  const buscar = (re) => respuesta.archivos.find((n) => re.test(n)) || "";
  vaciar(archivoFactura.carpeta, ...opciones(buscar(/fc|factura/i)));
  vaciar(archivoSii.carpeta, ...opciones(buscar(/sii/i)));
  bloque.hidden = false;
  // Elegir otro PDF de la lista lo lee y controla enseguida (sin tocar «Leer y controlar»).
  archivoFactura.carpeta.onchange = () => { if (archivoFactura.carpeta.value) leerComprobantesPdf(archivoFactura, archivoSii, { factura: true, sii: false }); };
  archivoSii.carpeta.onchange = () => { if (archivoSii.carpeta.value) leerComprobantesPdf(archivoFactura, archivoSii, { factura: false, sii: true }); };
  // Al abrir el paso: lo que todavía no está guardado y tiene un PDF reconocido en la carpeta se lee y controla solo.
  const datos = expEstado.exp.datos;
  const siiGuardado = Object.entries(datos.sii || {}).some(([k, v]) => k !== "faltantes" && k !== "fecha_ingreso" && v);
  const leer = { factura: Boolean(archivoFactura.carpeta.value && !(datos.factura || {}).numero),
    sii: Boolean(archivoSii.carpeta.value && !siiGuardado) };
  if (leer.factura || leer.sii) {
    const nombres = [leer.factura ? archivoFactura.carpeta.value : null, leer.sii ? archivoSii.carpeta.value : null].filter(Boolean);
    await leerComprobantesPdf(archivoFactura, archivoSii, leer,
      "Se leyeron solos los PDF de la carpeta (" + nombres.join(" y ") + "). Revisá los datos y guardá.");
  }
}

/** Lee el PDF de la factura y/o el del SII (subidos o de la carpeta) y controla. `cuales` limita a uno de los dos;
 * `nota` se muestra arriba de la tabla (p. ej. cuando se leyeron solos al abrir el paso). */
async function leerComprobantesPdf(archivoFactura, archivoSii, cuales, nota) {
  limpiarAvisos();
  const pdfFactura = !cuales || cuales.factura ? pdfElegido(archivoFactura) : null;
  const pdfSii = !cuales || cuales.sii ? pdfElegido(archivoSii) : null;
  if (!pdfFactura && !pdfSii) { mostrarAviso("Elegí el PDF de la factura, el del SII o los dos.", "error"); return; }
  const notas = nota ? [nota] : [];
  if (pdfFactura) {
    const respuesta = await api("POST", "/api/comprobantes/factura-pdf", pdfFactura);
    if (!respuesta) return;
    const leido = respuesta.leido;
    expEstado.facturaPdf = leido;
    for (const [campo, , tipo] of CAMPOS_FACTURA) {
      const valor = leido[campo];
      if (valor === null || valor === undefined || valor === "") continue;
      document.getElementById("fac-" + campo).value = tipo === "pesos" ? formatoPesos(valor) : valor;
    }
    if (leido.faltantes.length) notas.push("No se encontró en la factura: " + leido.faltantes.join(", ") + ". Completalo a mano.");
    notas.push(...leido.avisos);
  }
  if (pdfSii) {
    const respuesta = await api("POST", "/api/comprobantes/sii-pdf", pdfSii);
    if (!respuesta) return;
    usarSii(respuesta.sii, notas);
  }
  await revisarComprobantes(false, notas);
}

/** Toma los datos del SII (del PDF o del texto pegado) y completa lo que falte de la factura. */
function usarSii(sii, notas) {
  expEstado.sii = sii;
  const completar = (campo, valor) => {
    const control = document.getElementById("fac-" + campo);
    if (control && !control.value && valor !== null && valor !== undefined) control.value = valor;
  };
  completar("cae", sii.cae);
  completar("fecha", sii.fecha_emision);
  completar("centavos", sii.monto_centavos === null ? null : formatoPesos(sii.monto_centavos));
  if (sii.faltantes && sii.faltantes.length) notas.push("No se encontró en el SII: " + sii.faltantes.join(", ") + ".");
}

/** Controla factura y SII contra el expediente (sin guardar) y deja el resumen: «3 errores · 1 para verificar». */
async function revisarComprobantes(silencioso, notas) {
  const factura = facturaDelFormulario();
  if (Number.isNaN(factura.centavos)) { mostrarAviso("El importe de la factura no es un importe válido.", "error"); return; }
  const sii = expEstado.sii || expEstado.exp.datos.sii || null;
  const revision = await api("POST", "/api/expedientes/" + expEstado.exp.id + "/comprobantes/revisar", {
    factura, sii, cuit_emisor: expEstado.facturaPdf ? expEstado.facturaPdf.cuit_emisor : null });
  if (!revision) return;
  expEstado.revision = revision;
  actualizarComparacion();
  vaciar(document.getElementById("comprobantes-notas"),
    ...(notas || []).map((nota) => el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: nota }))));
  const cuenta = (nivel) => revision.resultados.filter((r) => r.nivel === nivel).length;
  const resumen = document.getElementById("comprobantes-resumen");
  // El SII sin datos no se controla; avisar que falta (hace falta para caratular) en vez de decir que todo coincide.
  const siiCargado = sii && Object.entries(sii).some(([k, v]) => k !== "faltantes" && k !== "fecha_ingreso" && v);
  if (!revision.resultados.length && siiCargado) {
    vaciar(resumen, el("span", { clase: "pastilla pastilla-exito", texto: "Todo coincide con el expediente" }));
  } else {
    const partes = [];
    const enlace = (cantidad, singular, plural, tono) => el("button", { type: "button", clase: "enlace-resumen tono-" + tono,
      texto: cantidad + " " + (cantidad === 1 ? singular : plural), onclick: () => abrirDialogoRevision(revision) });
    if (!siiCargado) partes.push(el("span", { clase: "pastilla pastilla-aviso", texto: "Falta cargar el SII" }));
    if (cuenta("error")) partes.push(enlace(cuenta("error"), "error", "errores", "error"));
    if (cuenta("salvable")) partes.push(enlace(cuenta("salvable"), "salvable", "salvables", "violeta"));
    if (cuenta("aviso")) partes.push(enlace(cuenta("aviso"), "aviso", "avisos", "aviso"));
    if (cuenta("verificar")) partes.push(enlace(cuenta("verificar"), "para verificar", "para verificar", "info"));
    vaciar(resumen, ...partes.flatMap((p, i) => (i ? [el("span", { clase: "texto-suave", texto: " · " }), p] : [p])));
  }
  if (!silencioso) document.getElementById("comprobantes-resumen").scrollIntoView({ block: "nearest" });
}

/** Ventana con el detalle de lo que no coincide (errores primero). */
function abrirDialogoRevision(revision) {
  const anterior = document.getElementById("dialogo-revision");
  if (anterior) anterior.remove();
  const orden = { error: 0, salvable: 1, aviso: 2, verificar: 3 };
  const items = [...revision.resultados].sort((a, b) => (orden[a.nivel] ?? 9) - (orden[b.nivel] ?? 9)).map((r) =>
    el("div", { clase: "resultado nivel-" + r.nivel },
      el("p", {}, el("span", { clase: "nivel", texto: NIVELES_TEXTO[r.nivel] || r.nivel }),
        (r.ambito === "sii" ? "SII: " : "Factura: ") + r.mensaje)));
  const dialogo = el("dialog", { id: "dialogo-revision", clase: "dialogo dialogo-mediano", "aria-labelledby": "revision-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "revision-titulo", texto: "Control de la factura y el SII" }),
      el("p", { clase: "texto-suave", texto: revision.errores
        ? revision.errores + (revision.errores === 1 ? " error" : " errores") + " para corregir antes de seguir."
        : "Sin errores; revisá lo siguiente." })),
    ...items,
    el("div", { clase: "acciones dialogo-acciones" },
      el("button", { type: "button", texto: "Cerrar", onclick: () => dialogo.close() })));
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
}

async function analizarSii() {
  limpiarAvisos();
  const texto = document.getElementById("sii-texto").value;
  if (!texto.trim()) { mostrarAviso("Pegá el texto de la factura cargada en el SII.", "error"); return; }
  const sii = await api("POST", "/api/comprobantes/analizar", { texto });
  if (!sii) return;
  const notas = [];
  usarSii(sii, notas);
  await revisarComprobantes(false, notas);
}

/** Confirmación para quitar la factura cargada por error (y, si se marca, los datos del SII). */
function abrirDialogoQuitarFactura() {
  const anterior = document.getElementById("dialogo-quitar-factura");
  if (anterior) anterior.remove();
  const exp = expEstado.exp;
  const factura = exp.datos.factura || {};
  const conSii = el("input", { type: "checkbox", id: "quitar-con-sii" });
  const descripcion = "la factura " + (factura.numero || exp.factura || "")
    + (Number.isInteger(factura.centavos) ? " por $ " + formatoPesos(factura.centavos) : "");
  const dialogo = el("dialog", { id: "dialogo-quitar-factura", clase: "dialogo dialogo-mediano", "aria-labelledby": "quitar-factura-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "quitar-factura-titulo", texto: "¿Quitar " + descripcion + "?" }),
      el("p", { clase: "texto-suave", texto: "Se quitan sus datos del expediente para cargar la correcta. Queda registrado en el historial."
        + (exp.estado === "CONTROLADO" ? " El expediente vuelve a «en proceso»: sin factura no está controlado (el EX se conserva)." : "") })),
    el("div", { clase: "dialogo-cuerpo" }, el("div", { clase: "campo campo-casilla" }, conSii,
      el("label", { for: "quitar-con-sii", texto: "Quitar también los datos de la carga en el SII (código de trámite, fecha de ingreso…)" }))),
    el("div", { clase: "acciones dialogo-acciones" },
      el("button", { type: "button", clase: "boton-peligro-lleno", texto: "Sí, quitar la factura", onclick: async () => {
        estado.recargar = () => { dialogo.close(); abrirExpediente(exp.id, expEstado.paso); };
        const actualizado = await api("POST", "/api/expedientes/" + exp.id + "/factura/quitar", { version: exp.version, con_sii: conSii.checked });
        if (!actualizado) { avisoEnDialogo(dialogo, ultimoError()); return; }
        dialogo.close();
        expEstado.exp = actualizado;
        pintarEncabezadoAsistente();
        pintarPaso3();
        mostrarAviso("Factura quitada" + (conSii.checked ? " (y los datos del SII)" : "") + ". Ya podés cargar la correcta.", "exito");
      } }),
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() })));
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
}

async function guardarFactura(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const factura = facturaDelFormulario();
  if (Number.isNaN(factura.centavos)) { mostrarAviso("El importe de la factura no es un importe válido.", "error"); return; }
  const datos = { factura };
  const fechaIngreso = document.getElementById("sii-fecha-ingreso").value || null;
  const siiAnterior = expEstado.exp.datos.sii || {};
  if (expEstado.sii || fechaIngreso !== (siiAnterior.fecha_ingreso || null)) {
    datos.sii = Object.assign({}, expEstado.sii || siiAnterior, { fecha_ingreso: fechaIngreso });
  }
  const mensaje = "Factura" + (expEstado.sii ? " y SII guardados." : " guardada.")
    + (fechaIngreso ? " Fecha de ingreso al SII: " + fechaCorta(fechaIngreso) + "." : " Falta la fecha de ingreso al SII (la pide la factura en SAP).");
  if (await guardarExpediente({ datos }, mensaje)) {
    expEstado.sii = null;
    pintarPaso3();
  }
}

// Paso 4: controles.

const NIVELES_TEXTO = { error: "Error", salvable: "Salvable", aviso: "Aviso", verificar: "Verificar" };

async function pintarPaso4() {
  const contenedor = document.getElementById("asistente-paso-4");
  cargando(contenedor);
  const informe = await api("GET", "/api/expedientes/" + expEstado.exp.id + "/controles");
  if (!informe) { vaciar(contenedor); return; }
  pintarControles(informe);
}

function pintarControles(informe, contenedor, titulo) {
  contenedor = contenedor || document.getElementById("asistente-paso-4");
  const r = informe.resumen;
  const partes = [
    titulo === null ? null : el("h3", { texto: titulo || "4. Controles" }),
    el("ul", { clase: "resumen-controles", "aria-label": "Resumen de controles" },
      el("li", { texto: "Errores: " + r.error }),
      el("li", { texto: "Salvables: " + r.salvable + " (con nota: " + r.salvable_con_nota + ")" }),
      el("li", { texto: "Avisos: " + r.aviso }),
      el("li", { texto: "Para verificar: " + r.verificar })),
  ];
  if (!informe.resultados.length) {
    partes.push(el("p", { clase: "nota-guardada", texto: "Sin observaciones: el expediente pasa todos los controles." }));
  }
  informe.resultados.forEach((resultado, i) => {
    const bloque = el("div", { clase: "resultado nivel-" + resultado.nivel },
      el("p", {}, el("span", { clase: "nivel", texto: NIVELES_TEXTO[resultado.nivel] || resultado.nivel }), resultado.mensaje));
    if (resultado.nivel === "salvable") {
      const id = "nota-" + i;
      const area = el("textarea", { id, rows: "4" });
      area.value = resultado.nota_guardada ? resultado.nota_guardada.texto : (resultado.nota_sugerida || "");
      bloque.append(
        el("div", { clase: "campo campo-ancho" }, el("label", { for: id, texto: "Nota aclaratoria (editable)" }), area),
        resultado.nota_guardada
          ? el("p", { clase: "nota-guardada", texto: "Nota guardada por " + resultado.nota_guardada.usuario + "." })
          : el("p", { clase: "texto-suave", texto: "Falta guardar la nota para poder pasar a CONTROLADO." }),
        el("div", { clase: "acciones" }, el("button", { type: "button", texto: "Guardar nota",
          onclick: () => guardarNota(resultado, area.value) })));
    }
    partes.push(bloque);
  });
  partes.push(el("div", { clase: "acciones" },
    el("button", { type: "button", clase: "secundario", texto: "Volver a controlar",
      onclick: () => (esTramite() ? mostrarPaso(expEstado.paso) : pintarPaso4()) })));
  vaciar(contenedor, ...partes);
}

async function guardarNota(resultado, texto) {
  limpiarAvisos();
  if (!texto.trim()) { mostrarAviso("Escribí el texto de la nota aclaratoria.", "error"); return; }
  const exp = expEstado.exp;
  estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
  const datos = await api("POST", "/api/expedientes/" + exp.id + "/notas", {
    version: exp.version, codigo: resultado.codigo, referencia: resultado.referencia, texto,
  });
  if (!datos) return;
  expEstado.exp = datos.expediente;
  pintarEncabezadoAsistente();
  if (esTramite()) mostrarPaso(expEstado.paso); else pintarControles(datos);
  mostrarAviso("Nota aclaratoria guardada.", "exito");
}

// Copiar al portapapeles.

function escaparHtml(texto) {
  return String(texto).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

async function copiarTexto(texto) {
  try {
    await navigator.clipboard.writeText(texto);
    mostrarAviso("Texto copiado.", "exito");
  } catch (error) {
    mostrarAviso("No se pudo copiar. Seleccioná el texto y copialo a mano.", "error");
  }
}

/** Copia como HTML justificado (un <p> por párrafo) y también como texto plano, para pegar en GDE. */
async function copiarConFormato(texto) {
  const html = texto.split("\n").map((p) => '<p style="text-align: justify">' + escaparHtml(p) + "</p>").join("");
  try {
    await navigator.clipboard.write([new ClipboardItem({
      "text/html": new Blob([html], { type: "text/html" }),
      "text/plain": new Blob([texto], { type: "text/plain" }),
    })]);
    mostrarAviso("Texto copiado con formato.", "exito");
  } catch (error) {
    await copiarTexto(texto);
  }
}

function bloqueTexto(titulo, texto, conFormato) {
  return el("div", { clase: "panel" },
    el("h4", { texto: titulo }),
    el("p", { clase: "texto-generado", texto }),
    el("div", { clase: "acciones" },
      conFormato ? el("button", { type: "button", texto: "Copiar con formato", "aria-label": "Copiar con formato: " + titulo,
        onclick: () => copiarConFormato(texto) }) : null,
      el("button", { type: "button", clase: conFormato ? "secundario" : null, texto: "Copiar", "aria-label": "Copiar: " + titulo,
        onclick: () => copiarTexto(texto) })));
}

/** Botón del certificado de validación: primero verifica (y avisa qué falta), después descarga el .docx. */
function botonCertificado(clase) {
  return el("button", { type: "button", clase: clase || null, texto: "Descargar certificado de validación (.docx)",
    onclick: async () => {
      limpiarAvisos();
      const base = "/api/expedientes/" + expEstado.exp.id;
      const listo = await api("GET", base + "/cv/verificar");
      if (!listo) return;
      const enlace = el("a", { href: base + "/cv.docx", download: "" });
      document.body.append(enlace);
      enlace.click();
      enlace.remove();
    } });
}

// Paso 5: textos generados.

async function pintarPaso5() {
  const contenedor = document.getElementById("asistente-paso-5");
  cargando(contenedor);
  const textos = await api("GET", "/api/expedientes/" + expEstado.exp.id + "/textos");
  const correctivo = expEstado.exp.tipo === "CORRECTIVO" ? seccionCorrectivo(textos)
    : expEstado.exp.tipo === "EVENTUAL" ? seccionEventual(textos) : null;
  if (!textos) {
    vaciar(contenedor, el("h3", { texto: "5. Textos" }), correctivo,
      el("div", { clase: "acciones" }, botonCertificado()),
      el("p", { clase: "texto-suave", texto: "Completá los datos que faltan (ver el mensaje de arriba) para generar los textos. "
        + "El certificado de validación no necesita la factura: sale con el período y las cantidades de los remitos." }));
    return;
  }
  const base = "/api/expedientes/" + expEstado.exp.id;
  const partes = [
    el("h3", { texto: "5. Documentos y textos" }),
    el("div", { clase: "acciones" },
      botonCertificado(),
      textos.autorizacion
        ? el("a", { clase: "boton secundario", href: base + "/autorizacion.docx", download: "", texto: "Descargar autorización (.docx)" })
        : null),
    correctivo,
    bloqueTexto("Carátula", textos.caratula, false),
  ];
  if (textos.autorizacion) {
    partes.push(bloqueTexto("Referencia de la autorización", textos.autorizacion.referencia, false));
    partes.push(bloqueTexto("Autorización de pago", textos.autorizacion.cuerpo, true));
  } else if (textos.autorizacion_error) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: "Autorización: " + textos.autorizacion_error })));
  }
  if (textos.constancia_comodato) {
    partes.push(bloqueTexto("Referencia de la constancia de comodato", textos.constancia_comodato.referencia, false));
    partes.push(bloqueTexto("Constancia de recepción de comodato", textos.constancia_comodato.cuerpo, true));
  } else if (textos.constancia_comodato_error) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: "Constancia de comodato: " + textos.constancia_comodato_error })));
  }
  if (textos.sap) {
    const { ingreso, contabilizada, entrada } = textos.sap;
    partes.push(el("h4", { texto: "Textos para SAP" }));
    if (ingreso.aviso_largo) partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: ingreso.aviso_largo })));
    const fila = (etiqueta, valor) => el("tr", {},
      el("th", { scope: "row", texto: etiqueta }),
      el("td", { clase: "mono", texto: valor }),
      el("td", {}, el("button", { type: "button", clase: "secundario", texto: "Copiar",
        "aria-label": "Copiar " + etiqueta, onclick: () => copiarTexto(valor) })));
    partes.push(el("div", { clase: "tabla-desplazable" }, el("table", {}, el("tbody", {},
      fila("Ingreso: fecha de documento", ingreso.fecha_documento),
      fila("Ingreso: importe", ingreso.importe),
      fila("Ingreso: Texto (" + ingreso.largo_texto + " caracteres)", ingreso.texto),
      fila("Ingreso: asignación", ingreso.asignacion),
      fila("Ingreso: TXT cabecera", ingreso.txt_cabecera),
      fila("Ingreso: clase", ingreso.clase),
      fila("Contabilizada: TXT cabecera", contabilizada.txt_cabecera),
      fila(entrada.transaccion + ": fecha de documento", entrada.fecha_documento),
      fila(entrada.transaccion + ": fecha de contabilización", entrada.fecha_contabilizacion),
      fila(entrada.transaccion + ": período", entrada.periodo),
      fila(entrada.transaccion + ": texto breve", entrada.texto_breve),
      ...entrada.renglones.map((r) => fila(entrada.transaccion + ": cantidad renglón " + r.pos, r.cantidad))))));
  } else if (textos.sap_error) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: "Textos SAP: " + textos.sap_error })));
  }
  partes.push(el("h4", { texto: "Referencias GDE y nombres de archivo" }));
  if (textos.referencias_error) partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: textos.referencias_error })));
  partes.push(el("div", { clase: "tabla-desplazable" }, el("table", {},
    el("thead", {}, el("tr", {}, ...["Referencia", "Archivo", ""].map((t) => el("th", { scope: "col", texto: t })))),
    el("tbody", {}, ...textos.referencias.map((r) => el("tr", {},
      el("td", { texto: r.referencia }),
      el("td", { clase: "mono", texto: r.archivo }),
      el("td", {}, el("button", { type: "button", clase: "secundario", texto: "Copiar",
        "aria-label": "Copiar la referencia " + r.referencia, onclick: () => copiarTexto(r.referencia) }))))))));
  vaciar(contenedor, ...partes);
}

// Paso 6: números GDE.

const RE_GDE = /^(EX|IF|PV|RM|DOCFI|NO|ME|PROSA|IFGRA|ITFCO)-\d{4}-\d{6,9}-( -)?INSSJP-[A-Z0-9]+#INSSJP$/;
const CAMPOS_GDE = [
  ["expediente", "Expediente (EX)"], ["factura", "Factura"], ["sii", "Carga en SII"],
  ["oc_pdf", "PDF de la OC (vacío = el de la OC)"], ["remito_equipo", "Remito del equipo en comodato"], ["cv", "Certificado de validación"],
  ["vale_hoja", "Vale / hoja de entrada"], ["autorizacion", "Autorización de pago"], ["constancia", "Constancia de comodato"],
  ["contabilizacion", "Constancia de contabilización"],
];

/** Igual que util.normalizar_gde: mayúsculas, % → #, "-   -" → "- -" y sin el resto de los espacios. */
function normalizarGde(texto) {
  return String(texto || "").toUpperCase().replace(/%/g, "#").replace(/-\s+-/g, "-\u0000-").replace(/\s+/g, "").replace(/\u0000/g, " ");
}

// Tipo de documento de GDE de cada documento del expediente y con qué empieza su número (se ve al lado del campo).
const TIPOS_DOC_GDE = {
  factura: ["FACTU", ["DOCFI"]], remitos: ["REMIT", ["RM"]], remito_equipo: ["REMIT", ["RM"]], autorizacion: ["PROSA", ["IF"]],
  sii: ["IFGRA", ["IF"]], oc_pdf: ["IFGRA", ["IF"]], cv: ["IFGFC", ["IF"]], vale_hoja: ["IFGRA", ["IF"]],
  constancia: ["IFGRA", ["IF"]], contabilizacion: ["IFGRA", ["IF"]], aclaracion: ["IFGRA o PV", ["IF", "PV"]],
};

/** El tipo de documento según el id del campo («gde-factura», «eif-3-remitos», «tr-cv», «…-aclaracion-2»). */
function tipoDocGde(id) {
  const clave = id.replace(/-\d+$/, "").split("-").pop();
  return id.startsWith("central-") ? null : TIPOS_DOC_GDE[clave] || null;
}

function entradaGde(id, etiqueta, valor) {
  const control = entrada(valor || "", { id, clase: "mono", autocomplete: "off", spellcheck: "false" });
  const ayuda = el("p", { id: id + "-estado", clase: "texto-suave", "aria-live": "polite" });
  control.setAttribute("aria-describedby", id + "-estado");
  const tipo = tipoDocGde(id);
  const revisar = () => {
    const normalizado = normalizarGde(control.value);
    if (!control.value.trim()) { ayuda.textContent = ""; control.removeAttribute("aria-invalid"); return; }
    if (RE_GDE.test(normalizado) && tipo && !tipo[1].includes(normalizado.split("-")[0])) {
      // Válido, pero no es el tipo de documento que corresponde: se avisa (no se bloquea).
      ayuda.textContent = "⚠ Este documento es " + tipo[0] + ": su número empieza con " + tipo[1].join(" o ") + ".";
      control.removeAttribute("aria-invalid");
    } else if (RE_GDE.test(normalizado)) {
      ayuda.textContent = "✓ Válido: " + normalizado;
      control.removeAttribute("aria-invalid");
    } else {
      ayuda.textContent = "✗ Formato no válido (por ejemplo IF-2026-90061259-INSSJP-GESP#INSSJP).";
      control.setAttribute("aria-invalid", "true");
    }
  };
  control.addEventListener("input", revisar);
  revisar();
  return el("div", { clase: "campo campo-ancho" },
    el("label", { for: id }, etiqueta, tipo ? el("span", { clase: "tipo-gde", texto: tipo[0] + " · " + tipo[1].join(" / ") }) : null),
    control, ayuda);
}

function pintarPaso6() {
  const contenedor = document.getElementById("asistente-paso-6");
  const exp = expEstado.exp;
  const gde = exp.datos.gde || {};
  const remitos = exp.datos.remitos.filter((r) => !r.es_equipo_comodato);
  const campos = CAMPOS_GDE.map(([clave, etiqueta]) => entradaGde("gde-" + clave, etiqueta, gde[clave]));
  const orden = campoFormulario("gde-orden", "Orden del remito del equipo en el expediente",
    entrada(gde.orden_remito_equipo ?? "", { type: "number", min: "1", inputmode: "numeric", clase: "entrada-corta" }));
  const remitosGde = remitos.length ? [entradaGde("gde-remitos", "Remitos (RM, uno para todos: " + remitos.map((r) => r.numero).join(", ") + ")",
    rmDeRemitos(gde, remitos.map((r) => r.numero)))] : [];
  const aclaracionesClasico = editorAclaraciones("gde-aclaracion", gde.aclaraciones);
  expEstado.leerAclaraciones = aclaracionesClasico.leer;
  vaciar(contenedor,
    el("h3", { texto: "6. Números de GDE" }),
    el("form", { clase: "formulario", novalidate: true, onsubmit: guardarGde },
      ...campos.slice(0, 4),
      remitosGde.length ? el("h4", { texto: "Remitos" }) : null,
      ...remitosGde,
      ...campos.slice(4),
      el("h4", { texto: "Aclaraciones" }),
      aclaracionesClasico.nodo,
      orden,
      el("div", { clase: "acciones" },
        el("button", { type: "submit", texto: "Guardar números GDE" }),
        botonSiguiente())));
}

async function guardarGde(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const exp = expEstado.exp;
  const gde = {};
  for (const [clave] of CAMPOS_GDE) gde[clave] = document.getElementById("gde-" + clave).value.trim();
  gde.caratula = (exp.datos.gde || {}).caratula || "";  // ya no se pide: se conserva el que hubiera (migrados)
  gde.aclaraciones = expEstado.leerAclaraciones ? expEstado.leerAclaraciones() : [];
  const campoRm = document.getElementById("gde-remitos");
  gde.remitos = remitosConRm(exp.datos.remitos.filter((r) => !r.es_equipo_comodato).map((r) => r.numero), campoRm ? campoRm.value.trim() : "");
  gde.orden_remito_equipo = document.getElementById("gde-orden").value.trim() || null;
  estado.recargar = () => abrirExpediente(exp.id, 6);
  const actualizado = await api("PUT", "/api/expedientes/" + exp.id + "/gde", { version: exp.version, gde });
  if (!actualizado) return;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  pintarPaso6();
  mostrarAviso("Números GDE guardados.", "exito");
}

// Paso 5, solo CORRECTIVO: presupuestos, informe económico (con Copiar) e informe mensual.

function filaPresupuesto(p, indice) {
  return el("div", { clase: "fila-presupuesto filtros" },
    campoFormulario("pres-prov-" + indice, "Proveedor del presupuesto " + (indice + 1), entrada(p.proveedor || "", { autocomplete: "off" })),
    campoFormulario("pres-monto-" + indice, "Importe $", entrada(p.centavos != null ? formatoPesos(p.centavos) : "",
      { inputmode: "decimal", clase: "entrada-corta" })));
}

function seccionCorrectivo(textos) {
  const exp = expEstado.exp;
  const c = exp.datos.correctivo || {};
  const presupuestos = (c.presupuestos && c.presupuestos.length ? c.presupuestos : [{}, {}]).slice();
  const lista = el("div", { id: "correctivo-presupuestos" }, ...presupuestos.map(filaPresupuesto));
  const formulario = el("form", { clase: "formulario panel", novalidate: true, onsubmit: guardarCorrectivo },
    el("h4", { texto: "Mantenimiento correctivo" }),
    campoFormulario("corr-procedimiento", "Procedimiento", entrada(c.procedimiento || "", { autocomplete: "off", placeholder: "CAM 12/2026" })),
    campoFormulario("corr-objeto", "Objeto del correctivo", entrada(c.objeto_correctivo || "", { autocomplete: "off" })),
    lista,
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Agregar presupuesto", onclick: () => {
      lista.append(filaPresupuesto({}, lista.childElementCount));
    } })),
    campoFormulario("corr-informes", "Informes (números GDE, uno por línea)",
      Object.assign(el("textarea", { rows: "3" }), { value: (c.informes || []).join("\n") })),
    campoFormulario("corr-monto", "Monto a convalidar $", entrada(c.monto_convalidado != null ? formatoPesos(c.monto_convalidado) : "",
      { inputmode: "decimal", clase: "entrada-corta" })),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar correctivo" })));
  const partes = [formulario];
  if (textos && textos.correctivo && textos.correctivo.porcentaje_convalidado !== null) {
    partes.push(el("p", { texto: "Convalidado: " + textos.correctivo.porcentaje_convalidado + " % del renglón de correctivo ($ "
      + formatoPesos(textos.correctivo.importe_renglon) + ")." }));
  }
  if (textos && textos.referencia_correctivo) partes.push(bloqueTexto("Referencia del correctivo", textos.referencia_correctivo, false));
  if (textos && textos.informe_economico) partes.push(bloqueTexto("Informe económico", textos.informe_economico, true));
  for (const clave of ["referencia_correctivo_error", "informe_economico_error"]) {
    if (textos && textos[clave]) partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: textos[clave] })));
  }
  const mes = entrada(exp.periodo || "", { inputmode: "numeric", clase: "entrada-corta", placeholder: "AAAA-MM" });
  const resultado = el("div", { id: "correctivo-mensual" });
  partes.push(el("form", { clase: "formulario panel", novalidate: true, onsubmit: (e) => { e.preventDefault(); informeMensualCorrectivos(mes.value.trim(), resultado); } },
    el("h4", { texto: "Informe mensual de correctivos" }),
    campoFormulario("corr-mes", "Mes (AAAA-MM)", mes),
    el("div", { clase: "acciones" }, el("button", { type: "submit", clase: "secundario", texto: "Ver informe del mes" })),
    resultado));
  return el("div", { clase: "seccion-correctivo" }, ...partes);
}

async function guardarCorrectivo(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const exp = expEstado.exp;
  const presupuestos = [];
  const filas = document.querySelectorAll("#correctivo-presupuestos .fila-presupuesto");
  for (let i = 0; i < filas.length; i++) {
    const proveedor = document.getElementById("pres-prov-" + i).value.trim();
    const texto = document.getElementById("pres-monto-" + i).value;
    const centavos = pesosACentavos(texto);
    if (!proveedor && centavos === null) continue;
    if (centavos === null || Number.isNaN(centavos)) { mostrarAviso("El importe del presupuesto " + (i + 1) + " no es válido.", "error"); return; }
    presupuestos.push({ proveedor, centavos });
  }
  const monto = pesosACentavos(document.getElementById("corr-monto").value);
  if (Number.isNaN(monto)) { mostrarAviso("El monto a convalidar no es válido.", "error"); return; }
  const correctivo = {
    procedimiento: document.getElementById("corr-procedimiento").value.trim(),
    objeto_correctivo: document.getElementById("corr-objeto").value.trim(),
    presupuestos,
    informes: document.getElementById("corr-informes").value.split(/\n/).map((l) => l.trim()).filter(Boolean),
    monto_convalidado: monto,
  };
  estado.recargar = () => abrirExpediente(exp.id, 5);
  const actualizado = await api("PUT", "/api/expedientes/" + exp.id + "/correctivo", { version: exp.version, correctivo });
  if (!actualizado) return;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  await pintarPaso5();
  mostrarAviso("Correctivo guardado.", "exito");
}

async function informeMensualCorrectivos(mes, destino) {
  limpiarAvisos();
  const filas = await api("GET", "/api/correctivos/informe-mensual?mes=" + encodeURIComponent(mes));
  if (!filas) { vaciar(destino); return; }
  if (!filas.length) { vaciar(destino, el("p", { clase: "texto-suave", texto: "No hay correctivos con período " + mes + "." })); return; }
  const lineas = filas.map((f) => [f.expediente || "N° " + f.id, f.oc, f.procedimiento, f.adjudicatario, f.detalle,
    f.monto != null ? "$ " + formatoPesos(f.monto) : ""]);
  const encabezados = ["Expediente", "OC", "Procedimiento", "Adjudicatario", "Detalle", "Monto"];
  const comoTexto = [encabezados.join("\t"), ...lineas.map((l) => l.join("\t"))].join("\n");
  vaciar(destino, tabla(encabezados, lineas),
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Copiar tabla",
      onclick: () => copiarTexto(comoTexto) })));
}

// Paso 5, solo EVENTUAL: campos de la solicitud de pago eventual y sus 8 párrafos (Copiar por párrafo).

const CAMPOS_EVENTUAL = [
  ["tipo_factura", "Tipo de factura (B o C)"],
  ["establecimiento", "Establecimiento / hospital (para la referencia)"],
  ["establecimiento_detallado", "Nombre del establecimiento detallado"],
  ["tipo_servicio", "Tipo de servicio (ej.: mantenimiento preventivo de los ascensores)"],
  ["docfi", "N° de documento financiero (DOCFI)"],
  ["orden_docfi", "Orden del DOCFI"],
  ["remito", "N° de remito (vacío = el primero cargado)"],
  ["documento_remito", "N° GDE del remito"],
  ["orden_remito", "Orden del remito"],
  ["providencia_informe", "N° de providencia del informe técnico"],
  ["orden_informe", "Orden del informe técnico"],
  ["cargo_responsable", "Cargo del responsable técnico"],
  ["responsable", "Nombre y apellido del responsable"],
  ["cuit", "CUIT del proveedor (vacío = el del padrón)"],
  ["orden_compra", "N° de OC (vacío = la del expediente)"],
  ["vencimiento_oc", "Vencimiento de la OC (AAAA-MM-DD; vacío = fin de vigencia)"],
  ["expediente_anterior", "Expediente anterior (de la OC)"],
  ["providencia_prorroga", "N° de providencia de prórroga"],
  ["orden_prorroga", "Orden de la prórroga"],
  ["gerencia", "Gerencia competente"],
  ["nota_autorizacion", "N° de nota de autorización"],
  ["orden_autorizacion", "Orden de la nota de autorización"],
];

function seccionEventual(textos) {
  const exp = expEstado.exp;
  const guardado = exp.datos.eventual || {};
  const formulario = el("form", { clase: "formulario panel", novalidate: true, onsubmit: guardarEventual },
    el("h4", { texto: "Solicitud de pago eventual" }),
    el("p", { clase: "texto-suave", texto: "La factura, el importe, el período y el expediente GDE salen de los pasos 1, 3 y 6." }),
    el("div", { clase: "filtros" }, ...CAMPOS_EVENTUAL.map(([clave, etiqueta]) =>
      campoFormulario("ev-" + clave, etiqueta, entrada(guardado[clave] || "", { autocomplete: "off" })))),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar solicitud" })));
  const partes = [formulario];
  const solicitud = textos && textos.solicitud_pago_eventual;
  if (solicitud) {
    partes.push(bloqueTexto("Referencia de la solicitud", solicitud.referencia, false));
    solicitud.parrafos.forEach((parrafo, i) => partes.push(bloqueTexto("Párrafo " + (i + 1), parrafo, false)));
    partes.push(el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Copiar los 8 párrafos",
      onclick: () => copiarTexto(solicitud.parrafos.join("\n\n")) })));
  } else if (textos && textos.solicitud_pago_eventual_error) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: textos.solicitud_pago_eventual_error })));
  }
  return el("div", { clase: "seccion-eventual" }, ...partes);
}

async function guardarEventual(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const exp = expEstado.exp;
  const eventual = {};
  for (const [clave] of CAMPOS_EVENTUAL) eventual[clave] = document.getElementById("ev-" + clave).value.trim();
  if (eventual.vencimiento_oc && !/^\d{4}-\d{2}-\d{2}$/.test(eventual.vencimiento_oc)) {
    mostrarAviso("El vencimiento de la OC debe tener la forma AAAA-MM-DD.", "error");
    return;
  }
  estado.recargar = () => abrirExpediente(exp.id, 5);
  const actualizado = await api("PUT", "/api/expedientes/" + exp.id + "/eventual", { version: exp.version, eventual });
  if (!actualizado) return;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  await pintarPaso5();
  mostrarAviso("Solicitud de pago eventual guardada.", "exito");
}

// --- Trámite del expediente común (orden real) ----------------------------------------------

/** Textos del trámite (no fallan si falta algo: cada parte trae su motivo en <clave>_error). */
function textosTramite() {
  return api("GET", "/api/expedientes/" + expEstado.exp.id + "/tramite");
}

/** Guarda un paso del trámite (con la versión) y vuelve a pintar el paso actual. */
async function tramitar(accion, valores, mensaje) {
  limpiarAvisos();
  const exp = expEstado.exp;
  estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
  const actualizado = await api("POST", "/api/expedientes/" + exp.id + "/tramite",
    Object.assign({ version: exp.version, accion }, valores || {}));
  if (!actualizado) return null;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  mostrarPaso(expEstado.paso);
  mostrarAviso(mensaje, "exito");
  return actualizado;
}

function filaCopiar(etiqueta, valor) {
  return el("tr", {},
    el("th", { scope: "row", texto: etiqueta }),
    el("td", { clase: "mono", texto: valor }),
    el("td", {}, el("button", { type: "button", clase: "secundario", texto: "Copiar",
      "aria-label": "Copiar " + etiqueta, onclick: () => copiarTexto(valor) })));
}

function tablaCopiar(filas) {
  return el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-copiar" }, el("tbody", {}, ...filas)));
}

function avisoFalta(texto) {
  return el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto }));
}


/** Pastilla de un documento que se firma en GDE: sin enviar, en firma (con fecha) o firmado (con su número). */
function estadoFirma(numero, enFirma) {
  if (numero) return el("p", {}, el("span", { clase: "pastilla pastilla-exito", texto: "Firmado" }), " " + numero);
  if (enFirma) return el("p", {}, el("span", { clase: "pastilla pastilla-violeta", texto: "En proceso de firma" }),
    " desde el " + fechaCorta(enFirma));
  return el("p", {}, el("span", { clase: "pastilla pastilla-neutra", texto: "Sin enviar a firma" }));
}

/** Marca «hecho» de un paso (ingreso en SAP, factura en SAP): botón para marcarlo o, si ya está, la fecha y deshacer. */
function marcaHecho(accion, fecha, textoHacer, textoHecho) {
  if (fecha) {
    return el("div", { clase: "acciones" },
      el("span", { clase: "pastilla pastilla-exito", texto: textoHecho + " el " + fechaCorta(fecha) }),
      el("button", { type: "button", clase: "secundario", texto: "Desmarcar",
        onclick: () => tramitar(accion, { hecho: false }, "Marca quitada.") }), botonSiguiente());
  }
  return el("div", { clase: "acciones" }, el("button", { type: "button", texto: textoHacer,
    onclick: () => tramitar(accion, { hecho: true }, textoHecho + ".") }), botonSiguiente());
}

// 3. Certificado de validación: descarga, referencia, «en firma» y N° GDE del firmado (tarda ~1 día en firmarse).
async function pintarPasoCertificado() {
  const contenedor = document.getElementById("asistente-paso-8");
  cargando(contenedor);
  const textos = await textosTramite();
  if (!textos) { vaciar(contenedor); return; }
  vaciar(contenedor,
    el("h3", { texto: tituloPaso(8) }),
    el("p", { clase: "texto-suave", texto: "Sale con el período y las cantidades de los remitos: no necesita la factura." }),
    el("div", { clase: "acciones" }, botonCertificado()),
    textos.referencia_cv ? bloqueTexto("Referencia GDE del certificado", textos.referencia_cv, false)
      : avisoFalta("Referencia: " + textos.referencia_cv_error),
    el("p", { clase: "texto-suave", texto: "La firma del certificado se marca en «Carga en GDE», cuando se sube todo a GDE." }),
    el("div", { clase: "acciones" }, botonSiguiente()));
}

// 4. Ingreso en SAP del bien (vale de entrada, un bloque por remito) o del servicio (hoja de entrada).
async function pintarPasoIngresoSap() {
  const contenedor = document.getElementById("asistente-paso-9");
  cargando(contenedor);
  const textos = await textosTramite();
  if (!textos) { vaciar(contenedor); return; }
  const tramite = expEstado.exp.datos.tramite || {};
  const e = textos.entrada_sap;
  const partes = [el("h3", { texto: tituloPaso(9) })];
  if (!e) {
    partes.push(avisoFalta(textos.entrada_sap_error));
  } else if (e.tipo === "BIEN") {
    partes.push(el("p", { clase: "texto-suave", texto: "Ingreso de material (vale de entrada): un ingreso por remito." }),
      tablaCopiar([filaCopiar("OC", e.oc), filaCopiar("Fecha de documento", e.fecha_documento)]));
    for (const r of e.remitos) {
      partes.push(el("h4", { texto: "Remito " + r.numero }), tablaCopiar([
        filaCopiar("N° de remito (nota de entrega)", r.numero),
        filaCopiar("Fecha de entrega (del remito)", r.fecha),
        ...r.renglones.map((x) => filaCopiar("Cantidad renglón " + x.pos, x.cantidad))]),
      r.renglones.length ? null : avisoFalta("Este remito no tiene cantidades cargadas (en «Remitos»)."));
    }
  } else {
    partes.push(el("p", { clase: "texto-suave", texto: "Hoja de entrada de servicios: período validado, no el de toda la OC." }),
      tablaCopiar([
        filaCopiar("OC", e.oc),
        filaCopiar("Texto breve", e.texto_breve),
        filaCopiar("Fecha desde", e.desde),
        filaCopiar("Fecha hasta", e.hasta),
        filaCopiar("Centro (lugar de servicio)", e.centro),
        ...e.renglones.map((x) => filaCopiar("Cantidad renglón " + x.pos, x.cantidad))]));
  }
  partes.push(marcaHecho("ingreso_sap", tramite.ingreso_sap, "Marcar como ingresado en SAP", "Ingresado en SAP"));
  vaciar(contenedor, ...partes);
}

// 6. Caratulación: controles en orden, datos para caratular, motivo y N° de expediente (EX).
async function pintarPasoCaratulacion() {
  const contenedor = document.getElementById("asistente-paso-10");
  cargando(contenedor);
  const [textos, informe] = [await textosTramite(), await api("GET", "/api/expedientes/" + expEstado.exp.id + "/controles")];
  if (!textos || !informe) { vaciar(contenedor); return; }
  const exp = expEstado.exp;
  const gde = exp.datos.gde || {};
  const r = informe.resumen;
  const bloquea = r.error > 0 || r.salvable > r.salvable_con_nota;
  const controlesDiv = el("div", {});
  pintarControles(informe, controlesDiv, null);
  const c = textos.caratulacion;
  const partes = [el("h3", { texto: tituloPaso(10) })];
  if (bloquea) {
    partes.push(el("div", { clase: "mensaje mensaje-error" }, el("p", { texto: "Todavía no se puede caratular: hay " + r.error
      + " errores y " + (r.salvable - r.salvable_con_nota) + " salvables sin nota. Resolvelos abajo." })), controlesDiv);
  } else {
    partes.push(el("div", { clase: "mensaje mensaje-exito" }, el("p", { texto: "Controles en orden"
      + (r.aviso || r.verificar ? " (" + r.aviso + " avisos y " + r.verificar + " para verificar)" : "") + ": ya se puede caratular." })),
    el("details", { clase: "detalle-controles" }, el("summary", { texto: "Ver los controles" }), controlesDiv));
  }
  partes.push(el("h4", { texto: "Datos para caratular" }), tablaCopiar([
    filaCopiar("Código de trámite", c.codigo_tramite),
    filaCopiar("Mail", c.mail),
    filaCopiar("N°", c.numero),
    filaCopiar("Oficina", c.oficina),
    textos.caratula ? filaCopiar("Motivo", textos.caratula) : null]));
  if (!textos.caratula) partes.push(avisoFalta("Motivo: " + textos.caratula_error));
  partes.push(el("form", { clase: "formulario panel", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    tramitar("caratular", { expediente: document.getElementById("tr-ex").value.trim() }, "N° de expediente guardado.");
  } },
    entradaGde("tr-ex", "N° de expediente (EX)", gde.expediente),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar N° de expediente" }), botonSiguiente())));
  vaciar(contenedor, ...partes);
}

/** Los remitos del expediente van todos en un solo documento de GDE (un RM): el número que tienen (el primero cargado). */
function rmDeRemitos(gde, numeros) {
  const porRemito = (gde || {}).remitos || {};
  return numeros.map((n) => porRemito[n]).find(Boolean) || "";
}

/** El RM de los remitos guardado para cada uno (así lo leen el pase, la NUMERACIÓN y lo ya migrado). */
function remitosConRm(numeros, rm) {
  return rm ? Object.fromEntries(numeros.map((n) => [n, rm])) : {};
}

/** Aclaraciones de la carga en GDE: hasta MAX_ACLARACIONES números IF o PV, una fila cada una, con «+ Otra aclaración».
 * Devuelve { nodo, leer } (leer → la lista sin las vacías). Se usa en el trámite, en la entrega y en el asistente clásico. */
function editorAclaraciones(idBase, guardadas) {
  const lista = el("div", { clase: "lista-aclaraciones" });
  const otra = el("button", { type: "button", clase: "secundario", texto: "+ Otra aclaración" });
  const agregar = (valor) => {
    const n = lista.children.length + 1;
    lista.append(entradaGde(idBase + "-" + n, "Aclaración " + n + " (IF o PV)", valor));
    otra.disabled = lista.children.length >= MAX_ACLARACIONES;
  };
  otra.addEventListener("click", () => { agregar(""); lista.lastElementChild.querySelector("input").focus(); });
  ((guardadas || []).length ? guardadas : [""]).forEach(agregar);
  return {
    nodo: el("div", { clase: "aclaraciones" },
      el("p", { clase: "texto-suave", texto: "Si el expediente lleva aclaraciones, cargá su número (IF o PV). Hasta " + MAX_ACLARACIONES + "." }),
      lista, el("div", { clase: "acciones" }, otra)),
    leer: () => [...lista.querySelectorAll("input")].map((i) => i.value.trim()).filter(Boolean),
  };
}

// Documentos de la carga en GDE (la autorización y la constancia de contabilización van en sus propios pasos).
const GDE_DE_REFERENCIA = { factura: "factura", sii: "sii", remito_equipo: "remito_equipo", vale_hoja: "vale_hoja" };

function tarjetaGde(titulo, referencia, campo) {
  return el("div", { clase: "tarjeta-gde" },
    el("h4", { texto: titulo }),
    referencia ? el("div", { clase: "referencia-gde" }, el("span", { clase: "mono", texto: referencia }),
      el("button", { type: "button", clase: "secundario", texto: "Copiar", "aria-label": "Copiar la referencia " + referencia,
        onclick: () => copiarTexto(referencia) })) : null,
    campo);
}

// 7. Carga en GDE: cada documento con su referencia (Copiar) y su N° GDE al lado; se guarda todo junto.
async function pintarPasoGde() {
  const contenedor = document.getElementById("asistente-paso-11");
  cargando(contenedor);
  const textos = await textosTramite();
  if (!textos) { vaciar(contenedor); return; }
  const exp = expEstado.exp;
  const gde = exp.datos.gde || {};
  const referencias = Object.fromEntries((textos.referencias || []).map((x) => [x.clave, x.referencia]));
  const tramite = exp.datos.tramite || {};
  const remitos = exp.datos.remitos.filter((x) => !x.es_equipo_comodato);
  const tarjetas = [
    tarjetaGde("Factura", referencias.factura, entradaGde("gde-factura", "N° GDE", gde.factura)),
    tarjetaGde("Carga en SII", referencias.sii, entradaGde("gde-sii", "N° GDE", gde.sii)),
    tarjetaGde("PDF de la OC", null, entradaGde("gde-oc_pdf", "N° GDE (vacío = el de la OC)", gde.oc_pdf)),
    tarjetaGde(remitos.length > 1 ? "Remitos (todos en un solo RM)" : "Remito", referencias.remitos,
      entradaGde("gde-remitos", "N° GDE (RM)" + (remitos.length > 1 ? " de los " + remitos.length + " remitos" : ""),
        rmDeRemitos(gde, remitos.map((x) => x.numero)))),
  ];
  if (referencias.remito_equipo) {
    tarjetas.push(tarjetaGde("Remito del equipo en comodato", referencias.remito_equipo,
      el("div", {}, entradaGde("gde-remito_equipo", "N° GDE", gde.remito_equipo),
        campoFormulario("gde-orden", "Orden del remito del equipo en el expediente",
          entrada(gde.orden_remito_equipo ?? "", { type: "number", min: "1", inputmode: "numeric", clase: "entrada-corta" })))));
  }
  tarjetas.push(tarjetaGde("Certificado de validación", referencias.cv, el("div", {},
    estadoFirma(gde.cv, tramite.cv_en_firma),
    gde.cv ? botonDeshacerFirma("cv_sin_firma", "del certificado de validación", gde.cv) : el("div", { clase: "acciones" }, tramite.cv_en_firma
      ? el("button", { type: "button", clase: "secundario", texto: "Quitar «en proceso de firma»",
        onclick: () => tramitar("cv_en_firma", { hecho: false }, "Marca quitada.") })
      : el("button", { type: "button", clase: "secundario", texto: "Marcar en proceso de firma",
        onclick: () => tramitar("cv_en_firma", { hecho: true }, "Certificado en proceso de firma.") })),
    entradaGde("gde-cv", "N° GDE del certificado firmado", gde.cv))));
  tarjetas.push(tarjetaGde(referencias.vale_hoja && referencias.vale_hoja.includes("VALE") ? "Vale de entrada" : "Hoja de entrada",
    referencias.vale_hoja, entradaGde("gde-vale_hoja", "N° GDE", gde.vale_hoja)));
  if (textos.constancia_comodato) {
    tarjetas.push(tarjetaGde("Constancia de recepción de comodato", textos.constancia_comodato.referencia,
      el("div", {}, bloqueTexto("Constancia de recepción de comodato", textos.constancia_comodato.cuerpo, true),
        entradaGde("gde-constancia", "N° GDE", gde.constancia))));
  }
  const aclaraciones = editorAclaraciones("gde-aclaracion", gde.aclaraciones);
  tarjetas.push(tarjetaGde("Aclaraciones", null, aclaraciones.nodo));
  tarjetas.push(tarjetaAutorizacion(textos, exp));
  const guardar = (e) => {
    e.preventDefault();
    const nuevo = {};
    nuevo.aclaraciones = aclaraciones.leer();
    for (const clave of ["factura", "sii", "oc_pdf", "remito_equipo", "cv", "vale_hoja", "constancia", "autorizacion"]) {
      const campo = document.getElementById("gde-" + clave);
      if (campo) nuevo[clave] = campo.value.trim();
    }
    nuevo.remitos = remitosConRm(remitos.map((x) => x.numero), document.getElementById("gde-remitos").value.trim());
    const orden = document.getElementById("gde-orden");
    if (orden) nuevo.orden_remito_equipo = orden.value.trim() || null;
    // gde_fila: con el N° de la autorización firmada (y el EX cargado) el expediente queda «Firmado».
    tramitar("gde_fila", { gde: nuevo }, "Números GDE guardados.");
  };
  vaciar(contenedor,
    el("h3", { texto: tituloPaso(11) }),
    el("p", { clase: "texto-suave", texto: "Copiá la referencia de cada documento al subirlo a GDE y anotá su número. "
      + "El certificado y la autorización se mandan a firmar acá. Se puede guardar a medias y seguir después "
      + "(guardá antes de marcar algo «en proceso de firma», así no se pierde lo escrito)." }),
    textos.referencias_error ? avisoFalta("Referencias: " + textos.referencias_error) : null,
    el("form", { clase: "formulario", novalidate: true, onsubmit: guardar }, ...tarjetas,
      el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar números GDE" }), botonSiguiente())));
}

// 7. Ingreso de la factura en SAP (MIRO): solapas en el orden de la transacción y, al guardar, los N° de documento.
const SOLAPAS_FACTURA_SAP = ["Datos básicos", "Pago", "Detalle", "Al guardar"];
let solapaFacturaSap = 0;
const sapPaso = { expediente: null, clave: null, textos: null };  // solapa por expediente y textos de esta versión

async function pintarPasoFacturaSap() {
  const contenedor = document.getElementById("asistente-paso-12");
  const exp = expEstado.exp;
  if (sapPaso.expediente !== exp.id) { sapPaso.expediente = exp.id; solapaFacturaSap = 0; }
  const clave = exp.id + ":" + exp.version;
  if (sapPaso.clave !== clave) {
    cargando(contenedor);
    const leidos = await textosTramite();
    if (!leidos) { vaciar(contenedor); return; }
    Object.assign(sapPaso, { clave, textos: leidos });
  }
  const textos = sapPaso.textos;
  const tramite = exp.datos.tramite || {};
  const f = textos.factura_sap;
  const partes = [el("h3", { texto: tituloPaso(12) })];
  if (!f) {
    partes.push(avisoFalta(textos.factura_sap_error));
    partes.push(marcaHecho("factura_sap", tramite.factura_sap, "Marcar factura ingresada en SAP", "Factura ingresada en SAP"));
    vaciar(contenedor, ...partes);
    return;
  }
  const factura = (((exp.datos.factura || {}).numero) || exp.factura || "").replace(/[\s-]/g, "").toUpperCase();
  if (tramite.factura_sap) {
    partes.push(el("div", { clase: "acciones" },
      el("span", { clase: "pastilla pastilla-exito", texto: "Factura ingresada en SAP el " + fechaCorta(tramite.factura_sap)
        + (documentosSap(tramite) ? " · " + documentosSap(tramite) : "") }),
      el("button", { type: "button", clase: "secundario", texto: "Desmarcar",
        onclick: () => tramitar("factura_sap", { hecho: false }, "Marca quitada.") }), botonSiguiente()));
  }
  const ir = (i) => { solapaFacturaSap = i; pintarPasoFacturaSap(); };
  partes.push(el("div", { clase: "solapas solapas-sap", role: "tablist", "aria-label": "Ingreso de la factura en SAP" },
    ...SOLAPAS_FACTURA_SAP.map((t, i) => el("button", { type: "button", role: "tab", texto: (i + 1) + ". " + t,
      "aria-selected": solapaFacturaSap === i ? "true" : "false", onclick: () => ir(i) }))));
  const panel = [el("p", { clase: "resumen-sap" },
    el("span", { texto: "Proveedor " }), el("b", { texto: exp.razon_social || "—" }),
    el("span", { texto: " · N° " }), el("b", { texto: exp.sap || "—" }),
    el("span", { texto: " · FC " }), el("b", { texto: factura || "—" }))];
  const siguiente = el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario",
    texto: "Siguiente solapa ›", onclick: () => ir(solapaFacturaSap + 1) }));
  if (solapaFacturaSap === 0) {
    if (f.aviso_largo) panel.push(avisoFalta(f.aviso_largo));
    if (f.falta_fecha_sii) panel.push(avisoFalta(f.falta_fecha_sii));
    panel.push(tablaSap([["Fecha factura", f.fecha_documento], ["Referencia (N° FC)", factura],
      ["Fecha contab.", f.fecha_contabilizacion], ["Importe", importeSap((exp.datos.factura || {}).centavos)],
      ["Texto (" + f.largo_texto + " caracteres)", f.texto], "Referencia a pedido", ["Pedido (OC)", exp.oc || ""]]), siguiente);
  } else if (solapaFacturaSap === 1) {
    panel.push(tablaSap([["Cond. pago", "NT60"], ["Vía pago", "5"], ["Bloq. pago", "2"]]), siguiente);
  } else if (solapaFacturaSap === 2) {
    panel.push(tablaSap([["Clase doc.", f.clase], ["División", "9900"], ["Asignación", f.asignacion],
      ["Texto cabecera", f.txt_cabecera_ingreso], ["Núm Exp GDE", exPlanilla(f.expediente)]]), siguiente);
  } else {
    const compras = entrada(tramite.factura_sap_doc || "", { id: "fsap-paso", clase: "mono", inputmode: "numeric", autocomplete: "off" });
    const contable = entrada(tramite.factura_sap_doc_contable || "", { id: "fsapc-paso", clase: "mono", inputmode: "numeric", autocomplete: "off" });
    panel.push(el("form", { clase: "formulario", novalidate: true, onsubmit: (e) => {
      e.preventDefault();
      tramitar("factura_doc", { documento: compras.value.trim(), documento_contable: contable.value.trim() },
        "Factura ingresada en SAP: documentos guardados.");
    } },
    el("p", { texto: "Al guardar la factura en SAP, cargá los números que da SAP:" }),
    el("div", { clase: "campos-sap" },
      campoFormulario("fsap-paso", "N° doc. compras", compras),
      campoFormulario("fsapc-paso", "N° doc. contable (opcional)", contable, "Se puede cargar después.")),
    tablaSap(["Después, en «Texto cabecera» (en lugar de los ceros)", ["Texto cabecera", f.txt_cabecera]]),
    el("div", { clase: "acciones" }, el("button", { type: "submit",
      texto: tramite.factura_sap ? "Guardar los números" : "Guardar: factura ingresada en SAP" }))));
  }
  partes.push(el("div", { clase: "panel panel-sap", role: "tabpanel" }, ...panel));
  vaciar(contenedor, ...partes);
}

/** Filas `[rótulo, valor]` para copiar a SAP; un texto suelto es un subtítulo. */
function tablaSap(filas) {
  return el("table", { clase: "tabla-sap" }, el("tbody", {}, ...filas.map((x) => typeof x === "string"
    ? el("tr", {}, el("td", { colspan: "3", clase: "subtitulo-sap", texto: x }))
    : el("tr", {}, el("th", { scope: "row", texto: x[0] }), el("td", { clase: "mono", texto: x[1] || "—" }),
      el("td", {}, el("button", { type: "button", clase: "secundario boton-copiar-sap", texto: "Copiar",
        "aria-label": "Copiar " + x[0], disabled: !x[1], onclick: () => copiarTexto(x[1]) }))))));
}

/** Botón para corregir un N° GDE cargado por error: lo quita (con confirmación) y vuelve a «en proceso de firma». */
function botonDeshacerFirma(accion, delDocumento, numero) {
  return el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Volver a «en proceso de firma»",
    onclick: () => {
      if (!window.confirm("¿Quitar el N° " + numero + " " + delDocumento + "? Vuelve a quedar «en proceso de firma».")) return;
      tramitar(accion, {}, "Se quitó el N° " + delDocumento + ": quedó «en proceso de firma».");
    } }));
}

/** Autorización de pago (al final de la carga en GDE): descarga, textos, en firma (~1 día) y N° GDE de la firmada. */
function tarjetaAutorizacion(textos, exp) {
  const gde = exp.datos.gde || {};
  const partes = [];
  if (!gde.expediente) partes.push(avisoFalta("Para la autorización hace falta el N° de expediente (paso 6, caratulación)."));
  if (textos.autorizacion) {
    partes.push(el("div", { clase: "acciones" },
      el("a", { clase: "boton secundario", href: "/api/expedientes/" + exp.id + "/autorizacion.docx", download: "",
        texto: "Descargar autorización (.docx)" })),
    bloqueTexto("Autorización de pago", textos.autorizacion.cuerpo, true));
  } else {
    partes.push(avisoFalta("Autorización: " + textos.autorizacion_error));
  }
  const enFirma = exp.estado === "EN_FIRMA" ? (exp.datos.historial || []).slice().reverse()
    .find((h) => h.estado === "EN_FIRMA") : null;
  partes.push(estadoFirma(gde.autorizacion, enFirma ? enFirma.fecha.slice(0, 10) : null));
  if (gde.autorizacion && exp.estado !== "COMPLETO") {
    partes.push(botonDeshacerFirma("autorizacion_sin_firma", "de la autorización de pago", gde.autorizacion));
  }
  if (exp.estado === "CONTROLADO" && !gde.autorizacion) {
    partes.push(el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Marcar en proceso de firma",
      onclick: () => tramitar("autorizacion_en_firma", {}, "Autorización en proceso de firma.") })));
  }
  partes.push(entradaGde("gde-autorizacion", "N° GDE de la autorización firmada", gde.autorizacion));
  return tarjetaGde("Autorización de pago", textos.autorizacion ? textos.autorizacion.referencia : null, el("div", {}, ...partes));
}

// 10. Cierre: constancia de contabilización al expediente y pase al buzón de Contable (queda COMPLETO).
async function pintarPasoCierre() {
  const contenedor = document.getElementById("asistente-paso-14");
  cargando(contenedor);
  const textos = await textosTramite();
  if (!textos) { vaciar(contenedor); return; }
  const exp = expEstado.exp;
  const gde = exp.datos.gde || {};
  const tramite = exp.datos.tramite || {};
  const constancia = (textos.referencias || []).find((x) => x.clave === "constancia");
  const partes = [el("h3", { texto: tituloPaso(14) }),
    el("p", {}, "Estado: ", el("span", { clase: "pastilla pastilla-" + (TONO_ESTADO[exp.estado] || "neutra"),
      texto: ESTADOS_TEXTO[exp.estado] || exp.estado }))];
  if (exp.estado === "COMPLETO" || tramite.pase && exp.estado !== "FIRMADO") {
    partes.push(el("div", { clase: "mensaje mensaje-exito" }, el("p", { texto: "Pase al buzón de Contable dado el "
      + fechaCorta(tramite.pase) + "." + (exp.estado === "COMPLETO" ? " Va en la próxima entrega (pantalla Entregas)." : "") })));
  }
  if (constancia) partes.push(bloqueTexto("Referencia de la constancia de contabilización", constancia.referencia, false));
  const puedePase = exp.estado === "FIRMADO";
  const valorConstancia = () => document.getElementById("tr-contabilizacion").value.trim();
  partes.push(el("form", { clase: "formulario panel", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    tramitar("gde_fila", { gde: { contabilizacion: valorConstancia() } }, "N° de la constancia de contabilización guardado.");
  } },
    entradaGde("tr-contabilizacion", "N° GDE de la constancia de contabilización", gde.contabilizacion),
    el("div", { clase: "acciones" },
      el("button", { type: "submit", clase: puedePase ? "secundario" : null, texto: "Guardar N° de la constancia" }),
      puedePase ? el("button", { type: "button", texto: "Guardar y dar el pase al buzón de Contable",
        onclick: () => tramitar("pase", { gde: valorConstancia() }, "Pase dado: el expediente quedó «Completo».") }) : null)));
  if (!puedePase && !tramite.pase && !["ENVIADO", "CONTABILIZADO", "CERRADO", "ANULADO"].includes(exp.estado)) {
    partes.push(avisoFalta("El pase se da con la autorización de pago firmada (en «Carga en GDE») y todos los IF cargados."));
  }
  partes.push(...partesEstado(exp, true));
  vaciar(contenedor, ...partes);
}

// Paso 7: estado.

const TRANSICIONES_COMUN = {
  BORRADOR: ["CONTROLADO"], CONTROLADO: ["EN_FIRMA", "BORRADOR"], EN_FIRMA: ["FIRMADO", "CONTROLADO"],
  FIRMADO: ["COMPLETO"], COMPLETO: ["FIRMADO"], ENVIADO: ["CONTABILIZADO"], CONTABILIZADO: ["CERRADO"],
};
const ESTADOS_FINALES = ["CERRADO", "ANULADO", "FINALIZADO"];

function pintarPaso7() {
  const exp = expEstado.exp;
  vaciar(document.getElementById("asistente-paso-7"), el("h3", { texto: "7. Estado" }),
    el("p", { texto: "Estado actual: " + (ESTADOS_TEXTO[exp.estado] || exp.estado) }), ...partesEstado(exp, false));
}

const ACCIONES_HISTORIAL = {
  CV_EN_FIRMA: "Certificado en firma", CV_FIRMADO: "Certificado firmado", CV_SIN_FIRMA: "Certificado: N° quitado",
  AUTORIZACION_SIN_FIRMA: "Autorización: N° quitado", GDE_FILA: "Números GDE", INGRESO_SAP: "Ingreso en SAP",
  CARATULAR: "Caratulación (EX)", GDE: "Números GDE", FACTURA_SAP: "Factura en SAP",
  AUTORIZACION_EN_FIRMA: "Autorización en firma", AUTORIZACION_FIRMADA: "Autorización firmada",
  PASE: "Pase al buzón de Contable",
};

/** Pendiente / reanudar, cambios de estado (solo en el asistente clásico) e historial. */
function partesEstado(exp, tramite) {
  const partes = [];
  if (exp.estado === "PENDIENTE") {
    partes.push(el("div", { clase: "mensaje mensaje-aviso" },
      el("p", {}, "Pendiente: " + exp.motivo_pendiente + " · seguimiento " + (exp.fecha_seguimiento || "") + " ",
        el("button", { type: "button", clase: "enlace", texto: "Ver en Anotaciones", onclick: () => mostrarSolapa("anotaciones") }))));
  } else if (!ESTADOS_FINALES.includes(exp.estado)) {
    // los destinos los da el servidor según el tipo (ENVIADO solo por entrega)
    const destinos = (exp.destinos || TRANSICIONES_COMUN[exp.estado] || []).filter((d) => d !== "ENVIADO");
    if (!tramite && exp.estado === "FIRMADO") {
      partes.push(el("p", { clase: "texto-suave", texto: "Para marcarlo como enviado, asignalo a una entrega." }));
    }
    // En el trámite el estado avanza solo con cada paso: no hay botones de «Pasar a…».
    if (!tramite) {
      partes.push(el("div", { clase: "acciones" }, ...destinos.map((destino) => el("button", { type: "button",
        clase: destino === "BORRADOR" || destino === "CONTROLADO" && exp.estado === "EN_FIRMA" ? "secundario" : null,
        texto: "Pasar a " + (ESTADOS_TEXTO[destino] || destino), onclick: () => cambiarEstado(destino) }))));
    }
  }
  const historial = (exp.datos.historial || []).slice().reverse();
  partes.push(el("h4", { texto: "Historial" }));
  partes.push(tabla(["Fecha", "Usuario", "Acción", "Estado"],
    historial.map((h) => [formatoFechaHora(h.fecha), h.usuario, (ACCIONES_HISTORIAL[h.accion] || h.accion) + (h.motivo ? " (" + h.motivo + ")" : ""),
      (h.desde ? (ESTADOS_TEXTO[h.desde] || h.desde) + " → " : "") + (ESTADOS_TEXTO[h.estado] || h.estado)])));
  return partes;
}

async function enviarEstado(ruta, cuerpo, mensaje) {
  limpiarAvisos();
  const exp = expEstado.exp;
  estado.recargar = () => abrirExpediente(exp.id, expEstado.paso);
  const actualizado = await api("POST", "/api/expedientes/" + exp.id + ruta, Object.assign({ version: exp.version }, cuerpo));
  if (!actualizado) return;
  expEstado.exp = actualizado;
  pintarEncabezadoAsistente();
  if (expEstado.solapa === "anotaciones") mostrarSolapa("anotaciones");  // «Dejar pendiente» / «Reanudar» viven ahí
  else mostrarPaso(expEstado.paso);
  mostrarAviso(mensaje, "exito");
}

function cambiarEstado(destino) {
  return enviarEstado("/estado", { estado: destino }, "Expediente en " + (ESTADOS_TEXTO[destino] || destino) + ".");
}

/** «!» rosa que late suave: hay anotaciones importantes sin resolver. */
function signoAtencion(cantidad, claseExtra) {
  const texto = cantidad === 1 ? "1 anotación importante" : cantidad + " anotaciones importantes";
  return el("span", { clase: "atencion-signo" + (claseExtra ? " " + claseExtra : ""), role: "img", "aria-label": texto, title: texto, texto: "!" });
}

/** Solapa Anotaciones: pendientes y recordatorios del expediente (las importantes marcan el expediente con «!»), y
 * «Dejar pendiente» con motivo y fecha de seguimiento. */
async function panelAnotaciones(contenedor) {
  const exp = expEstado.exp;
  cargando(contenedor);
  const lista = await api("GET", "/api/expedientes/" + exp.id + "/anotaciones");
  if (!lista) { vaciar(contenedor); return; }
  const refrescar = async (mensaje) => {
    const nuevo = await api("GET", "/api/expedientes/" + exp.id);
    if (nuevo) { expEstado.exp = nuevo; pintarEncabezadoAsistente(); }
    await panelAnotaciones(contenedor);
    if (mensaje) mostrarAviso(mensaje, "exito");
  };
  const texto = el("textarea", { id: "anot-texto", rows: "3", clase: "texto-normal", placeholder: "Algo para no olvidar: un pendiente, un dato, un reclamo…" });
  const importante = el("input", { type: "checkbox", id: "anot-importante" });
  const alta = el("form", { clase: "formulario componer-comunicacion", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    if (!texto.value.trim()) { mostrarAviso("Escribí la anotación.", "error"); texto.focus(); return; }
    if (await api("POST", "/api/expedientes/" + exp.id + "/anotaciones", { texto: texto.value.trim(), importante: importante.checked })) {
      await refrescar("Anotación guardada.");
    }
  } },
  el("div", { clase: "campo campo-ancho" }, el("label", { for: "anot-texto", texto: "Nueva anotación" }), texto),
  el("div", { clase: "acciones" },
    el("div", { clase: "campo campo-casilla" }, importante,
      el("label", { for: "anot-importante" }, "Importante ", el("span", { clase: "atencion-signo quieto", "aria-hidden": "true", texto: "!" }),
        " (marca el expediente hasta resolverla)")),
    el("button", { type: "submit", texto: "Agregar anotación" })));
  const items = lista.map((a) => itemAnotacion(a, refrescar));
  vaciar(contenedor,
    el("div", { clase: "panel" },
      el("div", { clase: "panel-titulo" }, el("h3", { texto: "Anotaciones" }),
        exp.anotaciones_importantes ? signoAtencion(exp.anotaciones_importantes) : null),
      alta,
      items.length ? el("ul", { clase: "anotaciones" }, ...items) : el("p", { clase: "texto-suave", texto: "Todavía no hay anotaciones." })),
    panelPendiente(exp));
}

function itemAnotacion(a, refrescar) {
  const zona = el("div", {});
  const guardar = async (cambios, mensaje) => {
    limpiarAvisos();
    if (await api("PUT", "/api/anotaciones/" + a.id, { version: a.version, cambios })) await refrescar(mensaje);
  };
  const resuelta = el("input", { type: "checkbox", id: "anot-res-" + a.id, checked: a.estado === "RESUELTA", disabled: a.estado === "ANULADA",
    onchange: (e) => guardar({ resuelta: e.target.checked }, e.target.checked ? "Anotación resuelta." : "Anotación reabierta.") });
  const acciones = a.estado === "ANULADA" ? [] : [
    botonLapiz("Editar la anotación", () => {
      if (zona.firstChild) { vaciar(zona); return; }
      const texto = el("textarea", { id: "anot-ed-" + a.id, rows: "3", clase: "texto-normal" }, a.texto);
      const imp = el("input", { type: "checkbox", id: "anot-ed-imp-" + a.id, checked: Boolean(a.importante) });
      zona.append(el("form", { clase: "formulario", novalidate: true, onsubmit: (e) => {
        e.preventDefault();
        if (!texto.value.trim()) { limpiarAvisos(); mostrarAviso("Escribí la anotación.", "error"); return; }
        guardar({ texto: texto.value.trim(), importante: imp.checked }, "Anotación guardada.");
      } },
      el("div", { clase: "campo campo-ancho" }, el("label", { for: "anot-ed-" + a.id, texto: "Texto" }), texto),
      el("div", { clase: "acciones" }, el("div", { clase: "campo campo-casilla" }, imp, el("label", { for: "anot-ed-imp-" + a.id, texto: "Importante" })),
        el("button", { type: "submit", texto: "Guardar" }),
        el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => vaciar(zona) }))));
    }),
    el("button", { type: "button", clase: "secundario boton-chico", texto: "Anular…", onclick: async () => {
      if (!window.confirm("¿Anular esta anotación? Queda tachada en la lista (no se borra).")) return;
      limpiarAvisos();
      if (await api("POST", "/api/anotaciones/" + a.id + "/anular", { version: a.version })) await refrescar("Anotación anulada.");
    } })];
  const meta = [formatoFechaHora(a.creado), a.usuario ? "anotó " + a.usuario : "",
    a.estado === "RESUELTA" ? "resuelta el " + fechaCorta(a.fecha_resuelta) : "", a.estado === "ANULADA" ? "anulada" : ""];
  return el("li", { clase: "anotacion" + (a.importante && a.estado === "ABIERTA" ? " importante" : "") + " anotacion-" + a.estado.toLowerCase() },
    el("div", { clase: "anotacion-cabecera" },
      el("div", { clase: "campo campo-casilla" }, resuelta, el("label", { for: "anot-res-" + a.id, clase: "texto-suave", texto: "Resuelta" })),
      a.importante && a.estado === "ABIERTA" ? signoAtencion(1) : null,
      el("span", { clase: "comunicacion-acciones" }, ...acciones)),
    el("p", { clase: "anotacion-texto", texto: a.texto }),
    el("p", { clase: "comunicacion-meta", texto: meta.filter(Boolean).join(" · ") }),
    zona);
}

/** «Dejar pendiente» (motivo + fecha de seguimiento) o, si ya está pendiente, «Reanudar». */
function panelPendiente(exp) {
  if (exp.estado === "PENDIENTE") {
    return el("div", { clase: "panel" }, el("h3", { texto: "Expediente pendiente" }),
      el("div", { clase: "mensaje mensaje-aviso" },
        el("p", { texto: "Motivo: " + exp.motivo_pendiente + " · seguimiento " + (exp.fecha_seguimiento ? fechaCorta(exp.fecha_seguimiento) : "") })),
      el("div", { clase: "acciones" }, el("button", { type: "button", texto: "Reanudar", onclick: reanudar })));
  }
  if (ESTADOS_FINALES.includes(exp.estado)) return null;
  return el("form", { clase: "formulario panel", novalidate: true, onsubmit: marcarPendiente },
    el("h3", { texto: "Dejar pendiente" }),
    el("p", { clase: "texto-suave", texto: "El expediente queda en espera con un motivo y una fecha para retomarlo." }),
    el("div", { clase: "grilla-comunicacion" },
      campoFormulario("pend-motivo", "Motivo", entrada("")),
      campoFormulario("pend-fecha", "Fecha de seguimiento", entrada("", { type: "date" }))),
    el("div", { clase: "acciones" }, el("button", { type: "submit", clase: "secundario", texto: "Dejar pendiente" })));
}

function marcarPendiente(evento) {
  evento.preventDefault();
  const motivo = document.getElementById("pend-motivo").value.trim();
  const fecha = document.getElementById("pend-fecha").value;
  if (!motivo || !fecha) { limpiarAvisos(); mostrarAviso("Indicá el motivo y la fecha de seguimiento.", "error"); return; }
  return enviarEstado("/estado", { estado: "PENDIENTE", motivo, fecha_seguimiento: fecha }, "Expediente pendiente.");
}

function reanudar() {
  return enviarEstado("/reanudar", {}, "Expediente reanudado.");
}

function iniciarExpedientes() {
  document.getElementById("expedientes-filtros").addEventListener("submit", (e) => { e.preventDefault(); listarExpedientes(); });
  document.getElementById("expediente-nuevo").addEventListener("click", nuevoExpediente);
  document.getElementById("asistente-volver").addEventListener("click", () => {
    limpiarAvisos();
    if (esCentralizada()) { mostrarLista(); mostrarPantalla("pantalla-centralizadas", true); return; }
    mostrarLista();
  });
  document.getElementById("asistente-anular").addEventListener("click", abrirDialogoAnular);
}

// --- Calendario ---------------------------------------------------------------

const MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];

// Los estados de una celda (leyenda-calendario): clase de color + letra + nombre, para no depender solo del color.
const ESTADOS_CALENDARIO = [
  ["validado", "V", "Validado", "salió en una entrega enviada o, si es centralizada, ya se envió la nota a Central"],
  ["firmado", "F", "Firmado, falta enviar", "autorización (o CV de la centralizada) firmada; falta enviar la entrega o la nota"],
  ["en_curso", "C", "En curso", "expediente en borrador, controlado o en proceso de firma"],
  ["pendiente_motivo", "P", "Pendiente con motivo", "expediente frenado: falta documentación u otro motivo anotado"],
  ["pendiente_en_plazo", "E", "Sin empezar, en plazo", "todavía no hay expediente, pero está dentro de los días de gracia"],
  ["atrasado", "R", "Retrasado", "no hay expediente y ya pasaron los días de gracia"],
  ["sin_iniciar", "·", "Mes por venir", "el período todavía no empezó"],
  ["fuera", "-", "No corresponde", "la OC no cubre ese mes o ya está consumida"],
];
const NOMBRE_ESTADO_CAL = Object.fromEntries(ESTADOS_CALENDARIO.map(([clave, , nombre]) => [clave, nombre]));
const MARCAS_CALENDARIO = [
  ["vence_pronto", "!", "OC por vencer", "rayita naranja a la izquierda de la OC"],
];
// Vistas del calendario (como las de la lista de OC); la de la propia sigla se arma con el efector elegido.
const VISTAS_CALENDARIO = [
  ["propias", null, (f) => !f.centralizada && !f.finalizada],
  ["centralizadas", "Centralizadas vigentes", (f) => f.centralizada && !f.finalizada],
  ["finalizadas", "Finalizadas", (f) => f.finalizada],
  ["todas", "Todas", () => true],
];
// Filtros del calendario: se eligen en la ventana «Filtros» y quedan a la vista como etiquetas (se sacan con la ×).
const calEstado = { vista: "propias", filtros: null, proveedores: [], areas: [] };
const TIPOS_OC_CAL = [["", "Todos"], ["SERVICIO", "Servicio"], ["BIEN", "Bien"], ["PROVISION", "Provisión"]];

function pintarLeyendaCalendario() {
  const leyenda = document.getElementById("leyenda-calendario");
  if (leyenda.childElementCount) return;
  const item = (clase, letra, nombre, detalle) => el("li", { title: detalle },
    el("span", { clase: "celda-tablero " + clase, "aria-hidden": "true", texto: letra }), " " + nombre);
  vaciar(leyenda,
    el("ul", { clase: "leyenda-tablero", "aria-label": "Referencias" },
      ...ESTADOS_CALENDARIO.map(([clave, letra, nombre, detalle]) => item("cal-" + clave, letra, nombre, detalle)),
      ...MARCAS_CALENDARIO.map(([clave, letra, nombre, detalle]) => item("cal-marca-" + clave, letra, nombre, detalle))),
    el("p", { clase: "nota-pie", texto: "Hacé clic en un mes para abrir su expediente o empezarlo. Pasá el mouse por una referencia para ver qué significa." }));
}

function filtrosCalendarioPorDefecto() {
  const anio = new Date().getFullYear();
  return { desde: anio + "-01", hasta: anio + "-12", proveedor: "", area: "", tipo: "" };
}

function cargarCalendario() {
  if (!calEstado.filtros) calEstado.filtros = filtrosCalendarioPorDefecto();
  pintarLeyendaCalendario();
  return pedirCalendario();
}

/** «ene 2026» de un período AAAA-MM. */
function mesCorto(periodo) {
  return MESES[Number(periodo.slice(5, 7)) - 1].slice(0, 3) + " " + periodo.slice(0, 4);
}

function textoMesesCalendario(f) {
  if (f.desde.slice(5) === "01" && f.hasta.slice(5) === "12" && f.desde.slice(0, 4) === f.hasta.slice(0, 4)) return "Año " + f.desde.slice(0, 4);
  return f.desde === f.hasta ? mesCorto(f.desde) : mesCorto(f.desde) + " a " + mesCorto(f.hasta);
}

/** Fila de arriba del calendario: botón «Filtros» y una etiqueta por filtro aplicado (con × para sacarlo). */
function pintarFiltrosCalendario() {
  const f = calEstado.filtros;
  const defecto = filtrosCalendarioPorDefecto();
  const etiqueta = (rotulo, valor, quitar) => el("span", { clase: "filtro-etiqueta" },
    el("span", { clase: "filtro-rotulo", texto: rotulo + ":" }), " " + valor,
    quitar ? el("button", { type: "button", clase: "filtro-quitar", "aria-label": "Quitar el filtro " + rotulo, title: "Quitar",
      texto: "×", onclick: () => { quitar(); limpiarAvisos(); pedirCalendario(); } }) : null);
  const mesesDefecto = f.desde === defecto.desde && f.hasta === defecto.hasta;
  const etiquetas = [
    etiqueta("Meses", textoMesesCalendario(f), mesesDefecto ? null : () => { f.desde = defecto.desde; f.hasta = defecto.hasta; }),
    f.proveedor ? etiqueta("Proveedor", f.proveedor, () => { f.proveedor = ""; }) : null,
    f.area ? etiqueta("Área", f.area, () => { f.area = ""; }) : null,
    f.tipo ? etiqueta("Tipo", (TIPOS_OC_CAL.find(([v]) => v === f.tipo) || [, f.tipo])[1], () => { f.tipo = ""; }) : null,
  ].filter(Boolean);
  const cantidad = [!mesesDefecto, f.proveedor, f.area, f.tipo].filter(Boolean).length;
  vaciar(document.getElementById("calendario-filtros"),
    el("button", { type: "button", clase: "secundario boton-filtros", onclick: abrirDialogoFiltrosCalendario,
      "aria-haspopup": "dialog" }, "Filtros", cantidad ? el("span", { clase: "vista-cuenta", texto: String(cantidad) }) : null),
    ...etiquetas,
    cantidad ? el("button", { type: "button", clase: "enlace filtro-limpiar", texto: "Limpiar filtros",
      onclick: () => { calEstado.filtros = filtrosCalendarioPorDefecto(); limpiarAvisos(); pedirCalendario(); } }) : null);
}

/** Ventana «Filtrar el calendario»: meses (desde / hasta, puede cruzar el año), proveedor, área y tipo de OC. */
function abrirDialogoFiltrosCalendario() {
  const f = calEstado.filtros;
  const selectorMes = (id, periodo) => {
    const s = selector(periodo.slice(5, 7), MESES.map((m, i) => [String(i + 1).padStart(2, "0"), m.slice(0, 1).toUpperCase() + m.slice(1)]));
    s.id = id;
    return s;
  };
  const anioMes = (id, periodo) => entrada(periodo.slice(0, 4), { id, inputmode: "numeric", clase: "entrada-corta", "aria-label": "Año" });
  const parMes = (rotulo, clave) => el("div", { clase: "campo" },
    el("label", { for: "calf-" + clave + "-mes", texto: rotulo }),
    el("div", { clase: "mes-y-anio" }, selectorMes("calf-" + clave + "-mes", f[clave]), anioMes("calf-" + clave + "-anio", f[clave])));
  const poner = (desde, hasta) => {
    for (const [clave, periodo] of [["desde", desde], ["hasta", hasta]]) {
      dialogo.querySelector("#calf-" + clave + "-mes").value = periodo.slice(5, 7);
      dialogo.querySelector("#calf-" + clave + "-anio").value = periodo.slice(0, 4);
    }
  };
  const hoy = new Date();
  const actual = hoy.getFullYear() + "-" + String(hoy.getMonth() + 1).padStart(2, "0");
  const haceOnce = new Date(hoy.getFullYear(), hoy.getMonth() - 11, 1);
  const atajo = (texto, desde, hasta) => el("button", { type: "button", clase: "secundario", texto, onclick: () => poner(desde, hasta) });
  const proveedor = entrada(f.proveedor, { id: "calf-proveedor", autocomplete: "off", list: "calf-proveedores",
    placeholder: "SAP o parte de la razón social" });
  const area = selector(f.area, [["", "Todas"], ...calEstado.areas.map((a) => [a, a])]);
  area.id = "calf-area";
  const tipo = selector(f.tipo, TIPOS_OC_CAL);
  tipo.id = "calf-tipo";
  const aviso = el("p", { clase: "sesion-error", role: "alert", hidden: true });
  const dialogo = el("dialog", { clase: "dialogo dialogo-filtros", "aria-labelledby": "calf-titulo" },
    el("form", { clase: "formulario", method: "dialog", novalidate: true },
      el("div", { clase: "dialogo-encabezado" }, el("h2", { id: "calf-titulo", texto: "Filtrar el calendario" }),
        el("p", { clase: "texto-suave", texto: "Elegí lo que quieras y tocá «Aplicar filtro». Cada filtro queda como etiqueta arriba del calendario." })),
      el("fieldset", { clase: "filtro-grupo" }, el("legend", { texto: "Meses que se muestran" }),
        el("div", { clase: "fila-filtros" }, parMes("Desde", "desde"), parMes("Hasta", "hasta")),
        el("div", { clase: "acciones atajos-meses" },
          atajo("Este año", hoy.getFullYear() + "-01", hoy.getFullYear() + "-12"),
          atajo("Año anterior", (hoy.getFullYear() - 1) + "-01", (hoy.getFullYear() - 1) + "-12"),
          atajo("Últimos 12 meses", haceOnce.getFullYear() + "-" + String(haceOnce.getMonth() + 1).padStart(2, "0"), actual))),
      campoFormulario("calf-proveedor", "Proveedor", proveedor, "Por N° SAP o por la razón social (alcanza con una parte)."),
      el("datalist", { id: "calf-proveedores" }, ...calEstado.proveedores.map((p) => el("option", { value: p }))),
      campoFormulario("calf-area", "Área a cargo de la OC", area),
      campoFormulario("calf-tipo", "Tipo de OC", tipo),
      aviso,
      el("div", { clase: "dialogo-acciones" },
        el("button", { type: "submit", value: "aplicar", texto: "Aplicar filtro" }),
        el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() }))));
  dialogo.querySelector("form").addEventListener("submit", (e) => {
    const leer = (clave) => {
      const anio = dialogo.querySelector("#calf-" + clave + "-anio").value.trim();
      return /^\d{4}$/.test(anio) ? anio + "-" + dialogo.querySelector("#calf-" + clave + "-mes").value : null;
    };
    const desde = leer("desde");
    const hasta = leer("hasta");
    const error = !desde || !hasta ? "Escribí el año con 4 números." : hasta < desde ? "«Hasta» tiene que ser igual o posterior a «Desde»." : "";
    if (error) { e.preventDefault(); aviso.textContent = error; aviso.hidden = false; return; }
    Object.assign(calEstado.filtros, { desde, hasta, proveedor: proveedor.value.trim(), area: area.value, tipo: tipo.value });
    limpiarAvisos();
    pedirCalendario();
  });
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
}

async function pedirCalendario() {
  const contenedor = document.getElementById("calendario-tabla");
  cargando(contenedor);
  const f = calEstado.filtros;
  pintarFiltrosCalendario();
  const filtros = { desde: f.desde, hasta: f.hasta, efector: estado.efector === "Ambos" ? "" : estado.efector,
    proveedor: f.proveedor, area: f.area, tipo: f.tipo };
  const parametros = new URLSearchParams(Object.entries(filtros).filter(([, v]) => v));
  const datos = await api("GET", "/api/calendario?" + parametros.toString());
  if (!datos) { vaciar(contenedor); return; }
  calEstado.areas = datos.areas || [];
  if (!f.proveedor) calEstado.proveedores = [...new Set(datos.filas.map((x) => x.razon_social))].sort();
  const rango = textoMesesCalendario(f);
  if (!datos.filas.length) {
    vaciar(contenedor, el("p", { clase: "texto-suave panel", texto: "No hay OC vigentes en " + rango.toLowerCase() + " con esos filtros." }));
    return;
  }
  const corta = (iso) => (iso ? iso.slice(8, 10) + "/" + iso.slice(5, 7) : "");
  const variosAnios = datos.meses[0].slice(0, 4) !== datos.meses[datos.meses.length - 1].slice(0, 4);
  const encabezado = el("tr", {}, el("th", { scope: "col", clase: "izq", texto: "OC" }),
    ...datos.meses.map((periodo) => {
      const mes = MESES[Number(periodo.slice(5, 7)) - 1];
      return el("th", { scope: "col", clase: "cal-mes", title: mes + " " + periodo.slice(0, 4) },
        mes.slice(0, 1).toUpperCase() + mes.slice(1, 3),
        variosAnios ? el("span", { clase: "cal-mes-anio", texto: periodo.slice(2, 4) }) : null);
    }));
  const filas = datos.filas.map((fila) => el("tr", { clase: fila.vence_pronto ? "cal-vence_pronto" : null },
    el("th", { scope: "row", clase: "izq cal-oc", title: fila.razon_social + (fila.objeto ? " — " + fila.objeto : "") },
      el("button", { type: "button", clase: "enlace", texto: "OC " + fila.oc, onclick: () => irAOC(fila.oc) }),
      el("span", { clase: "sec", texto: " · " + fila.razon_social }),
      fila.vence_pronto ? el("span", { clase: "pastilla pastilla-aviso cal-aviso-vence", texto: "! vence " + corta(fila.vig_hasta) }) : null,
      fila.centralizada ? el("span", { clase: "pastilla pastilla-violeta", texto: "Centralizada" }) : null,
      fila.cerrada ? el("span", { clase: "pastilla pastilla-exito", texto: "Cerrada · consumida" }) : null,
      fila.area && !f.area ? el("span", { clase: "pastilla pastilla-neutra", texto: fila.area }) : null),
    ...fila.celdas.map((celda) => celdaCalendario(fila, celda))));
  const vistas = VISTAS_CALENDARIO.map(([clave, titulo, filtro]) => [clave,
    titulo || (estado.efector === "Ambos" ? "Propias vigentes" : estado.efector + " vigentes"), datos.filas.filter(filtro).length]);
  const vista = VISTAS_CALENDARIO.find(([clave]) => clave === calEstado.vista) || VISTAS_CALENDARIO[0];
  const visibles = datos.filas.filter(vista[2]);
  const filasVisibles = filas.filter((_, i) => vista[2](datos.filas[i]));
  vaciar(contenedor,
    barraLista(vistas, vista[0], (clave) => { calEstado.vista = clave; pedirCalendario(); },
      cuentaDe(visibles.length, "OC", "OC") + " · " + rango,
      botonesExporte("calendario", filtros, "del calendario"), "Vistas del calendario"),
    filasVisibles.length
      ? el("div", { clase: "tabla-desplazable" },
        el("table", { clase: "calendario tablero-centralizadas" }, el("thead", {}, encabezado), el("tbody", {}, ...filasVisibles)))
      : el("p", { clase: "texto-suave", texto: "No hay OC en esta vista." }));
}

function celdaCalendario(fila, celda) {
  const etiqueta = MESES[Number(celda.periodo.slice(5, 7)) - 1] + " " + celda.periodo.slice(0, 4) + ": " + NOMBRE_ESTADO_CAL[celda.estado]
    + (celda.expediente_id ? " (expediente " + celda.expediente_id + ")" : "") + " — OC " + fila.oc;
  const td = el("td", { clase: "celda-tablero cal-celda cal-" + celda.estado, "aria-label": etiqueta, title: etiqueta },
    el("span", { "aria-hidden": "true", texto: celda.letra }));
  if (celda.estado === "fuera") return td;
  td.tabIndex = 0;
  td.setAttribute("role", "button");
  const abrir = () => abrirDesdeCalendario(fila, celda);
  td.addEventListener("click", abrir);
  td.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); abrir(); } });
  return td;
}

/** Clic o Enter en una celda: abre su expediente o crea uno nuevo con la OC y el período de la celda. */
async function abrirDesdeCalendario(fila, celda) {
  limpiarAvisos();
  let id = celda.expediente_id;
  if (!id) {
    estado.recargar = pedirCalendario;
    const exp = await api("POST", "/api/expedientes", {
      tipo: "COMUN", oc: fila.oc, periodo: celda.periodo, periodo_desde: celda.desde, periodo_hasta: celda.hasta, periodo_manual: 1,
    });
    if (!exp) return;
    id = exp.id;
  }
  expEstado.exp = { id };
  expEstado.paso = celda.expediente_id ? 7 : 2;
  mostrarPantalla("pantalla-expedientes", true);
  if (!celda.expediente_id) mostrarAviso("Expediente " + id + " creado para la OC " + fila.oc + ", período " + celda.periodo + ".", "exito");
}

function iniciarCalendario() {
  // Los filtros se pintan al cargar el calendario (pintarFiltrosCalendario).
}

// --- Entregas -----------------------------------------------------------------

const entEstado = { abierta: null, solapa: "expedientes", editando: null, abiertos: new Set(), ifAbiertos: new Set(), verAnuladas: false, vista: null, buscar: "" };

function hoyIso() {
  const d = new Date();
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}

function descripcionExpediente(x) {
  return "N° " + x.id + " · OC " + (x.oc || "—") + " · " + (x.razon_social || "") + " · " + (x.periodo || "sin período")
    + (x.factura ? " · FC " + x.factura : "");
}

async function cargarEntregas() {
  const contenedor = document.getElementById("entregas-contenido");
  const detalle = document.getElementById("entrega-detalle");
  estado.recargar = cargarEntregas;
  document.getElementById("entrega-nueva").onclick = abrirDialogoNuevaEntrega;
  if (entEstado.abierta) { contenedor.hidden = true; await abrirEntrega(entEstado.abierta); return; }
  modoFicha("pantalla-entregas", false);
  notarLugar();
  contenedor.hidden = false;
  vaciar(detalle);
  cargando(contenedor);
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const datos = await api("GET", "/api/entregas?" + parametros.toString());
  if (!datos) { vaciar(contenedor); return; }
  const listos = datos.firmados_sin_entrega.length;
  const anuladas = datos.entregas.filter((e) => e.anulada).length;
  const buscar = entrada(entEstado.buscar || "", { id: "entregas-buscar", type: "search", placeholder: "N° o nombre", autocomplete: "off" });
  const filtros = el("form", { clase: "panel filtros-lista", novalidate: true,
    onsubmit: (e) => { e.preventDefault(); entEstado.buscar = buscar.value.trim(); cargarEntregas(); } },
    el("div", { clase: "campo campo-buscar" }, el("label", { for: "entregas-buscar", texto: "Buscar" }), buscar),
    anuladas ? el("div", { clase: "campo campo-casilla" },
      el("input", { type: "checkbox", id: "entregas-ver-anuladas", checked: entEstado.verAnuladas,
        onchange: (e) => { entEstado.verAnuladas = e.target.checked; cargarEntregas(); } }),
      el("label", { for: "entregas-ver-anuladas", texto: "Ver anuladas (" + anuladas + ")" })) : null,
    el("button", { type: "submit", texto: "Buscar" }));
  const buscado = normalizarBusqueda(entEstado.buscar);
  const base = datos.entregas.filter((e) => (entEstado.verAnuladas || !e.anulada)
    && (!buscado || normalizarBusqueda(e.numero + " " + (e.nombre || "") + " " + e.efector).includes(buscado)));
  const vistas = [["abiertas", "Abiertas", (e) => e.estado !== "ENVIADA" && !e.anulada], ["enviadas", "Enviadas", (e) => e.estado === "ENVIADA"],
    ["todas", "Todas", () => true]];
  // Si no se eligió una vista, se abre en «Abiertas» cuando hay alguna; si no, en «Todas».
  const elegida = entEstado.vista || (base.some(vistas[0][2]) ? "abiertas" : "todas");
  const vista = vistas.find(([clave]) => clave === elegida) || vistas[2];
  const visibles = base.filter(vista[2]);
  const cuenta = cuentaDe(visibles.length, "entrega", "entregas") + " · " + (listos
    ? cuentaDe(listos, "expediente listo", "expedientes listos") + " para agregar"
    : "ningún expediente listo para agregar (hace falta remito, factura y el EX)");
  const filas = visibles.map((e) => {
    const abrir = () => abrirEntrega(e.id);
    return filaLista(abrir,
      el("td", { clase: "col-numero" }, el("button", { type: "button", clase: "enlace", texto: String(e.numero),
        "aria-label": "Abrir la entrega " + e.efector + " " + e.numero, onclick: (ev) => { ev.stopPropagation(); abrir(); } })),
      el("td", { clase: "izq", texto: e.nombre || "—" }),
      el("td", { texto: e.efector }),
      el("td", { clase: "numero", texto: String(e.expedientes) }),
      el("td", { texto: e.fecha_envio ? fechaCorta(e.fecha_envio) : "—" }),
      el("td", {}, pastillaEntrega(e)));
  });
  vaciar(contenedor, filtros,
    barraLista(vistas.map(([clave, texto, f]) => [clave, texto, base.filter(f).length]), vista[0],
      (clave) => { entEstado.vista = clave; cargarEntregas(); }, cuenta, null, "Vistas de entregas"),
    visibles.length ? tablaLista([["N°", "col-numero"], ["Nombre", "izq"], ["Efector"], ["Expedientes"], ["Fecha de envío"], ["Estado"]], filas)
      : el("p", { clase: "texto-suave", texto: datos.entregas.length ? "No hay entregas en esta vista." : "Todavía no hay entregas." }));
}

/** «+ Nueva entrega»: efector y nombre (opcional) en una ventana. */
function abrirDialogoNuevaEntrega() {
  const anterior = document.getElementById("dialogo-nueva-entrega");
  if (anterior) anterior.remove();
  const efectorInicial = estado.efector === "Ambos" ? "HBI" : estado.efector;
  const dialogo = el("dialog", { id: "dialogo-nueva-entrega", clase: "dialogo dialogo-mediano", "aria-labelledby": "nueva-entrega-titulo" },
    el("form", { clase: "formulario", novalidate: true, onsubmit: async (e) => { if (await crearEntrega(e)) dialogo.close(); else avisoEnDialogo(dialogo, ultimoError()); } },
      el("div", { clase: "dialogo-encabezado" }, el("h2", { id: "nueva-entrega-titulo", texto: "Nueva entrega" }),
        el("p", { clase: "texto-suave", texto: "Después le agregás los expedientes listos desde la entrega." })),
      campoFormulario("entrega-efector", "Efector", selector(efectorInicial, [["HBI", "HBI"], ["CASPH", "CASPH"]])),
      campoFormulario("entrega-nombre", "Nombre (opcional)", entrada("", { autocomplete: "off", placeholder: "Por ejemplo: diciembre" })),
      el("div", { clase: "acciones dialogo-acciones" }, el("button", { type: "submit", texto: "Crear entrega" }),
        el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() }))));
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
  document.getElementById("entrega-nombre").focus();
}

function pastillaEntrega(e) {
  if (e.anulada) return el("span", { clase: "pastilla pastilla-error", texto: "Anulada" });
  return e.estado === "ENVIADA" ? el("span", { clase: "pastilla pastilla-exito", texto: "Enviada" })
    : el("span", { clase: "pastilla pastilla-info", texto: "Abierta" });
}

async function crearEntrega(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const entrega = await api("POST", "/api/entregas", {
    efector: document.getElementById("entrega-efector").value, nombre: document.getElementById("entrega-nombre").value.trim(),
  });
  if (!entrega) return false;
  mostrarAviso("Entrega " + entrega.efector + " " + entrega.numero + " creada.", "exito");
  abrirEntrega(entrega.id);
  return true;
}

function volverAEntregas() {
  limpiarAvisos();
  Object.assign(entEstado, { abierta: null, editando: null, abiertos: new Set() });
  cargarEntregas();
}

/** Número GDE completo para la tabla, que se corta en dos renglones antes de «-INSSJP» para no ensanchar tanto. */
function ifCorto(numero) {
  if (!numero) return el("span", { clase: "texto-suave", texto: "—" });
  const corte = numero.indexOf("-INSSJP");
  if (corte < 0) return el("span", { clase: "mono numero-gde", texto: numero });
  return el("span", { clase: "mono numero-gde", title: numero },
    el("span", { texto: numero.slice(0, corte) }), el("span", { clase: "numero-gde-cola", texto: numero.slice(corte) }));
}

/** CV y autorización: el número si está firmado; si no, la etiqueta «A la firma» (enviado a firmar) o «—». */
function celdaFirma(numero, aLaFirma) {
  if (numero) return ifCorto(numero);
  return aLaFirma ? el("span", { clase: "pastilla pastilla-violeta", texto: "A la firma" }) : ifCorto("");
}

const COLUMNAS_IF = [["oc_pdf", "IF OC"], ["factura", "IF factura"], ["sii", "IF SII"], ["remitos", "RM remitos"], ["cv", "IF CV"], ["vale_hoja", "IF vale / hoja"],
  ["autorizacion", "IF autoriz."], ["contabilizacion", "IF contab."], ["aclaraciones", "Aclar."]];
const NOMBRES_IF = { factura: "factura", sii: "carga en SII", remitos: "remitos", remito_equipo: "remito del equipo",
  cv: "certificado de validación", vale_hoja: "vale / hoja de entrada", autorizacion: "autorización de pago",
  contabilizacion: "constancia de contabilización" };

/** La entrega como pantalla de tramitación: solapas «Expedientes» (IF por fila y pase) y «Factura (SAP)». */
async function abrirEntrega(id) {
  const contenedor = document.getElementById("entregas-contenido");
  const detalle = document.getElementById("entrega-detalle");
  if (entEstado.abierta !== id) Object.assign(entEstado, { editando: null, abiertos: new Set(), ifAbiertos: new Set() });
  entEstado.abierta = id;
  notarLugar();
  modoFicha("pantalla-entregas", true);
  estado.recargar = () => abrirEntrega(id);
  const entrega = await api("GET", "/api/entregas/" + id + "/tramitacion");
  if (!entrega) { entEstado.abierta = null; modoFicha("pantalla-entregas", false); contenedor.hidden = false; return; }
  contenedor.hidden = true;
  const lista = await api("GET", "/api/entregas?efector=" + encodeURIComponent(entrega.efector));
  const candidatos = lista ? lista.firmados_sin_entrega : [];
  const abierta = entrega.estado === "ABIERTA" && !entrega.anulada;
  const total = entrega.expedientes.reduce((t, x) => t + (x.importe_centavos || 0), 0);
  const conPase = entrega.expedientes.filter((x) => (x.tramite || {}).pase).length;
  const partes = [
    el("div", { clase: "acciones" }, el("button", { type: "button", clase: "secundario", texto: "Volver a entregas", onclick: volverAEntregas })),
    el("div", { clase: "panel cabecera-entrega" },
      el("h2", { texto: "Entrega " + entrega.efector + " " + entrega.numero + " — " + entrega.nombre }),
      el("p", {}, pastillaEntrega(entrega), " " + entrega.expedientes.length + (entrega.expedientes.length === 1 ? " factura" : " facturas")
        + " · total " + formatoPesos(total) + " · con pase " + conPase + " de " + entrega.expedientes.length
        + (entrega.fecha_envio ? " · enviada el " + fechaCorta(entrega.fecha_envio) : "")),
      entrega.anulada ? el("p", { clase: "texto-suave", texto: entrega.observaciones }) : null,
      el("div", { clase: "acciones" },
        entrega.expedientes.length ? el("a", { clase: "boton", href: "/api/exportes/entrega.xlsx?id=" + entrega.id, download: "",
          texto: "Descargar Excel (IF y datos para SAP)" }) : null,
        entrega.expedientes.length ? el("button", { type: "button", clase: "boton-sutil", texto: "Elegir columnas…",
          onclick: () => abrirDialogoLayoutEntrega(entrega) }) : null,
        abierta && !entrega.expedientes.length ? el("button", { type: "button", clase: "secundario boton-peligro", texto: "Anular entrega",
          onclick: () => anularEntrega(entrega) }) : null,
        puedeDeshacerEnvio(entrega)
          ? el("button", { type: "button", clase: "boton-sutil boton-sutil-peligro", texto: "Deshacer envío…",
            onclick: () => abrirDialogoDeshacerEnvio(entrega) }) : null),
      entrega.expedientes.length ? botonesExporte("entrega", { id: entrega.id }, "de la entrega " + entrega.efector + " " + entrega.numero) : null),
  ];
  if (abierta && candidatos.length) partes.push(formularioAgregar(entrega, candidatos));
  if (entrega.expedientes.length) {
    const solapas = [["expedientes", "Expedientes (IF y pase)"], ["factura", "Factura (SAP)"]];
    partes.push(el("div", { clase: "solapas", role: "tablist", "aria-label": "Tramitación de la entrega" },
      ...solapas.map(([clave, texto]) => el("button", { type: "button", role: "tab", texto,
        "aria-selected": entEstado.solapa === clave ? "true" : "false",
        onclick: () => { entEstado.solapa = clave; entEstado.editando = null; abrirEntrega(id); } }))),
    el("div", { clase: "panel", role: "tabpanel" },
      entEstado.solapa === "factura" ? tablaFacturaSap(entrega, abierta) : tablaIfEntrega(entrega, abierta)));
  } else {
    partes.push(el("p", { clase: "texto-suave", texto: "La entrega no tiene expedientes." }));
  }
  if (abierta && entrega.expedientes.length) {
    const sinIf = entrega.expedientes.filter((x) => (x.faltan_if || []).length).map((x) => x.id);
    partes.push(el("form", { clase: "panel formulario filtros", novalidate: true, onsubmit: (e) => { e.preventDefault(); enviarEntrega(entrega); } },
      el("h3", { clase: "titulo-chico", texto: "Enviar la entrega" }),
      el("p", { clase: "texto-suave", texto: "Al enviarla, los expedientes sin pase quedan con el pase dado en la fecha de envío." }),
      sinIf.length ? avisoFalta("Antes de enviarla faltan N° GDE en " + (sinIf.length === 1 ? "el expediente " : "los expedientes ")
        + sinIf.join(", ") + ".") : null,
      campoFormulario("entrega-fecha", "Fecha de envío", entrada(hoyIso(), { type: "date" })),
      el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Marcar como enviada" }))));
  }
  vaciar(detalle, ...partes);
}

function formularioAgregar(entrega, candidatos) {
  const casillas = candidatos.map((x) => el("div", { clase: "campo campo-casilla" },
    el("input", { type: "checkbox", id: "asignar-" + x.id, value: String(x.id) }),
    el("label", { for: "asignar-" + x.id, texto: descripcionExpediente(x) })));
  return el("form", { clase: "panel formulario", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const ids = casillas.map((c) => c.querySelector("input")).filter((i) => i.checked).map((i) => Number(i.value));
    if (!ids.length) { limpiarAvisos(); mostrarAviso("Marcá al menos un expediente.", "error"); return; }
    cambiarEntrega(entrega, "/asignar", ids, ids.length === 1 ? "Expediente agregado." : ids.length + " expedientes agregados.");
  } },
  el("details", {}, el("summary", { texto: "Agregar expedientes (" + candidatos.length + " con remito, factura y EX)" }),
    el("fieldset", {}, el("legend", { clase: "solo-lectores", texto: "Expedientes para agregar" }), ...casillas),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Agregar a la entrega" }))));
}

/** Guarda un paso del trámite de un expediente de la entrega y vuelve a pintar la entrega. */
async function tramitarDesdeEntrega(fila, accion, valores, mensaje) {
  limpiarAvisos();
  const id = entEstado.abierta;
  estado.recargar = () => abrirEntrega(id);
  const actualizado = await api("POST", "/api/expedientes/" + fila.id + "/tramite",
    Object.assign({ version: fila.version, accion }, valores || {}));
  if (!actualizado) return false;
  entEstado.editando = null;
  await abrirEntrega(id);
  mostrarAviso(mensaje, "exito");
  return true;
}

function celdaPase(fila) {
  const dado = Boolean((fila.tramite || {}).pase);
  const faltan = (fila.faltan_if || []).map((c) => NOMBRES_IF[c] || c);
  const firmado = ["FIRMADO", "COMPLETO"].includes(fila.estado);
  const control = el("input", { type: "checkbox", id: "pase-" + fila.id, checked: dado,
    disabled: fila.estado === "ENVIADO" || (!dado && (faltan.length > 0 || !firmado)) });
  control.addEventListener("click", (e) => e.stopPropagation());
  control.addEventListener("change", () => (control.checked
    ? tramitarDesdeEntrega(fila, "pase", { gde: fila.gde.contabilizacion }, "Pase a Contable dado: expediente " + fila.id + " completo.")
    : tramitarDesdeEntrega(fila, "sin_pase", {}, "Pase quitado del expediente " + fila.id + ".")));
  const motivo = dado ? "Pase dado el " + fechaCorta(fila.tramite.pase)
    : faltan.length ? "Faltan: " + faltan.join(", ") : (!firmado ? "Falta la autorización firmada" : "Listo para el pase");
  return el("div", { clase: "celda-pase", title: motivo }, control,
    el("label", { for: "pase-" + fila.id, clase: "solo-lectores", texto: "Pase a Contable del expediente " + fila.id + ": " + motivo }),
    dado ? el("span", { clase: "texto-suave", texto: fechaCorta(fila.tramite.pase) }) : null);
}

/** IF de la entrega en acordeón: la fila resume el expediente y, al abrirla, se ven todos sus N° GDE en orden. */
function tablaIfEntrega(entrega, abierta) {
  const columnas = ["", "N°", "Proveedor", "Factura", "Importe $", "EX", "Estado", "Pase"];
  const cuerpo = el("tbody", {});
  for (const x of entrega.expedientes) {
    const editando = entEstado.editando === x.id;
    const desplegada = editando || entEstado.ifAbiertos.has(x.id);
    const alternar = () => {
      if (desplegada) { entEstado.ifAbiertos.delete(x.id); if (editando) entEstado.editando = null; } else entEstado.ifAbiertos.add(x.id);
      abrirEntrega(entEstado.abierta);
    };
    cuerpo.append(el("tr", { clase: "fila-acordeon" + (desplegada ? " desplegada" : ""), onclick: alternar },
      el("td", { clase: "celda-flecha" }, el("button", { type: "button", clase: "boton-flecha", texto: desplegada ? "⌄" : "›",
        "aria-expanded": desplegada ? "true" : "false", "aria-label": (desplegada ? "Ocultar" : "Ver") + " los N° GDE del expediente " + x.id,
        onclick: (e) => { e.stopPropagation(); alternar(); } })),
      el("td", { clase: "numero" }, el("b", { texto: String(x.id) })),
      el("td", { clase: "izq" }, x.razon_social || "", el("span", { clase: "sub-celda", texto: "SAP " + (x.sap || "—") })),
      el("td", { clase: "mono", texto: x.factura || "—" }),
      el("td", { clase: "numero", texto: x.importe_centavos == null ? "—" : formatoPesos(x.importe_centavos) }),
      el("td", {}, ifCorto((x.gde || {}).expediente)),
      el("td", {}, el("span", { clase: "pastilla pastilla-" + (TONO_ESTADO[x.estado] || "neutra"), texto: ESTADOS_TEXTO[x.estado] || x.estado })),
      el("td", {}, celdaPase(x))));
    if (desplegada) {
      cuerpo.append(el("tr", { clase: "fila-desplegada" }, el("td", { colspan: String(columnas.length) },
        editando ? editorIf(x) : detalleIf(x, entrega, abierta))));
    }
  }
  return el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-tramitacion tabla-acordeon" },
    el("thead", {}, el("tr", {}, ...columnas.map((t) => el("th", { scope: "col", clase: t === "Proveedor" ? "izq" : null, texto: t })))),
    cuerpo));
}

/** Los N° GDE del expediente en orden (tarjetas en dos renglones) y, abajo a la derecha, las acciones. */
function detalleIf(x, entrega, abierta) {
  const gde = x.gde || {};
  const rm = rmDeRemitos(gde, x.remitos);
  const remitosCompletos = x.remitos.every((n) => (gde.remitos || {})[n]);
  const tramite = x.tramite || {};
  const tarjeta = (titulo, contenido, falta) => el("div", { clase: "tarjeta-if" + (falta ? " falta" : "") },
    el("span", { clase: "tarjeta-if-titulo", texto: titulo }), contenido);
  const tarjetas = [
    tarjeta("IF OC", ifCorto(x.if_oc)),
    tarjeta("IF factura", ifCorto(gde.factura), !gde.factura),
    tarjeta("IF SII", ifCorto(gde.sii), !gde.sii),
    tarjeta("RM remitos", rm && !remitosCompletos ? el("span", { clase: "texto-suave", texto: "Falta en algún remito" }) : ifCorto(rm),
      !rm || !remitosCompletos),
    x.remito_equipo ? tarjeta("Remito del equipo", ifCorto(gde.remito_equipo), !gde.remito_equipo) : null,
    tarjeta("IF CV", celdaFirma(gde.cv, tramite.cv_en_firma), !gde.cv),
    tarjeta("IF vale / hoja", ifCorto(gde.vale_hoja), !gde.vale_hoja),
    tarjeta("IF autoriz.", celdaFirma(gde.autorizacion, x.estado === "EN_FIRMA"), !gde.autorizacion),
    tarjeta("IF contab.", ifCorto(gde.contabilizacion), !gde.contabilizacion),
    ...(gde.aclaraciones || []).map((n, i) => tarjeta("Aclaración " + (i + 1), ifCorto(n))),
  ];
  return el("div", { clase: "detalle-if" },
    el("div", { clase: "grilla-tarjetas-if" }, ...tarjetas),
    el("div", { clase: "acciones-sutiles" },
      abierta ? el("button", { type: "button", clase: "boton-sutil boton-sutil-peligro", texto: "Quitar de la entrega",
        onclick: () => cambiarEntrega(entrega, "/quitar", [x.id], "Expediente quitado.") }) : null,
      el("button", { type: "button", clase: "boton-sutil", texto: "Abrir el expediente", onclick: () => abrirExpedienteDesdeOC(x.id, null) }),
      el("button", { type: "button", clase: "boton-sutil", texto: "✎ Editar N° GDE",
        onclick: () => { entEstado.editando = x.id; abrirEntrega(entEstado.abierta); } })));
}

/** Los IF de un expediente (solo ese): se guardan juntos; con la autorización queda «Firmado». */
function editorIf(x) {
  const gde = x.gde || {};
  const id = (clave) => "eif-" + x.id + "-" + clave;
  const campos = [
    entradaGde(id("oc_pdf"), "PDF de la OC (vacío = el de la ficha de la OC)", gde.oc_pdf || ""),
    entradaGde(id("factura"), "Factura", gde.factura),
    entradaGde(id("sii"), "Carga en SII", gde.sii),
    x.remitos.length ? entradaGde(id("remitos"), "Remitos (RM" + (x.remitos.length > 1 ? ", uno para los " + x.remitos.length : "") + ")",
      rmDeRemitos(gde, x.remitos)) : null,
    x.remito_equipo ? entradaGde(id("remito_equipo"), "Remito del equipo " + x.remito_equipo, gde.remito_equipo) : null,
    entradaGde(id("cv"), "Certificado de validación", gde.cv),
    entradaGde(id("vale_hoja"), "Vale / hoja de entrada", gde.vale_hoja),
    entradaGde(id("autorizacion"), "Autorización de pago", gde.autorizacion),
    entradaGde(id("contabilizacion"), "Constancia de contabilización", gde.contabilizacion),
  ];
  const aclaraciones = editorAclaraciones(id("aclaracion"), gde.aclaraciones);
  return el("form", { clase: "formulario editor-fila", novalidate: true, onsubmit: (e) => {
    e.preventDefault();
    const valor = (clave) => (document.getElementById(id(clave)) || { value: "" }).value.trim();
    const nuevo = {};
    for (const clave of ["oc_pdf", "factura", "sii", "cv", "vale_hoja", "autorizacion", "contabilizacion"]) nuevo[clave] = valor(clave);
    if (x.remito_equipo) nuevo.remito_equipo = valor("remito_equipo");
    nuevo.remitos = remitosConRm(x.remitos, valor("remitos"));
    nuevo.aclaraciones = aclaraciones.leer();
    tramitarDesdeEntrega(x, "gde_fila", { gde: nuevo }, "IF del expediente " + x.id + " guardados.");
  } },
  el("p", { clase: "texto-suave", texto: "Expediente " + x.id + " · " + (x.razon_social || "") + " · EX " + ((x.gde || {}).expediente || "—")
    + ". Con el N° de la autorización firmada queda «Firmado»." }),
  el("div", { clase: "grilla-if" }, ...campos),
  el("h4", { texto: "Aclaraciones" }), aclaraciones.nodo,
  el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar" }),
    el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => { entEstado.editando = null; abrirEntrega(entEstado.abierta); } })));
}

function pastillaFacturaSap(tramite) {
  if (!tramite.factura_sap_doc) return el("span", { clase: "pastilla pastilla-neutra", texto: "Sin ingresar" });
  return tramite.factura_sap_estado === "DEFINITIVA" ? el("span", { clase: "pastilla pastilla-exito", texto: "Definitiva" })
    : el("span", { clase: "pastilla pastilla-aviso", texto: "Preliminar" });
}

/** Importe como se tipea en SAP: sin separador de miles y con punto decimal (9905840.00). */
function importeSap(centavos) {
  if (!Number.isInteger(centavos)) return "";
  const positivo = Math.abs(centavos);
  return (centavos < 0 ? "-" : "") + Math.floor(positivo / 100) + "." + String(positivo % 100).padStart(2, "0");
}

/** EX como va en las planillas: tres espacios entre los guiones del medio (EX-2025-113999771-   -INSSJP-GESP#INSSJP). */
function exPlanilla(numero) {
  return String(numero || "").startsWith("EX-") ? String(numero).replace(/-\s*-/, "-   -") : (numero || "");
}

/** Datos para cargar la factura en SAP, en el orden de la planilla (igual que la hoja «Factura SAP» del Excel). */
function tablaDatosSap(oc, razonSocial, sap, factura, centavos, f) {
  return tablaCopiar([
    filaCopiar("OC", oc || ""), filaCopiar("BP", "2"), filaCopiar("Vía de pago", "5"),
    filaCopiar("Proveedor", razonSocial || ""), filaCopiar("N° de proveedor", sap || ""),
    filaCopiar("Fecha doc.", f.fecha_documento), filaCopiar("N° de factura", factura),
    filaCopiar("Fecha contab.", f.fecha_contabilizacion), filaCopiar("Importe SAP", importeSap(centavos)),
    filaCopiar("Txt. datos básicos (" + f.largo_texto + " caracteres)", f.texto),
    filaCopiar("Asignación", f.asignacion),
    filaCopiar("Txt. cabecera (al ingresar)", f.txt_cabecera_ingreso),
    filaCopiar("Txt. cabecera (después, en lugar de los ceros)", f.txt_cabecera),
    filaCopiar("Tipo doc.", f.clase), filaCopiar("División", "9900"), filaCopiar("EE", exPlanilla(f.expediente))]);
}

/** «compras / contable» de la factura en SAP. */
function documentosSap(tramite) {
  return [tramite.factura_sap_doc, tramite.factura_sap_doc_contable].filter(Boolean).join(" / ");
}

function tablaFacturaSap(entrega) {
  const columnas = ["N°", "Proveedor", "Factura", "Importe $", "Documentos SAP", "Estado", ""];
  const cuerpo = el("tbody", {});
  for (const x of entrega.expedientes) {
    const tramite = x.tramite || {};
    const abierto = entEstado.abiertos.has(x.id);
    const editando = entEstado.editando === x.id;
    const alternar = () => { if (abierto) entEstado.abiertos.delete(x.id); else entEstado.abiertos.add(x.id); abrirEntrega(entEstado.abierta); };
    cuerpo.append(el("tr", {},
      el("td", { clase: "numero" }, el("button", { type: "button", clase: "boton-celda", texto: String(x.id),
        "aria-label": "Abrir el expediente " + x.id, onclick: () => abrirExpedienteDesdeOC(x.id, null) })),
      el("td", { clase: "izq", texto: x.razon_social || "" }),
      el("td", { clase: "mono sin-corte", texto: x.factura || "—" }),
      el("td", { clase: "numero sin-corte", texto: x.importe_centavos == null ? "—" : formatoPesos(x.importe_centavos) }),
      el("td", { clase: "sin-corte" }, tramite.factura_sap_doc || tramite.factura_sap_doc_contable
        ? el("div", { clase: "docs-sap" },
          el("span", {}, el("span", { clase: "texto-suave", texto: "Compras " }), el("span", { clase: "mono", texto: tramite.factura_sap_doc || "—" })),
          el("span", {}, el("span", { clase: "texto-suave", texto: "Contable " }), el("span", { clase: "mono", texto: tramite.factura_sap_doc_contable || "—" })))
        : "—"),
      el("td", {}, el("div", { clase: "estado-sap" }, pastillaFacturaSap(tramite),
        tramite.factura_sap_doc ? el("button", { type: "button", clase: "secundario boton-chico",
          texto: tramite.factura_sap_estado === "DEFINITIVA" ? "Volver a preliminar" : "Pasar a definitiva",
          onclick: () => tramitarDesdeEntrega(x, "factura_estado",
            { estado: tramite.factura_sap_estado === "DEFINITIVA" ? "PRELIMINAR" : "DEFINITIVA" }, "Estado de la factura en SAP guardado.") }) : null)),
      el("td", { clase: "sin-corte" },
        el("button", { type: "button", clase: "secundario", texto: abierto ? "Ocultar datos" : "Datos para SAP",
          "aria-expanded": abierto ? "true" : "false", onclick: alternar }),
        botonLapiz("Cargar los N° de documento SAP del expediente " + x.id, () => { entEstado.editando = editando ? null : x.id; abrirEntrega(entEstado.abierta); }))));
    if (editando) {
      const campo = entrada(tramite.factura_sap_doc || "", { id: "fsap-" + x.id, clase: "mono entrada-media", inputmode: "numeric", autocomplete: "off" });
      const contable = entrada(tramite.factura_sap_doc_contable || "", { id: "fsapc-" + x.id, clase: "mono entrada-media", inputmode: "numeric", autocomplete: "off" });
      cuerpo.append(el("tr", { clase: "fila-edicion" }, el("td", { colspan: String(columnas.length) },
        el("form", { clase: "formulario editor-fila", novalidate: true, onsubmit: (e) => {
          e.preventDefault();
          tramitarDesdeEntrega(x, "factura_doc", { documento: campo.value.trim(), documento_contable: contable.value.trim() },
            "N° de documento guardados: factura preliminar.");
        } },
        campoFormulario("fsap-" + x.id, "Doc. compras: N° de documento de la factura en SAP (expediente " + x.id + ")", campo,
          "Al guardarlo, la factura queda «Preliminar»; después se pasa a «Definitiva»."),
        campoFormulario("fsapc-" + x.id, "Doc. contable", contable, "Se puede cargar después."),
        el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar" }),
          el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => { entEstado.editando = null; abrirEntrega(entEstado.abierta); } }))))));
    }
    if (abierto) {
      const f = x.factura_sap;
      cuerpo.append(el("tr", { clase: "fila-edicion" }, el("td", { colspan: String(columnas.length) },
        f && f.falta_fecha_sii ? avisoFalta(f.falta_fecha_sii) : null, f
        // En el orden de la planilla de carga en SAP (igual que la hoja «Factura SAP» del Excel).
        ? tablaDatosSap(x.oc, x.razon_social, x.sap, x.factura || "", x.importe_centavos, f)
        : avisoFalta(x.factura_sap_error || "Faltan datos para la factura en SAP."))));
    }
  }
  return el("div", {}, el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tabla-tramitacion" },
    el("thead", {}, el("tr", {}, ...columnas.map((t) => el("th", { scope: "col", clase: t === "Proveedor" ? "izq" : null, texto: t })))),
    cuerpo)));
}

/** En el servidor, deshacer un envío es solo de administradoras; en el modo local lo frena la contraseña especial. */
function puedeDeshacerEnvio(entrega) {
  if (entrega.estado !== "ENVIADA" || entrega.anulada) return false;
  return sesionEstado.modo !== "servidor" || (sesionEstado.usuario || {}).rol === "ADMIN";
}

/** Deshacer el envío de una entrega: con motivo y la contraseña (la especial en local; la propia en el servidor). */
function abrirDialogoDeshacerEnvio(entrega) {
  const anterior = document.getElementById("dialogo-deshacer-envio");
  if (anterior) anterior.remove();
  const enServidor = sesionEstado.modo === "servidor";
  const motivo = el("textarea", { id: "deshacer-motivo", rows: "3" });
  const clave = el("input", { type: "password", id: "deshacer-clave", autocomplete: enServidor ? "current-password" : "off" });
  const confirmar = el("button", { type: "button", clase: "boton-peligro-lleno", texto: "Deshacer el envío" });
  const nombre = entrega.efector + " " + entrega.numero;
  const dialogo = el("dialog", { id: "dialogo-deshacer-envio", clase: "dialogo dialogo-mediano", "aria-labelledby": "deshacer-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "deshacer-titulo", texto: "Deshacer el envío de la entrega " + nombre }),
      el("p", { clase: "texto-suave", texto: "La entrega vuelve a «Abierta» sin fecha de envío y cada expediente vuelve al estado que "
        + "tenía antes (los pases que dio el envío se quitan). Queda registrado con el motivo." })),
    el("div", { clase: "campo campo-ancho" },
      el("label", { for: "deshacer-motivo", texto: "Motivo (obligatorio)" }), motivo),
    el("div", { clase: "campo" },
      el("label", { for: "deshacer-clave", texto: enServidor ? "Tu contraseña" : "Contraseña especial" }), clave,
      el("p", { clase: "texto-suave", texto: enServidor ? "Solo una administradora puede deshacer un envío."
        : "La que se definió en Configuración → «Contraseña especial»." })),
    el("div", { clase: "acciones dialogo-acciones" }, confirmar,
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() })));
  confirmar.addEventListener("click", async () => {
    const texto = motivo.value.trim();
    if (!texto) { avisoEnDialogo(dialogo, "Escribí el motivo."); motivo.focus(); return; }
    if (!clave.value) { avisoEnDialogo(dialogo, "Escribí la contraseña."); clave.focus(); return; }
    confirmar.disabled = true;
    estado.recargar = () => { dialogo.close(); abrirEntrega(entrega.id); };
    const hecha = await api("POST", "/api/entregas/" + entrega.id + "/deshacer-envio",
      { version: entrega.version, motivo: texto, clave: clave.value });
    clave.value = "";
    confirmar.disabled = false;
    if (!hecha) { avisoEnDialogo(dialogo, ultimoError()); return; }
    dialogo.close();
    await abrirEntrega(entrega.id);
    mostrarAviso("Envío de la entrega " + nombre + " deshecho: vuelve a estar abierta.", "exito");
  });
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
  motivo.focus();
}

/** Editor de columnas del Excel de la entrega (tipo «modificar layout» de SAP): elegir, ordenar, guardar vistas y vista previa. */
async function abrirDialogoLayoutEntrega(entrega) {
  limpiarAvisos();
  const inicial = await api("GET", "/api/entregas/" + entrega.id + "/layout");
  if (!inicial) return;
  const catalogo = inicial.catalogo;
  const titulo = Object.fromEntries(catalogo.map((c) => [c.clave, c.titulo]));
  const porDefecto = catalogo.slice(0, 11).map((c) => c.clave);
  const est = { layouts: inicial.layouts || [], seleccion: null };
  try {
    const guardada = JSON.parse(localStorage.getItem("layout-entrega") || "null");
    if (Array.isArray(guardada)) est.seleccion = guardada.filter((c) => titulo[c]);
  } catch (e) { /* sin localStorage */ }
  if (!est.seleccion || !est.seleccion.length) est.seleccion = porDefecto.slice();

  const anterior = document.getElementById("dialogo-layout-entrega");
  if (anterior) anterior.remove();
  const selectVistas = el("select", { id: "layout-vista", "aria-label": "Vista guardada" });
  const disponibles = el("div", { clase: "editor-col-cuerpo" });
  const elegidas = el("div", { clase: "editor-col-cuerpo" });
  const previa = el("div", { clase: "editor-previa" });
  const nota = el("p", { clase: "texto-suave", id: "layout-nota" });
  const bajar = el("a", { clase: "boton", download: "", texto: "Descargar Excel" });

  function pintarVistas() {
    vaciar(selectVistas, el("option", { value: "", texto: est.layouts.length ? "— Elegí una vista guardada —" : "— No hay vistas guardadas —" }),
      ...est.layouts.map((v) => el("option", { value: v.nombre, texto: v.nombre })));
  }
  function mover(i, delta) {
    const j = i + delta;
    if (j < 0 || j >= est.seleccion.length) return;
    [est.seleccion[i], est.seleccion[j]] = [est.seleccion[j], est.seleccion[i]];
    refrescar();
  }
  function pintarColumnas() {
    const puestas = est.seleccion;
    vaciar(disponibles, ...catalogo.filter((c) => !puestas.includes(c.clave)).map((c) =>
      el("div", { clase: "editor-campo" }, el("span", { clase: "editor-campo-nombre", texto: c.titulo }),
        el("button", { type: "button", clase: "boton-sutil", texto: "Agregar", "aria-label": "Agregar " + c.titulo,
          onclick: () => { est.seleccion.push(c.clave); refrescar(); } }))));
    if (!disponibles.childElementCount) vaciar(disponibles, el("p", { clase: "texto-suave", texto: "Están todas elegidas." }));
    vaciar(elegidas, ...puestas.map((clave, i) =>
      el("div", { clase: "editor-campo" }, el("span", { clase: "editor-campo-nombre", texto: (i + 1) + ". " + (titulo[clave] || clave) }),
        el("div", { clase: "acciones acciones-celda" },
          el("button", { type: "button", clase: "boton-sutil", texto: "↑", "aria-label": "Subir " + titulo[clave], disabled: i === 0, onclick: () => mover(i, -1) }),
          el("button", { type: "button", clase: "boton-sutil", texto: "↓", "aria-label": "Bajar " + titulo[clave], disabled: i === puestas.length - 1, onclick: () => mover(i, 1) }),
          el("button", { type: "button", clase: "boton-sutil boton-sutil-peligro", texto: "Quitar", "aria-label": "Quitar " + titulo[clave],
            onclick: () => { est.seleccion = est.seleccion.filter((c) => c !== clave); refrescar(); } })))));
    if (!elegidas.childElementCount) vaciar(elegidas, el("p", { clase: "texto-suave", texto: "Elegí al menos una columna." }));
  }
  async function pintarPrevia() {
    const campos = est.seleccion.join(",");
    bajar.href = "/api/exportes/entrega-campos.xlsx?id=" + entrega.id + (campos ? "&campos=" + encodeURIComponent(campos) : "");
    if (!est.seleccion.length) { vaciar(previa, el("p", { clase: "texto-suave", texto: "Sin columnas elegidas." })); return; }
    const datos = await apiSilenciosa("/api/entregas/" + entrega.id + "/layout?campos=" + encodeURIComponent(campos));
    if (!datos || !datos.vista_previa) { vaciar(previa); return; }
    const { encabezados, filas } = datos.vista_previa;
    vaciar(previa, el("table", { clase: "tabla-previa" },
      el("thead", {}, el("tr", {}, ...encabezados.map((h) => el("th", { scope: "col", texto: h })))),
      el("tbody", {}, ...(filas.length ? filas.map((f) => el("tr", {}, ...f.map((v) => el("td", { texto: v }))))
        : [el("tr", {}, el("td", { colspan: String(encabezados.length), texto: "La entrega no tiene expedientes." }))]))));
  }
  function refrescar() {
    pintarColumnas();
    try { localStorage.setItem("layout-entrega", JSON.stringify(est.seleccion)); } catch (e) { /* sin localStorage */ }
    pintarPrevia();
  }

  selectVistas.addEventListener("change", () => {
    const v = est.layouts.find((x) => x.nombre === selectVistas.value);
    if (v) { est.seleccion = v.campos.filter((c) => titulo[c]); nota.textContent = "Vista «" + v.nombre + "» cargada."; refrescar(); }
  });
  const guardarVista = el("button", { type: "button", clase: "secundario", texto: "Guardar como vista…" });
  guardarVista.addEventListener("click", async () => {
    if (!est.seleccion.length) { avisoEnDialogo(dialogo, "Elegí al menos una columna antes de guardar."); return; }
    const nombre = (window.prompt("Nombre de la vista:", selectVistas.value || "") || "").trim();
    if (!nombre) return;
    const nuevas = [...est.layouts.filter((v) => v.nombre.toLowerCase() !== nombre.toLowerCase()), { nombre, campos: est.seleccion.slice() }];
    const resp = await api("PUT", "/api/layouts/entrega", { layouts: nuevas });
    if (!resp) { avisoEnDialogo(dialogo, ultimoError()); return; }
    est.layouts = resp.layouts; pintarVistas(); selectVistas.value = nombre;
    nota.textContent = "Vista «" + nombre + "» guardada (la ven las dos PC).";
  });
  const borrarVista = el("button", { type: "button", clase: "boton-sutil boton-sutil-peligro", texto: "Borrar vista" });
  borrarVista.addEventListener("click", async () => {
    const nombre = selectVistas.value;
    if (!nombre) { avisoEnDialogo(dialogo, "Elegí primero una vista guardada."); return; }
    if (!window.confirm("¿Borrar la vista «" + nombre + "»?")) return;
    const resp = await api("PUT", "/api/layouts/entrega", { layouts: est.layouts.filter((v) => v.nombre !== nombre) });
    if (!resp) { avisoEnDialogo(dialogo, ultimoError()); return; }
    est.layouts = resp.layouts; pintarVistas(); nota.textContent = "Vista borrada.";
  });

  const dialogo = el("dialog", { id: "dialogo-layout-entrega", clase: "dialogo dialogo-ancho", "aria-labelledby": "layout-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "layout-titulo", texto: "Columnas del Excel · Entrega " + entrega.efector + " " + entrega.numero }),
      el("p", { clase: "texto-suave", texto: "Elegí qué columnas querés y en qué orden. Podés guardar la configuración como una vista "
        + "con nombre (compartida con la otra PC). El botón «Descargar Excel (IF y datos para SAP)» sigue estando para el layout completo." })),
    el("div", { clase: "editor-vistas" },
      el("label", { for: "layout-vista", texto: "Vista guardada" }), selectVistas, guardarVista, borrarVista),
    el("div", { clase: "editor-layout" },
      el("div", { clase: "editor-col" }, el("h3", { texto: "Columnas disponibles" }), disponibles),
      el("div", { clase: "editor-col" }, el("h3", { texto: "Columnas elegidas (en orden)" }), elegidas)),
    nota,
    el("h3", { texto: "Vista previa" }), previa,
    el("div", { clase: "acciones dialogo-acciones" }, bajar,
      el("button", { type: "button", clase: "secundario", texto: "Cerrar", onclick: () => dialogo.close() })));
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  pintarVistas();
  refrescar();
  dialogo.showModal();
}

async function anularEntrega(entrega) {
  limpiarAvisos();
  const motivo = window.prompt("Motivo para anular la entrega " + entrega.efector + " " + entrega.numero
    + " (no se borra: queda anulada):", "");
  if (motivo === null) return;
  if (!motivo.trim()) { mostrarAviso("Escribí el motivo de la anulación.", "error"); return; }
  estado.recargar = cargarEntregas;
  const anulada = await api("POST", "/api/entregas/" + entrega.id + "/anular", { version: entrega.version, motivo: motivo.trim() });
  if (!anulada) return;
  volverAEntregas();
  mostrarAviso("Entrega " + anulada.efector + " " + anulada.numero + " anulada.", "exito");
}

async function cambiarEntrega(entrega, accion, ids, mensaje) {
  limpiarAvisos();
  estado.recargar = () => abrirEntrega(entrega.id);
  const actualizada = await api("POST", "/api/entregas/" + entrega.id + accion, { version: entrega.version, expedientes: ids });
  if (!actualizada) return;
  await abrirEntrega(entrega.id);
  mostrarAviso(mensaje, "exito");
}

async function enviarEntrega(entrega) {
  limpiarAvisos();
  const fecha = document.getElementById("entrega-fecha").value;
  if (!fecha) { mostrarAviso("Indicá la fecha de envío.", "error"); return; }
  const sinPase = entrega.expedientes.filter((x) => !(x.tramite || {}).pase).length;
  if (!window.confirm((sinPase ? "Ojo: " + sinPase + (sinPase === 1 ? " expediente no tiene" : " expedientes no tienen") + " el pase a Contable. " : "")
    + "¿Marcar la entrega como enviada? Sus " + entrega.expedientes.length + " expedientes pasan a ENVIADO.")) return;
  estado.recargar = () => abrirEntrega(entrega.id);
  const enviada = await api("POST", "/api/entregas/" + entrega.id + "/enviar", { version: entrega.version, fecha });
  if (!enviada) return;
  await abrirEntrega(entrega.id);
  mostrarAviso("Entrega " + enviada.efector + " " + enviada.numero + " enviada el " + fechaCorta(enviada.fecha_envio) + ".", "exito");
}

// --- Pendientes (lista dentro de Expedientes) ----------------------------------

async function listarPendientes() {
  const contenedor = document.getElementById("expedientes-pendientes");
  if (!contenedor) return;
  const lista = await api("GET", "/api/pendientes");
  if (!lista) { vaciar(contenedor); return; }
  const visibles = lista.filter((p) => estado.efector === "Ambos" || p.efector === estado.efector);
  if (!visibles.length) { vaciar(contenedor); return; }
  const filas = visibles.map((p) => el("tr", { clase: p.dias_demora > 0 ? "fila-demorada" : null },
    el("td", {}, el("button", { type: "button", clase: "secundario", texto: String(p.id),
      "aria-label": "Abrir el expediente pendiente " + p.id, onclick: () => abrirExpediente(p.id, 7) })),
    el("td", { texto: p.proveedor }),
    el("td", { texto: p.oc || "—" }),
    el("td", { texto: p.periodo || "—" }),
    el("td", { texto: p.motivo }),
    el("td", { texto: p.fecha_seguimiento || "—" }),
    el("td", { clase: "numero", texto: p.dias_demora > 0 ? p.dias_demora + (p.dias_demora === 1 ? " día" : " días") : "en plazo" })));
  vaciar(contenedor, el("div", { clase: "panel" },
    el("h2", { clase: "titulo-chico", texto: "Pendientes (" + visibles.length + ")" }),
    botonesExporte("pendientes", {}, "de los pendientes"),
    el("div", { clase: "tabla-desplazable" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["N°", "Proveedor", "OC", "Período", "Motivo", "Seguimiento", "Demora"].map((t) => el("th", { scope: "col", texto: t })))),
      el("tbody", {}, ...filas)))));
}

// --- Configuración --------------------------------------------------------------

// Parámetros compartidos editables: clave de la tabla config, ruta dentro del valor y tipo de dato.
const CAMPOS_PARAMETROS = [
  { id: "par-gestor-hbi", etiqueta: "Centro gestor del HBI", clave: "efectores", ruta: ["HBI", "centros_gestores"], tipo: "lista",
    defecto: ["4500"], ayuda: "Al importar el z_compras2 entra todo lo imputado a este centro gestor, aunque el renglón tenga otro centro." },
  { id: "par-gestor-casph", etiqueta: "Centro gestor del CASPH", clave: "efectores", ruta: ["CASPH", "centros_gestores"], tipo: "lista",
    defecto: ["4900"], ayuda: "Al importar el z_compras2 entra todo lo imputado a este centro gestor, aunque el renglón tenga otro centro." },
  { id: "par-org-hbi", etiqueta: "Organización de compras propia del HBI", clave: "efectores", ruta: ["HBI", "org_compras"], tipo: "lista",
    defecto: ["1900"], ayuda: "Las OC de otra organización de compras se marcan como centralizadas." },
  { id: "par-org-casph", etiqueta: "Organización de compras propia del CASPH", clave: "efectores", ruta: ["CASPH", "org_compras"], tipo: "lista",
    defecto: ["1300"], ayuda: "Las OC de otra organización de compras se marcan como centralizadas." },
  { id: "par-centros-hbi", etiqueta: "Centros SAP del HBI (solo reportes sin la columna Centro gestor)", clave: "efectores", ruta: ["HBI", "centros"], tipo: "lista", ayuda: "Números separados por coma." },
  { id: "par-centros-casph", etiqueta: "Centros SAP del CASPH (solo reportes sin la columna Centro gestor)", clave: "efectores", ruta: ["CASPH", "centros"], tipo: "lista", ayuda: "Números separados por coma." },
  { id: "par-partidas", etiqueta: "Partidas excluidas", clave: "partidas_excluidas", ruta: [], tipo: "lista", ayuda: "Las OC con estas partidas no se importan." },
  { id: "par-excl-sap", etiqueta: "Proveedores excluidos (SAP)", clave: "exclusiones", ruta: ["sap"], tipo: "lista" },
  { id: "par-excl-oc", etiqueta: "OC excluidas", clave: "exclusiones", ruta: ["oc"], tipo: "lista" },
  { id: "par-gracia", etiqueta: "Días de gracia", clave: "dias_gracia", ruta: [], tipo: "entero", ayuda: "Días después del fin del período antes de marcarlo atrasado." },
  { id: "par-aviso-oc", etiqueta: "Aviso de OC por vencer (días)", clave: "dias_aviso_vencimiento_oc", ruta: [], tipo: "entero" },
  { id: "par-umbral", etiqueta: "Umbral de renglón por agotarse (%)", clave: "umbral_por_agotarse_pct", ruta: [], tipo: "entero" },
  { id: "par-limite-sap", etiqueta: "Límite del Texto SAP (caracteres)", clave: "limite_texto_sap", ruta: [], tipo: "entero" },
  { id: "par-email", etiqueta: "Email de la carátula", clave: "email_caratula", ruta: [], tipo: "texto" },
  { id: "par-car-codigo", etiqueta: "Caratulación: código de trámite", clave: "caratulacion", ruta: ["codigo_tramite"], tipo: "texto" },
  { id: "par-car-mail", etiqueta: "Caratulación: mail", clave: "caratulacion", ruta: ["mail"], tipo: "texto" },
  { id: "par-car-numero", etiqueta: "Caratulación: n°", clave: "caratulacion", ruta: ["numero"], tipo: "texto" },
  { id: "par-car-oficina", etiqueta: "Caratulación: oficina", clave: "caratulacion", ruta: ["oficina"], tipo: "texto" },
  { id: "par-email-eventual", etiqueta: "Email de la carátula (pago eventual)", clave: "pago_eventual", ruta: ["email_caratula"], tipo: "texto" },
];

function leerRuta(valor, ruta) {
  return ruta.reduce((actual, parte) => (actual && typeof actual === "object" ? actual[parte] : undefined), valor);
}

function escribirRuta(valor, ruta, nuevo) {
  if (!ruta.length) return nuevo;
  const copia = JSON.parse(JSON.stringify(valor ?? {}));
  let actual = copia;
  for (const parte of ruta.slice(0, -1)) {
    if (!actual[parte] || typeof actual[parte] !== "object") actual[parte] = {};
    actual = actual[parte];
  }
  actual[ruta[ruta.length - 1]] = nuevo;
  return copia;
}

function valorParaCampo(campo, valor) {
  if (campo.tipo === "lista") return (valor === undefined && campo.defecto ? campo.defecto : valor || []).join(", ");
  return valor === undefined || valor === null ? "" : String(valor);
}

function valorDelCampo(campo) {
  const texto = document.getElementById(campo.id).value.trim();
  if (campo.tipo === "lista") return { valor: texto.split(",").map((v) => v.trim()).filter((v) => v) };
  if (campo.tipo === "entero") {
    if (!/^\d+$/.test(texto)) return { error: campo.etiqueta + ": escribí un número entero." };
    return { valor: Number(texto) };
  }
  return { valor: texto };
}

const confEstado = { parametros: null, versiones: null };

async function cargarConfiguracion() {
  const contenedor = document.getElementById("configuracion-contenido");
  estado.recargar = cargarConfiguracion;
  cargando(contenedor);
  if (sesionEstado.modo === "servidor") { await cargarConfiguracionServidor(contenedor); return; }
  const [local, datos, base] = [await api("GET", "/api/config-local"), await api("GET", "/api/parametros"), await api("GET", "/api/base/estado")];
  if (!local || !datos || !base) { vaciar(contenedor); return; }
  confEstado.parametros = datos.parametros;
  confEstado.versiones = datos.versiones;
  const pc = el("form", { clase: "panel formulario", novalidate: true, onsubmit: guardarConfigLocal },
    el("h2", { clase: "titulo-chico", texto: "Esta PC" }),
    campoFormulario("conf-base", "Ubicación de la base de datos", entrada(local.guardada.base_datos || "", { autocomplete: "off" }),
      "Ruta del archivo .db (puede estar en una carpeta compartida). En uso ahora: " + local.en_uso.base_datos
      + ". El cambio rige al volver a abrir el programa."),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar ubicación" })),
    el("p", { clase: "texto-suave", texto: "Archivo de configuración: " + local.archivo }));
  const copia = el("div", { clase: "panel" },
    el("h2", { clase: "titulo-chico", texto: "Copias de seguridad y cierre" }),
    el("p", { id: "conf-ultimo-backup", texto: base.ultimo_backup ? "Última copia: " + base.ultimo_backup : "Todavía no hay copias de seguridad." }),
    el("p", { id: "conf-backup-diario", clase: "texto-suave", texto: base.ultimo_backup_diario
      ? "Copia diaria (una por día, en la carpeta «diarios»; se guardan 90 días): " + base.ultimo_backup_diario
      : "Todavía no hay copia diaria: se hace sola al abrir el programa y una vez por día mientras está abierto." }),
    el("div", { clase: "acciones" },
      el("button", { type: "button", texto: "Copia de seguridad ahora", onclick: copiaManual }),
      el("button", { type: "button", clase: "secundario", texto: "Cerrar programa", onclick: cerrarPrograma })));
  const parametros = el("form", { clase: "panel formulario", novalidate: true, onsubmit: guardarParametros },
    el("h2", { clase: "titulo-chico", texto: "Parámetros compartidos (valen para las dos PC)" }),
    ...CAMPOS_PARAMETROS.map((campo) => campoFormulario(campo.id, campo.etiqueta,
      entrada(valorParaCampo(campo, leerRuta(datos.parametros[campo.clave], campo.ruta)),
        Object.assign({ autocomplete: "off" }, campo.tipo === "entero" ? { inputmode: "numeric", clase: "entrada-corta" } : {})),
      campo.ayuda)),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar parámetros" })));
  const especial = await api("GET", "/api/clave-especial");
  vaciar(contenedor, pc, copia, panelCorreo(), panelAreas(datos.parametros, datos.versiones), parametros,
    especial ? panelClaveEspecial(especial.configurada) : null);
  pintarEstadoCorreo();
}

// --- Configuración: contraseña especial (modo local) ---------------------------------------------------------------

/** Contraseña para deshacer el envío de una entrega. Se guarda solo su resumen; para cambiarla hace falta la actual. */
function panelClaveEspecial(configurada) {
  const actual = entrada("", { id: "conf-especial-actual", type: "password", autocomplete: "off" });
  const nueva = entrada("", { id: "conf-especial-nueva", type: "password", autocomplete: "new-password" });
  const repetida = entrada("", { id: "conf-especial-repetida", type: "password", autocomplete: "new-password" });
  return el("form", { clase: "panel formulario", id: "conf-especial", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    if (nueva.value !== repetida.value) { mostrarAviso("Las contraseñas nuevas no coinciden.", "error"); return; }
    const hecho = await api("PUT", "/api/clave-especial", { actual: actual.value, nueva: nueva.value });
    actual.value = nueva.value = repetida.value = "";
    if (!hecho) return;
    await cargarConfiguracion();
    mostrarAviso("Contraseña especial guardada.", "exito");
  } },
  el("h2", { clase: "titulo-chico", texto: "Contraseña especial (deshacer el envío de una entrega)" }),
  el("p", { clase: "texto-suave", texto: configurada
    ? "Ya está definida. Para cambiarla hace falta la actual; si se olvidó, se reemplaza desde la consola de una PC con "
      + "«python app.py --clave-especial»."
    : "Todavía no está definida: hasta que la definas, nadie puede deshacer un envío. Elegí una que solo sepas vos." }),
  el("div", { clase: "grilla-dialogo" },
    configurada ? campoFormulario("conf-especial-actual", "Contraseña actual", actual) : null,
    campoFormulario("conf-especial-nueva", "Contraseña nueva", nueva, "Al menos 12 caracteres."),
    campoFormulario("conf-especial-repetida", "Repetila", repetida)),
  el("div", { clase: "acciones" }, el("button", { type: "submit", texto: configurada ? "Cambiar contraseña" : "Definir contraseña" })));
}

// --- Configuración: correo (Gmail) de esta PC ----------------------------------------------------------------

function panelCorreo() {
  return el("form", { clase: "panel formulario", id: "conf-correo", novalidate: true, onsubmit: guardarCorreo },
    el("h2", { clase: "titulo-chico", texto: "Correo para las «NOTIFICACION OC» (Gmail, esta PC)" }),
    el("p", { clase: "texto-suave", texto: "El programa lee el correo (sin borrar, mover ni marcar nada como leído), baja los PDF "
      + "de las OC que manda Compras y los deja en «OC recibidas por mail» de Órdenes de compra para confirmarlos. "
      + "La contraseña se guarda solo en esta PC, no en la base compartida." }),
    el("div", { id: "conf-correo-estado", "aria-live": "polite" }),
    el("div", { clase: "grilla-dialogo" },
      campoFormulario("conf-correo-usuario", "Cuenta de Gmail", entrada("", { type: "email", autocomplete: "off", placeholder: "nombre@gmail.com" })),
      campoFormulario("conf-correo-clave", "Contraseña de aplicación", entrada("", { type: "password", autocomplete: "new-password" }),
        "16 letras que da Google en «Contraseñas de aplicaciones» (hace falta la verificación en dos pasos). Vacía = no cambia.")),
    el("div", { clase: "grilla-dialogo" },
      campoFormulario("conf-correo-asunto", "El asunto de los mails empieza con", entrada("NOTIFICACION OC", { autocomplete: "off" }),
        "Sin importar mayúsculas, tildes, «DE» ni «N°»: «NOTIFICACIÓN DE OC N° 4500…» entra. También los reenvíos (RV:, RE:)."),
      campoFormulario("conf-correo-minutos", "Revisar cada (minutos)", entrada("15", { inputmode: "numeric", clase: "entrada-corta" }))),
    casilla("conf-correo-solo", "Revisar el correo automáticamente cada tantos minutos (mientras el programa está abierto)", true),
    el("div", { clase: "acciones" },
      el("button", { type: "submit", texto: "Guardar correo" }),
      el("button", { type: "button", clase: "secundario", texto: "Probar ahora", onclick: probarCorreo }),
      el("a", { clase: "boton-enlace", href: "https://myaccount.google.com/apppasswords", target: "_blank", rel: "noopener",
        texto: "Crear la contraseña de aplicación" })));
}

async function pintarEstadoCorreo(conf) {
  conf = conf || await api("GET", "/api/correo/estado");
  const caja = document.getElementById("conf-correo-estado");
  if (!conf || !caja) return;
  document.getElementById("conf-correo-usuario").value = conf.usuario || "";
  document.getElementById("conf-correo-asunto").value = conf.asunto || "NOTIFICACION OC";
  document.getElementById("conf-correo-minutos").value = String(conf.minutos || 15);
  document.getElementById("conf-correo-solo").checked = conf.revisar_solo !== false;
  document.getElementById("conf-correo-clave").placeholder = conf.configurado ? "Guardada (escribí otra para cambiarla)" : "";
  vaciar(caja, conf.error
    ? el("div", { clase: "mensaje mensaje-error" }, el("p", { texto: conf.error }))
    : el("p", { clase: conf.configurado ? "texto-exito" : "texto-suave", texto: conf.configurado
      ? "Configurado." + (conf.ultima_revision ? " Última revisión: " + formatoFechaHora(conf.ultima_revision) + "." : "")
        + " Los PDF se guardan en " + conf.carpeta + "."
      : "Todavía no está configurado." }));
}

async function guardarCorreo(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const valor = (id) => document.getElementById(id).value.trim();
  const conf = await api("PUT", "/api/correo/config", { usuario: valor("conf-correo-usuario"), clave_aplicacion: valor("conf-correo-clave"),
    asunto: valor("conf-correo-asunto"), minutos: valor("conf-correo-minutos"),
    revisar_solo: document.getElementById("conf-correo-solo").checked });
  if (!conf) return;
  document.getElementById("conf-correo-clave").value = "";
  pintarEstadoCorreo(conf);
  mostrarAviso(conf.configurado ? "Correo guardado. Usá «Probar ahora» para revisar que entre." : "Correo desactivado en esta PC.", "exito");
}

async function probarCorreo() {
  limpiarAvisos();
  const resultado = await api("POST", "/api/correo/revisar", {});
  pintarEstadoCorreo();
  if (!resultado) return;
  mostrarAviso("El correo funciona: " + resultado.mensajes + (resultado.mensajes === 1 ? " mail nuevo" : " mails nuevos") + " con «"
    + valorAsunto() + "», " + resultado.nuevos + (resultado.nuevos === 1 ? " OC para revisar." : " OC para revisar."), "exito");
  actualizarContadores();
}

function valorAsunto() {
  const campo = document.getElementById("conf-correo-asunto");
  return campo ? campo.value.trim() : "NOTIFICACION OC";
}

// --- Configuración: responsables de cada área (el área a cargo de la OC sale del contacto de entrega) -----------

function textoResponsables(lista) {
  return (lista || []).map((r) => [r.nombre, r.correo].filter(Boolean).join("; ")).join("\n");
}

function panelAreas(parametros, versiones) {
  const areas = parametros.areas_responsables || {};
  const bloques = Object.keys(areas).sort().map((area, k) => {
    const texto = el("textarea", { id: "conf-area-" + k, rows: "6", clase: "texto-normal", "data-area": area });
    texto.value = textoResponsables(areas[area]);
    return campoFormulario("conf-area-" + k, "Responsables de " + area, texto,
      "Uno por renglón: «Nombre Apellido; correo». Dejalo vacío para quitar el área.");
  });
  const nueva = entrada("", { id: "conf-area-nueva", autocomplete: "off", placeholder: "Por ejemplo: Farmacia" });
  const nuevaLista = el("textarea", { id: "conf-area-nueva-lista", rows: "3", clase: "texto-normal" });
  return el("form", { clase: "panel formulario", id: "conf-areas", novalidate: true, onsubmit: (e) => guardarAreas(e, versiones) },
    el("h2", { clase: "titulo-chico", texto: "Áreas a cargo de las OC (valen para las dos PC)" }),
    el("p", { clase: "texto-suave", texto: "El área de cada OC sale del «Contacto de entrega» de su PDF: si coincide el correo (o, si no, "
      + "el nombre) con un responsable de la lista, la OC es de esa área." }),
    ...bloques,
    el("div", { clase: "grilla-dialogo" },
      campoFormulario("conf-area-nueva", "Agregar un área", nueva),
      campoFormulario("conf-area-nueva-lista", "Sus responsables", nuevaLista, "Uno por renglón: «Nombre Apellido; correo».")),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar áreas" })));
}

function leerResponsables(texto) {
  const lista = [];
  for (const renglon of texto.split("\n")) {
    const partes = renglon.split(/[;,\t]/).map((x) => x.trim()).filter(Boolean);
    if (!partes.length) continue;
    const correo = partes.find((x) => x.includes("@")) || "";
    const nombre = partes.filter((x) => x !== correo).join(" ");
    lista.push({ nombre, correo: correo.toLowerCase() });
  }
  return lista;
}

async function guardarAreas(evento, versiones) {
  evento.preventDefault();
  limpiarAvisos();
  const areas = {};
  for (const texto of document.querySelectorAll("#conf-areas textarea[data-area]")) {
    const lista = leerResponsables(texto.value);
    if (lista.length) areas[texto.dataset.area] = lista;
  }
  const nueva = document.getElementById("conf-area-nueva").value.trim();
  if (nueva) {
    const lista = leerResponsables(document.getElementById("conf-area-nueva-lista").value);
    if (!lista.length) { mostrarAviso("Escribí al menos un responsable para el área " + nueva + ".", "error"); return; }
    areas[nueva] = (areas[nueva] || []).concat(lista);
  }
  const datos = await api("PUT", "/api/parametros", { clave: "areas_responsables", valor: areas,
    version: (confEstado.versiones || versiones).areas_responsables });
  if (!datos) return;
  confEstado.parametros = datos.parametros;
  confEstado.versiones = datos.versiones;
  mostrarAviso("Áreas guardadas.", "exito");
  cargarConfiguracion();
}

async function guardarConfigLocal(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const resultado = await api("PUT", "/api/config-local", { base_datos: document.getElementById("conf-base").value.trim() });
  if (resultado) mostrarAviso(resultado.mensaje, "exito");
}

async function guardarParametros(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const nuevos = {};
  for (const campo of CAMPOS_PARAMETROS) {
    const leido = valorDelCampo(campo);
    if (leido.error) { mostrarAviso(leido.error, "error"); document.getElementById(campo.id).focus(); return; }
    const base = campo.clave in nuevos ? nuevos[campo.clave] : confEstado.parametros[campo.clave];
    nuevos[campo.clave] = escribirRuta(base, campo.ruta, leido.valor);
  }
  const cambiados = Object.keys(nuevos).filter((clave) => JSON.stringify(nuevos[clave]) !== JSON.stringify(confEstado.parametros[clave]));
  if (!cambiados.length) { mostrarAviso("No hay cambios para guardar.", "aviso"); return; }
  for (const clave of cambiados) {
    if (!(clave in confEstado.versiones)) { mostrarAviso("El parámetro " + clave + " no existe en la base.", "error"); return; }
    const datos = await api("PUT", "/api/parametros", { clave, valor: nuevos[clave], version: confEstado.versiones[clave] });
    if (!datos) return;
    confEstado.parametros = datos.parametros;
    confEstado.versiones = datos.versiones;
  }
  mostrarAviso(cambiados.length === 1 ? "Parámetro guardado." : cambiados.length + " parámetros guardados.", "exito");
}

async function copiaManual() {
  limpiarAvisos();
  const datos = await api("POST", "/api/base/backup", {});
  if (!datos) return;
  document.getElementById("conf-ultimo-backup").textContent = "Última copia: " + datos.backup;
  mostrarAviso("Copia de seguridad creada: " + datos.backup + ".", "exito");
}

async function cerrarPrograma() {
  if (!window.confirm("¿Cerrar el programa? Para volver a usarlo, abrilo de nuevo con Iniciar.bat.")) return;
  limpiarAvisos();
  const datos = await api("POST", "/api/apagar", {});
  if (!datos) return;
  vaciar(document.querySelector("main"), el("section", {},
    el("h1", { texto: "Programa cerrado" }),
    el("p", { texto: "Ya podés cerrar esta pestaña. Para volver a usarlo, hacé doble clic en Iniciar.bat." })));
}

// --- Centralizadas: exportes ------------------------------------------------------

function pintarBotonesCentralizadas() {
  const periodo = document.getElementById("central-periodo").value.trim();
  vaciar(document.getElementById("centralizadas-botones"),
    botonesExporte("centralizadas", { periodo }, "de las centralizadas" + (periodo ? " de " + periodo : "")));
}

function iniciarCentralizadas() {
  const campo = document.getElementById("central-periodo");
  campo.addEventListener("input", pintarBotonesCentralizadas);
  document.getElementById("centralizadas-exporte").addEventListener("submit", (e) => e.preventDefault());
  pintarBotonesCentralizadas();
  document.getElementById("central-anio").value = String(new Date().getFullYear());
  document.getElementById("centralizadas-filtros").addEventListener("submit", (e) => { e.preventDefault(); cargarCentralizadas(); });
  document.getElementById("centralizadas-importar").addEventListener("submit", (e) => { e.preventDefault(); importarCentralizadas(false); });
  document.getElementById("central-importar-confirmar").addEventListener("click", () => importarCentralizadas(true));
}

// --- Centralizadas: tabla OC × período con CV, nota, fecha de envío y checklist ----------

const ESTADOS_TABLERO = {
  validado: ["V", "Validado (nota enviada)", "exito"], cv_firmado: ["F", "CV firmado, falta la nota", "violeta"],
  en_curso: ["C", "En curso", "info"], pendiente: ["E", "Sin empezar, en plazo", "aviso"], atrasado: ["R", "Retrasado", "error"],
  sin_iniciar: ["·", "Mes por venir", "neutra"], fuera: ["-", "No corresponde", "neutra"],
};

/** Tablero: una fila por OC centralizada y efector, un mes por columna con el estado de su validación. */
/** Expedientes comunes de OC centralizadas (creados como si fueran de pago): se listan y se pasan todos a validación. */
async function pintarComunesDeCentralizadas() {
  const contenedor = document.getElementById("centralizadas-comunes");
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const lista = await api("GET", "/api/centralizadas/comunes?" + parametros.toString());
  if (!lista || !lista.length) { vaciar(contenedor); return; }
  const convertibles = lista.filter((x) => x.convertible).length;
  vaciar(contenedor, el("div", { clase: "panel" },
    el("div", { clase: "mensaje mensaje-aviso" }, el("p", { texto: lista.length + (lista.length === 1 ? " expediente de una OC centralizada está"
      : " expedientes de OC centralizadas están") + " como expediente común (con factura, caratulación y SAP). Las centralizadas solo "
      + "llevan remitos, certificado, documentación respaldatoria y la Nota a Central." })),
    tabla(["N°", "Proveedor", "OC", "Período", "Estado", ""], lista.map((x) => [String(x.id), x.razon_social, x.oc, x.periodo || "—",
      ESTADOS_TEXTO[x.estado] || x.estado, x.convertible ? "Se pasa" : "Tiene factura o está avanzado: anulalo y creá la validación"])),
    convertibles ? el("div", { clase: "acciones" }, el("button", { type: "button",
      texto: "Pasar " + (convertibles === 1 ? "el expediente" : "los " + convertibles + " expedientes") + " a validación centralizada",
      onclick: async () => {
        if (!window.confirm("¿Pasar " + convertibles + " expediente(s) a validación centralizada? Se conservan remitos y período.")) return;
        limpiarAvisos();
        const resultado = await api("POST", "/api/centralizadas/comunes/convertir?" + parametros.toString(), {});
        if (!resultado) return;
        mostrarAviso(resultado.convertidos + (resultado.convertidos === 1 ? " expediente pasó" : " expedientes pasaron")
          + " a validación centralizada." + (resultado.sin_convertir.length ? " Quedan " + resultado.sin_convertir.length
          + " con factura: anulalos y creá la validación desde el tablero." : ""), "exito");
        cargarCentralizadas();
        actualizarContadores();
      } })) : null));
}

async function cargarCentralizadas() {
  pintarComunesDeCentralizadas();
  const destino = document.getElementById("centralizadas-tabla");
  const anio = document.getElementById("central-anio").value.trim();
  if (!/^\d{4}$/.test(anio)) { mostrarAviso("El año debe tener 4 dígitos (por ejemplo 2026).", "error"); return; }
  cargando(destino);
  const parametros = new URLSearchParams({ anio });
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const datos = await api("GET", "/api/centralizadas/tablero?" + parametros.toString());
  if (!datos) { vaciar(destino); return; }
  if (!datos.filas.length) {
    vaciar(destino, el("p", { clase: "texto-suave", texto: "No hay OC centralizadas con vigencia en " + datos.anio
      + ". Una OC es centralizada si lo dice su PDF («UOC: Nivel Central») o si la marcás al editarla." }));
    return;
  }
  const meses = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"];
  const filas = datos.filas.map((f) => el("tr", {},
    el("th", { scope: "row", clase: "izq" },
      el("button", { type: "button", clase: "enlace", texto: "OC " + f.oc, onclick: () => irAOC(f.oc) }),
      el("span", { clase: "texto-suave", texto: " · " + f.razon_social }),
      f.cerrada ? el("span", { clase: "pastilla pastilla-exito", texto: "Cerrada · consumida" }) : null),
    el("td", {}, el("span", { clase: "pastilla pastilla-neutra", texto: f.efector })),
    ...f.celdas.map((c) => {
      const [letra, texto, tono] = ESTADOS_TABLERO[c.estado] || ["?", c.estado, "neutra"];
      const etiqueta = texto + " — " + c.periodo + (c.numero_nota ? " · nota " + c.numero_nota : "");
      if (c.estado === "fuera") return el("td", { clase: "celda-tablero tono-" + tono, title: etiqueta, texto: letra });
      return el("td", { clase: "celda-tablero tono-" + tono },
        el("button", { type: "button", clase: "boton-celda", title: etiqueta, "aria-label": "OC " + f.oc + " " + f.efector + ", " + etiqueta
          + (c.expediente_id ? ": abrir la validación" : ": empezar la validación"),
          texto: letra, onclick: () => abrirValidacionCentralizada(f.oc, f.efector, c) }));
    })));
  vaciar(destino, el("div", { clase: "tabla-desplazable" }, el("table", { clase: "tablero-centralizadas" },
      el("thead", {}, el("tr", {}, el("th", { scope: "col", clase: "izq", texto: "OC" }), el("th", { scope: "col", texto: "Efector" }),
        ...meses.map((m) => el("th", { scope: "col", texto: m })))),
      el("tbody", {}, ...filas))),
    el("ul", { clase: "leyenda-tablero", "aria-label": "Referencias" },
      ...Object.values(ESTADOS_TABLERO).map(([letra, texto, tono]) =>
        el("li", {}, el("span", { clase: "celda-tablero tono-" + tono, texto: letra }), " " + texto))),
    el("p", { clase: "nota-pie", texto: "Hacé clic en un mes para abrir su validación o empezarla." }));
}

/** Carga el seguimiento de centralizadas en Excel: primero «Ver qué se carga» y después «Cargar». */
async function importarCentralizadas(confirmar) {
  limpiarAvisos();
  const archivo = document.getElementById("central-archivo");
  if (!archivo.files[0]) { mostrarAviso("Elegí el seguimiento de centralizadas (.xlsx).", "error"); return; }
  const destino = document.getElementById("central-importar-resultado");
  cargando(destino);
  const datos = new FormData();
  datos.append("archivo", archivo.files[0], archivo.files[0].name);
  const informe = await api("POST", "/api/importar/centralizadas/" + (confirmar ? "confirmar" : "vista-previa"), datos);
  if (!informe) { vaciar(destino); return; }
  const r = informe.resumen;
  const partes = [el("div", { clase: "mensaje " + (confirmar ? "mensaje-exito" : "mensaje-aviso") }, el("p", { texto: confirmar
    ? "Listo: " + r.creados + " validaciones cargadas (" + r.ya_cargadas + " ya estaban)."
    : r.a_crear + " validaciones para cargar (" + r.validadas + " ya validadas, con nota), " + r.ya_cargadas + " ya cargadas"
      + (r.ocs_a_marcar ? "; " + r.ocs_a_marcar + " OC se marcan como centralizadas" : "") + "." }))];
  if (informe.sin_oc.length) {
    partes.push(el("div", { clase: "mensaje mensaje-aviso mensaje-columna" },
      el("p", { texto: informe.sin_oc.length + " OC del Excel no están en el gestor y sus filas no se cargan. Cargá su PDF "
        + "(Órdenes de compra → Nueva OC) y volvé a cargar el Excel: lo que ya esté no se repite." }),
      el("ul", {}, ...informe.sin_oc.map((x) => el("li", { texto: x.oc + " — " + x.razon_social + " (" + x.filas + " filas)" })))));
  }
  if (informe.avisos.length) {
    partes.push(el("details", {}, el("summary", { texto: informe.avisos.length + " avisos del Excel" }),
      el("ul", {}, ...informe.avisos.map((a) => el("li", { texto: a })))));
  }
  vaciar(destino, ...partes);
  if (confirmar) cargarCentralizadas();
}

function irAOC(numero) {
  ocEstado.ficha = { oc: { numero } };
  mostrarPantalla("pantalla-oc", true);
}

/** Abre la validación del mes; si no existe, la crea (OC + efector) y la abre en el paso de remitos. */
async function abrirValidacionCentralizada(oc, efector, celda) {
  limpiarAvisos();
  if (celda.expediente_id) {
    Object.assign(expEstado, { exp: { id: celda.expediente_id }, ficha: null, paso: 2, sugerido: null, fuera: [], sii: null });
    mostrarPantalla("pantalla-expedientes");
    return;
  }
  if (!window.confirm("¿Empezar la validación de " + celda.periodo + " de la OC " + oc + " para " + efector + "?")) return;
  await nuevaValidacionCentralizada(oc, efector, celda.periodo);
}

async function nuevaValidacionCentralizada(oc, efector, periodo) {
  const datos = { tipo: "CENTRALIZADA", oc, efector };
  if (periodo) datos.periodo = periodo;
  const exp = await api("POST", "/api/expedientes", datos);
  if (!exp) return;
  Object.assign(expEstado, { exp, ficha: null, paso: 2, sugerido: null, fuera: [], sii: null });
  mostrarPantalla("pantalla-expedientes");
  mostrarAviso("Validación " + exp.id + " de la OC " + oc + " (" + efector + ") creada. Cargá los remitos.", "exito");
}

// --- Ayuda: el instructivo tal cual ------------------------------------------------

async function cargarAyuda() {
  const destino = document.getElementById("ayuda-texto");
  const datos = await api("GET", "/api/ayuda");
  destino.textContent = datos ? datos.markdown : "No se pudo cargar el instructivo.";
}


// --- Tablas: vistas con columnas, orden, filtros y exportación a Excel ------------------------------------------
// El servidor manda todas las filas; el filtrado y el orden se hacen acá. Excel recibe exactamente lo que se ve.
// Las vistas (columnas, orden y filtros) se recuerdan en esta PC; también se pueden guardar con nombre.

const TABLAS_DISPONIBLES = [["expedientes", "Expedientes"], ["oc", "Órdenes de compra"], ["renglones", "Renglones de OC"],
  ["entregas", "Entregas"]];
const COLUMNAS_A_LA_IZQUIERDA = new Set(["razon_social", "objeto", "descripcion", "proveedores", "nombre", "observaciones",
  "motivo_pendiente", "motivo_anulacion", "remitos", "estados_expedientes"]);
const TABLA_FILAS_POR_TANDA = 300;
const tablaEstado = { nombre: "expedientes", datos: null, vista: null, mostrar: TABLA_FILAS_POR_TANDA };

function guardadoLocal(clave, valor) {
  try {
    if (valor === undefined) return JSON.parse(localStorage.getItem("gestor.tablas." + clave) || "null");
    localStorage.setItem("gestor.tablas." + clave, JSON.stringify(valor));
  } catch (error) { /* sin almacenamiento local: la vista no se recuerda */ }
  return null;
}

function vistaPredeterminada(columnas) {
  return { visibles: columnas.filter((c) => c.visible).map((c) => c.clave), orden: null, filtros: {}, buscar: "" };
}

function normalizarBusqueda(texto) {
  return String(texto ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
}

function fechaCorta(iso) {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? m[3] + "/" + m[2] + "/" + m[1] : String(iso);
}

function textoCelda(columna, valor) {
  if (valor === null || valor === undefined || valor === "") return "";
  if (columna.clave === "tipo" && tablaEstado.nombre === "expedientes") {
    return (TIPOS_EXPEDIENTE.find(([v]) => v === valor) || [null, valor])[1];
  }
  if (columna.clave === "tipo" && tablaEstado.nombre === "oc") return TIPOS_OC_TEXTO[valor] || valor;
  switch (columna.tipo) {
    case "moneda": return formatoPesos(valor);
    case "fecha": return fechaCorta(valor);
    case "fecha_hora": return formatoFechaHora(valor);
    case "si_no": return valor ? "Sí" : "No";
    case "cantidad": return String(valor).replace(".", ",");
    default: return String(valor);
  }
}

/** Valor comparable: números para montos y cantidades, ISO para fechas, texto normalizado para el resto. */
function valorOrden(columna, valor) {
  if (valor === null || valor === undefined || valor === "") return null;
  if (["moneda", "numero", "cantidad", "si_no"].includes(columna.tipo)) return Number(valor);
  if (columna.tipo === "fecha" || columna.tipo === "fecha_hora") return String(valor);
  return normalizarBusqueda(valor);
}

function valorDelFiltro(columna, texto) {
  const t = texto.trim();
  if (columna.tipo === "moneda") return pesosACentavos(t);
  if (["numero", "cantidad"].includes(columna.tipo)) return Number(t.replace(/\./g, "").replace(",", "."));
  if (columna.tipo === "fecha" || columna.tipo === "fecha_hora") {
    const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t);
    return m ? m[3] + "-" + m[2].padStart(2, "0") + "-" + m[1].padStart(2, "0") : t;
  }
  return normalizarBusqueda(t);
}

/** Filtro de una columna: texto que contiene; en números y fechas también >, <, >=, <=, = y rangos "a..b". */
function cumpleFiltro(columna, valor, filtro) {
  if (filtro === undefined || filtro === null || String(filtro).trim() === "") return true;
  if (filtro === "(vacío)") return valor === null || valor === undefined || valor === "";
  if (columna.tipo === "si_no") return String(valor ? 1 : 0) === filtro;
  const comparable = ["moneda", "numero", "cantidad", "fecha", "fecha_hora"].includes(columna.tipo);
  if (comparable) {
    const actual = valorOrden(columna, valor);
    const rango = /^(.+?)\.\.(.+)$/.exec(filtro);
    const comparacion = /^(>=|<=|>|<|=)\s*(.+)$/.exec(filtro.trim());
    if (rango || comparacion) {
      if (actual === null) return false;
      const v = columna.tipo === "fecha_hora" ? String(actual).slice(0, 10) : actual;
      if (rango) {
        const desde = valorDelFiltro(columna, rango[1]);
        const hasta = valorDelFiltro(columna, rango[2]);
        return v >= desde && v <= hasta;
      }
      const objetivo = valorDelFiltro(columna, comparacion[2]);
      return { ">=": v >= objetivo, "<=": v <= objetivo, ">": v > objetivo, "<": v < objetivo, "=": v === objetivo }[comparacion[1]];
    }
  }
  if (filtro.startsWith("=")) return normalizarBusqueda(textoCelda(columna, valor)) === normalizarBusqueda(filtro.slice(1));
  return normalizarBusqueda(textoCelda(columna, valor)).includes(normalizarBusqueda(filtro));
}

function filasVisibles() {
  const { datos, vista } = tablaEstado;
  const columnas = new Map(datos.columnas.map((c) => [c.clave, c]));
  const visibles = vista.visibles.filter((c) => columnas.has(c)).map((c) => columnas.get(c));
  const buscar = normalizarBusqueda(vista.buscar);
  let filas = datos.filas.filter((fila) => {
    for (const [clave, filtro] of Object.entries(vista.filtros)) {
      if (columnas.has(clave) && !cumpleFiltro(columnas.get(clave), fila[clave], filtro)) return false;
    }
    if (buscar) return visibles.some((c) => normalizarBusqueda(textoCelda(c, fila[c.clave])).includes(buscar));
    return true;
  });
  if (vista.orden && columnas.has(vista.orden.clave)) {
    const columna = columnas.get(vista.orden.clave);
    const signo = vista.orden.asc ? 1 : -1;
    filas = filas.slice().sort((a, b) => {
      const x = valorOrden(columna, a[columna.clave]);
      const y = valorOrden(columna, b[columna.clave]);
      if (x === y) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : 1) * signo;
    });
  }
  return { visibles, filas };
}

async function cargarTablas() {
  const raiz = document.getElementById("tablas-raiz");
  cargando(raiz);
  const parametros = new URLSearchParams();
  if (estado.efector !== "Ambos") parametros.set("efector", estado.efector);
  const datos = await api("GET", "/api/tablas/" + tablaEstado.nombre + "?" + parametros.toString());
  if (!datos) { vaciar(raiz); return; }
  tablaEstado.datos = datos;
  tablaEstado.vista = guardadoLocal("actual." + tablaEstado.nombre) || vistaPredeterminada(datos.columnas);
  tablaEstado.mostrar = TABLA_FILAS_POR_TANDA;
  pintarTablas();
}

function recordarVista() {
  guardadoLocal("actual." + tablaEstado.nombre, tablaEstado.vista);
}

function vistasGuardadas() {
  return guardadoLocal("guardadas." + tablaEstado.nombre) || {};
}

function pintarTablas() {
  const raiz = document.getElementById("tablas-raiz");
  const { datos, vista } = tablaEstado;
  const elegirTabla = selector(tablaEstado.nombre, TABLAS_DISPONIBLES);
  elegirTabla.id = "tablas-nombre";
  elegirTabla.addEventListener("change", () => { tablaEstado.nombre = elegirTabla.value; cargarTablas(); });

  const guardadas = vistasGuardadas();
  const elegirVista = selector("", [["", "— Elegir una vista guardada —"], ...Object.keys(guardadas).sort().map((n) => [n, n])]);
  elegirVista.id = "tablas-vista";
  elegirVista.addEventListener("change", () => {
    if (!elegirVista.value) return;
    tablaEstado.vista = JSON.parse(JSON.stringify(guardadas[elegirVista.value]));
    tablaEstado.mostrar = TABLA_FILAS_POR_TANDA;
    recordarVista();
    pintarTablas();
    mostrarAviso("Vista «" + elegirVista.value + "» aplicada.", "exito");
  });

  const buscar = entrada(vista.buscar, { type: "search", placeholder: "Buscar en las columnas visibles", autocomplete: "off" });
  buscar.id = "tablas-buscar";
  let espera = null;
  buscar.addEventListener("input", () => {
    clearTimeout(espera);
    espera = setTimeout(() => { vista.buscar = buscar.value; recordarVista(); pintarCuerpoTabla(); }, 200);
  });

  const controles = el("div", { clase: "panel formulario filtros" },
    el("div", { clase: "campo" }, el("label", { for: "tablas-nombre", texto: "Tabla" }), elegirTabla),
    el("div", { clase: "campo campo-buscar" }, el("label", { for: "tablas-buscar", texto: "Buscar" }), buscar),
    el("div", { clase: "campo" }, el("label", { for: "tablas-vista", texto: "Vistas guardadas" }), elegirVista),
    el("div", { clase: "acciones" },
      el("button", { type: "button", clase: "secundario", texto: "Guardar vista…", onclick: guardarVistaConNombre }),
      Object.keys(guardadas).length
        ? el("button", { type: "button", clase: "secundario", texto: "Borrar vista…", onclick: borrarVistaGuardada }) : null,
      el("button", { type: "button", clase: "secundario", texto: "Limpiar filtros", onclick: () => {
        vista.filtros = {}; vista.buscar = ""; recordarVista(); pintarTablas(); } }),
      el("button", { type: "button", clase: "secundario", texto: "Restablecer vista", onclick: () => {
        tablaEstado.vista = vistaPredeterminada(datos.columnas); recordarVista(); pintarTablas(); } }),
      el("button", { type: "button", texto: "Exportar a Excel", onclick: exportarTablaExcel }),
      el("button", { type: "button", clase: "secundario", id: "tablas-amplia",
        texto: document.body.classList.contains("vista-amplia") ? "Salir de la vista amplia" : "Ver más grande",
        "aria-pressed": document.body.classList.contains("vista-amplia") ? "true" : "false", onclick: alternarVistaAmplia })));

  const casillasColumnas = datos.columnas.map((c) => {
    const id = "tablas-col-" + c.clave;
    const control = el("input", { type: "checkbox", id });
    control.checked = vista.visibles.includes(c.clave);
    control.addEventListener("change", () => {
      const orden = datos.columnas.map((x) => x.clave);
      const visibles = new Set(vista.visibles);
      if (control.checked) visibles.add(c.clave); else visibles.delete(c.clave);
      vista.visibles = orden.filter((x) => visibles.has(x));
      recordarVista();
      pintarTablas();
      const otra = document.getElementById(id);
      if (otra) { otra.closest("details").open = true; otra.focus(); }
    });
    return el("div", { clase: "campo campo-casilla" }, control, el("label", { for: id, texto: c.titulo }));
  });
  const elegirColumnas = el("details", { clase: "panel elegir-columnas" },
    el("summary", { texto: "Columnas (" + vista.visibles.length + " de " + datos.columnas.length + ")" }),
    el("div", { clase: "grilla-columnas" }, ...casillasColumnas));

  vaciar(raiz, controles, elegirColumnas,
    el("p", { id: "tablas-resumen", clase: "texto-suave", role: "status" }),
    el("div", { id: "tablas-tabla" }));
  pintarCuerpoTabla(true);
}

function filtroDeColumna(columna, filas) {
  const { vista } = tablaEstado;
  const actual = vista.filtros[columna.clave] || "";
  const etiqueta = "Filtrar " + columna.titulo;
  const aplicar = (valor) => {
    if (valor) vista.filtros[columna.clave] = valor; else delete vista.filtros[columna.clave];
    tablaEstado.mostrar = TABLA_FILAS_POR_TANDA;
    recordarVista();
    pintarCuerpoTabla();
  };
  if (columna.tipo === "si_no") {
    const control = selector(actual, [["", "Todos"], ["1", "Sí"], ["0", "No"]]);
    control.setAttribute("aria-label", etiqueta);
    control.addEventListener("change", () => aplicar(control.value));
    return control;
  }
  if (columna.tipo === "texto") {
    const distintos = [...new Set(tablaEstado.datos.filas.map((f) => f[columna.clave] ?? ""))];
    if (distintos.length > 1 && distintos.length <= 15) {
      const opciones = [["", "Todos"], ...distintos.filter((v) => v !== "").sort().map((v) => ["=" + v, v])];
      if (distintos.includes("")) opciones.push(["(vacío)", "(vacío)"]);
      const control = selector(actual, opciones);
      control.setAttribute("aria-label", etiqueta);
      control.addEventListener("change", () => aplicar(control.value));
      return control;
    }
  }
  const pista = { moneda: "ej. >100000", numero: "ej. >10", cantidad: "ej. >0", fecha: "ej. >=01/08/2026", fecha_hora: "ej. >=01/08/2026" };
  const control = entrada(actual, { type: "search", "aria-label": etiqueta, placeholder: pista[columna.tipo] || "contiene…",
    autocomplete: "off" });
  let espera = null;
  control.addEventListener("input", () => { clearTimeout(espera); espera = setTimeout(() => aplicar(control.value.trim()), 300); });
  return control;
}

function celdaTabla(columna, fila) {
  const texto = textoCelda(columna, fila[columna.clave]);
  const numerica = ["moneda", "numero", "cantidad"].includes(columna.tipo);
  const clases = [numerica ? "numero" : "", COLUMNAS_A_LA_IZQUIERDA.has(columna.clave) ? "izq" : "",
    ["fecha", "fecha_hora", "moneda"].includes(columna.tipo) ? "sin-corte" : ""].filter(Boolean).join(" ");
  const td = el("td", { clase: clases || null });
  const nombre = tablaEstado.nombre;
  if (nombre === "expedientes" && columna.clave === "id") {
    td.append(el("button", { type: "button", clase: "secundario boton-celda", texto, "aria-label": "Abrir el expediente " + texto,
      onclick: () => irAExpediente(fila.id) }));
  } else if (columna.clave === "oc" && fila.oc || (nombre === "oc" && columna.clave === "numero")) {
    const numero = nombre === "oc" ? fila.numero : fila.oc;
    td.append(el("button", { type: "button", clase: "secundario boton-celda", texto, "aria-label": "Ver la OC " + numero,
      onclick: () => irAOC(numero) }));
  } else if (nombre === "expedientes" && columna.clave === "estado" && fila.estado) {
    td.append(pastillaEstado(fila.estado));
  } else if (nombre === "entregas" && columna.clave === "estado") {
    td.append(el("span", { clase: "pastilla pastilla-" + (texto.startsWith("Abierta") ? "aviso" : "exito"), texto }));
  } else {
    td.textContent = texto;
  }
  return td;
}

function irAExpediente(id) {
  expEstado.exp = null;
  mostrarPantalla("pantalla-expedientes", false);
  abrirExpediente(id, null);
}

function irAOC(numero) {
  ocEstado.ficha = null;
  mostrarPantalla("pantalla-oc", false);
  abrirFichaOC(numero);
}

function pintarCuerpoTabla(conEncabezado) {
  const contenedor = document.getElementById("tablas-tabla");
  if (!contenedor) return;
  const { vista } = tablaEstado;
  const { visibles, filas } = filasVisibles();
  const total = tablaEstado.datos.filas.length;
  document.getElementById("tablas-resumen").textContent = filas.length === total
    ? total + " filas"
    : filas.length + " de " + total + " filas (con filtros)";

  let tabla = contenedor.querySelector("table");
  if (conEncabezado || !tabla) {
    const encabezados = visibles.map((c) => {
      const orden = vista.orden && vista.orden.clave === c.clave ? (vista.orden.asc ? "ascending" : "descending") : null;
      const flecha = orden === "ascending" ? " ▲" : orden === "descending" ? " ▼" : "";
      return el("th", { scope: "col", "aria-sort": orden || "none", clase: COLUMNAS_A_LA_IZQUIERDA.has(c.clave) ? "izq" : null },
        el("button", { type: "button", clase: "orden-columna", texto: c.titulo + flecha,
          "aria-label": "Ordenar por " + c.titulo + (orden === "ascending" ? " (de mayor a menor)" : " (de menor a mayor)"),
          onclick: () => {
            const asc = !(vista.orden && vista.orden.clave === c.clave && vista.orden.asc);
            vista.orden = { clave: c.clave, asc };
            recordarVista();
            pintarCuerpoTabla(true);
          } }));
    });
    const filtros = visibles.map((c) => el("td", {}, filtroDeColumna(c)));
    tabla = el("table", { clase: "tabla-datos" },
      el("caption", { clase: "solo-lectores", texto: tablaEstado.datos.titulo }),
      el("thead", {}, el("tr", {}, ...encabezados), el("tr", { clase: "fila-filtros" }, ...filtros)),
      el("tbody"), el("tfoot"));
    vaciar(contenedor, el("div", { clase: "tabla-desplazable" }, tabla), el("div", { id: "tablas-mas" }));
  }
  const tbody = tabla.querySelector("tbody");
  vaciar(tbody, ...filas.slice(0, tablaEstado.mostrar).map((fila) => el("tr", {}, ...visibles.map((c) => celdaTabla(c, fila)))));
  if (!filas.length) {
    tbody.append(el("tr", {}, el("td", { colspan: String(Math.max(1, visibles.length)), texto: "No hay filas con estos filtros." })));
  }
  const conTotales = visibles.some((c) => c.tipo === "moneda");
  vaciar(tabla.querySelector("tfoot"), conTotales && filas.length
    ? el("tr", {}, ...visibles.map((c, i) => {
      if (c.tipo === "moneda") {
        const suma = filas.reduce((acc, f) => acc + (Number(f[c.clave]) || 0), 0);
        return el("td", { clase: "numero total", texto: formatoPesos(suma) });
      }
      return el("td", { texto: i === 0 ? "Total" : "" });
    }))
    : null);
  const mas = document.getElementById("tablas-mas");
  vaciar(mas, filas.length > tablaEstado.mostrar
    ? el("div", { clase: "acciones" },
      el("p", { clase: "texto-suave", texto: "Se muestran " + tablaEstado.mostrar + " de " + filas.length
        + " filas. Excel exporta todas las filas filtradas." }),
      el("button", { type: "button", clase: "secundario", texto: "Mostrar " + Math.min(TABLA_FILAS_POR_TANDA, filas.length - tablaEstado.mostrar) + " más",
        onclick: () => { tablaEstado.mostrar += TABLA_FILAS_POR_TANDA; pintarCuerpoTabla(); } }))
    : null);
}

/** Vista amplia: oculta el menú y el encabezado para que la tabla use toda la pantalla (Esc también sale). */
function alternarVistaAmplia() {
  const amplia = document.body.classList.toggle("vista-amplia");
  const boton = document.getElementById("tablas-amplia");
  if (boton) {
    boton.textContent = amplia ? "Salir de la vista amplia" : "Ver más grande";
    boton.setAttribute("aria-pressed", amplia ? "true" : "false");
    boton.focus();
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("vista-amplia") && !document.querySelector("dialog[open]")) alternarVistaAmplia();
});

function guardarVistaConNombre() {
  const nombre = (prompt("Nombre para esta vista (columnas, orden y filtros):") || "").trim();
  if (!nombre) return;
  const guardadas = vistasGuardadas();
  guardadas[nombre] = JSON.parse(JSON.stringify(tablaEstado.vista));
  guardadoLocal("guardadas." + tablaEstado.nombre, guardadas);
  pintarTablas();
  mostrarAviso("Vista «" + nombre + "» guardada en esta PC.", "exito");
}

function borrarVistaGuardada() {
  const elegida = document.getElementById("tablas-vista").value;
  const guardadas = vistasGuardadas();
  const nombre = elegida || (prompt("¿Qué vista borro? (" + Object.keys(guardadas).join(", ") + ")") || "").trim();
  if (!nombre || !(nombre in guardadas)) return;
  if (!confirm("¿Borrar la vista «" + nombre + "»?")) return;
  delete guardadas[nombre];
  guardadoLocal("guardadas." + tablaEstado.nombre, guardadas);
  pintarTablas();
  mostrarAviso("Vista «" + nombre + "» borrada.", "exito");
}

function describirFiltros() {
  const { datos, vista } = tablaEstado;
  const titulos = new Map(datos.columnas.map((c) => [c.clave, c.titulo]));
  const partes = Object.entries(vista.filtros).map(([clave, filtro]) => (titulos.get(clave) || clave) + " " + filtro);
  if (vista.buscar) partes.unshift("búsqueda «" + vista.buscar + "»");
  if (estado.efector !== "Ambos") partes.unshift(estado.efector);
  return partes.join("; ");
}

/** Descarga un .xlsx con las columnas visibles y TODAS las filas filtradas, en el orden de la pantalla.
 * Se envía con un formulario (no con fetch) para que el navegador descargue el archivo. */
function exportarTablaExcel() {
  const { visibles, filas } = filasVisibles();
  if (!visibles.length) { mostrarAviso("Elegí al menos una columna para exportar.", "aviso"); return; }
  const pedido = {
    nombre: tablaEstado.nombre, titulo: tablaEstado.datos.titulo, filtros: describirFiltros(),
    columnas: visibles.map((c) => ({ titulo: c.titulo, tipo: c.tipo })),
    filas: filas.map((fila) => visibles.map((c) => fila[c.clave] ?? null)),
  };
  const formulario = el("form", { method: "post", action: "/api/tablas/exportar.xlsx", hidden: true },
    el("input", { type: "hidden", name: "datos", value: JSON.stringify(pedido) }));
  document.body.append(formulario);
  formulario.submit();
  formulario.remove();
  mostrarAviso("Exportando " + filas.length + " filas a Excel…", "exito");
}

// --- Arranque ---------------------------------------------------------------

// --- Seguimiento estilo CRM: comunicaciones, proveedores, contadores y buscador ------------------------

const VIAS_COMUNICACION = ["Mail", "Teléfono", "Nota GDE", "En persona", "WhatsApp", "Otra"];
const ICONO_VIA = { Mail: "✉", "Teléfono": "☎", "Nota GDE": "▤", "En persona": "◉", WhatsApp: "◌", Otra: "•" };
const ESTADO_COMUNICACION = { PENDIENTE: ["Pendiente", "aviso"], RESUELTA: ["Resuelta", "exito"], REGISTRADA: ["Registrada", "neutra"],
  ANULADA: ["Anulada", "neutra"] };
const DESTINOS_HABITUALES = ["Depósito", "Nivel Central", "Tesorería", "Compras", "Área solicitante"];

function hace(dias) {
  return dias <= 0 ? "hoy" : dias === 1 ? "hace 1 día" : "hace " + dias + " días";
}

/** Una comunicación en la línea de tiempo, con Resuelta / Anular si corresponde. */
function itemComunicacion(c, opciones) {
  const [texto, tono] = ESTADO_COMUNICACION[c.estado] || [c.estado, "neutra"];
  const acciones = [];
  if (c.estado === "PENDIENTE") {
    acciones.push(el("button", { type: "button", clase: "secundario boton-chico", texto: "✓ Resuelta", onclick: async () => {
      const resolucion = window.prompt("¿Cómo se resolvió? (opcional)", "");
      if (resolucion === null) return;
      limpiarAvisos();
      if (await api("POST", "/api/comunicaciones/" + c.id + "/resolver", { version: c.version, resolucion })) {
        mostrarAviso("Comunicación resuelta.", "exito");
        opciones.recargar();
      }
    } }));
  }
  const zonaEdicion = el("div", {});
  const hilo = hiloComunicacion(c, opciones);
  if (c.estado !== "ANULADA") {
    acciones.push(el("button", { type: "button", clase: "secundario boton-chico", "aria-pressed": c.urgente ? "true" : "false",
      texto: c.urgente ? "Quitar urgente" : "! Urgente", onclick: async () => {
        limpiarAvisos();
        if (await api("PUT", "/api/comunicaciones/" + c.id, { version: c.version, cambios: { urgente: !c.urgente } })) {
          mostrarAviso(c.urgente ? "Ya no está marcada como urgente." : "Marcada como urgente.", "exito");
          opciones.recargar();
        }
      } }));
    acciones.push(botonLapiz("Editar la comunicación", async () => {
      if (zonaEdicion.firstChild) { vaciar(zonaEdicion); return; }
      zonaEdicion.append(await formularioComunicacion({ sap: c.sap, razon: c.razon_social, existente: c }, opciones.recargar));
    }));
    acciones.push(el("button", { type: "button", clase: "secundario boton-chico", texto: "Anular…", onclick: async () => {
      const motivo = window.prompt("Motivo de la anulación (queda registrado):", "");
      if (motivo === null) return;
      limpiarAvisos();
      if (!motivo.trim()) { mostrarAviso("Escribí el motivo de la anulación.", "error"); return; }
      if (await api("POST", "/api/comunicaciones/" + c.id + "/anular", { version: c.version, motivo: motivo.trim() })) {
        mostrarAviso("Comunicación anulada.", "exito");
        opciones.recargar();
      }
    } }));
  }
  const meta = [fechaCorta(c.fecha), c.usuario ? "cargó " + c.usuario : "",
    c.ultima_actividad && c.ultima_actividad !== c.fecha ? "última actualización " + fechaCorta(c.ultima_actividad) + " (" + hace(c.dias) + ")"
      : hace(c.dias)];
  if (c.estado === "RESUELTA") meta.push("resuelta el " + fechaCorta(c.fecha_resuelta) + (c.resolucion ? ": " + c.resolucion : ""));
  if (c.estado === "ANULADA") meta.push("anulada: «" + c.motivo_anulacion + "»");
  if (c.estado === "PENDIENTE") meta.push("recordar a los " + c.plazo_dias + " días de la última novedad");
  const abierta = c.estado === "PENDIENTE" || c.estado === "REGISTRADA";
  return el("li", { clase: "comunicacion" + (c.vencida ? " vencida" : c.estado === "PENDIENTE" ? " pendiente" : "")
    + (c.estado === "ANULADA" ? " anulada" : "") + (c.urgente && abierta ? " urgente" : ""), "data-ic": ICONO_VIA[c.via] || "•" },
  el("div", { clase: "comunicacion-cabecera" },
    el("strong", { texto: c.asunto }),
    c.urgente && abierta ? el("span", { clase: "pastilla pastilla-error", texto: "Urgente" }) : null,
    el("span", { clase: "pastilla pastilla-" + (c.vencida ? "error" : tono), texto: texto + (c.vencida ? " · " + hace(c.dias) : "") }),
    el("span", { clase: "texto-suave", texto: c.via + " · " + (c.sentido === "RECIBIDA" ? "Recibida de " : "Enviada a ") + (c.con_quien || "—") }),
    el("span", { clase: "comunicacion-acciones" }, ...acciones)),
  c.detalle ? el("p", { clase: "comunicacion-detalle", texto: c.detalle }) : null,
  opciones.conContexto && (c.razon_social || c.expediente_id) ? el("p", { clase: "comunicacion-meta" },
    c.razon_social ? el("button", { type: "button", clase: "enlace", texto: c.razon_social, onclick: () => abrirProveedor(c.sap) }) : null,
    c.expediente_id ? " · " : null,
    c.expediente_id ? el("button", { type: "button", clase: "enlace", texto: "Expediente " + c.expediente_id
      + (c.expediente_periodo ? " (" + c.expediente_periodo + ")" : ""), onclick: () => irAExpedienteComunicaciones(c.expediente_id) }) : null) : null,
  el("p", { clase: "comunicacion-meta", texto: meta.filter(Boolean).join(" · ") }),
  mailsVinculados(c, opciones),
  zonaEdicion,
  hilo);
}

/** Enlace «Abrir en Gmail» (pestaña nueva) y los adjuntos de un mail vinculado. */
function enlaceMail(m) {
  return el("span", { clase: "mail-enlace" },
    m.enlace ? el("a", { href: m.enlace, target: "_blank", rel: "noopener noreferrer", texto: "Abrir en Gmail ↗" }) : null,
    m.adjuntos && m.adjuntos.length ? el("span", { clase: "texto-suave", texto: " · Adjuntos: " + m.adjuntos.join(", ") }) : null);
}

/** Mails vinculados al crear la comunicación (los del hilo se ven en cada actualización). */
function mailsVinculados(c, opciones) {
  const propios = (c.mails || []).filter((m) => !m.actualizacion_id);
  if (!propios.length) return null;
  return el("ul", { clase: "mails-vinculados", "aria-label": "Mails vinculados" }, ...propios.map((m) => el("li", {},
    el("span", { "aria-hidden": "true", texto: "✉ " }),
    el("span", { texto: (m.fecha_mail ? fechaCorta(m.fecha_mail) + " · " : "") + m.asunto + (m.de ? " — " + m.de : "") + " " }),
    enlaceMail(m),
    c.estado === "ANULADA" ? null : el("button", { type: "button", clase: "secundario boton-chico", texto: "Desvincular", onclick: async () => {
      if (!confirm("¿Desvincular el mail «" + m.asunto + "» de esta comunicación? (En Gmail no cambia nada.)")) return;
      limpiarAvisos();
      if (await api("POST", "/api/comunicaciones/mails/" + m.id + "/desvincular", { version: m.version })) {
        mostrarAviso("Mail desvinculado.", "exito");
        opciones.recargar();
      }
    } }))));
}

/** Ventana para buscar un mail en Gmail (solo lectura: no marca nada como leído) y elegirlo.
 * `alElegir(mail, estado)` recibe el mail leído (texto, adjuntos, sentido) y devuelve si se pudo usar. */
function abrirDialogoElegirMail(opciones) {
  const anterior = document.getElementById("dialogo-mail");
  if (anterior) anterior.remove();
  const buscar = entrada("", { id: "mail-buscar", type: "search", autocomplete: "off",
    placeholder: "from:proveedor@… · subject:factura · FC 759 · OC 4500…" });
  const resultados = el("div", { clase: "mail-resultados", "aria-live": "polite" });
  const vista = el("div", { clase: "mail-vista" });
  let estadoNuevo = null;
  if (opciones.comunicacion) {
    const c = opciones.comunicacion;
    const lista = c.estado === "PENDIENTE" ? [["", "Sigue pendiente de respuesta"], ["RESUELTA", "Resuelve la comunicación"]]
      : c.estado === "RESUELTA" ? [["", "Sigue resuelta"], ["PENDIENTE", "Reabre: queda pendiente de respuesta"]]
        : [["", "Sin cambios"], ["PENDIENTE", "Queda pendiente de respuesta"], ["RESUELTA", "Resuelve la comunicación"]];
    estadoNuevo = selector(lista[0][0], lista);
    estadoNuevo.id = "mail-estado";
  }
  const usar = el("button", { type: "button", texto: opciones.textoBoton || "Vincular este mail", disabled: true });
  let elegido = null;
  const mostrarVista = async (m, boton) => {
    resultados.querySelectorAll("[aria-pressed]").forEach((b) => b.setAttribute("aria-pressed", "false"));
    boton.setAttribute("aria-pressed", "true");
    usar.disabled = true;
    elegido = null;
    vaciar(vista, el("p", { clase: "texto-suave", texto: "Leyendo el mail…" }));
    const leido = await api("GET", "/api/correo/mails/" + encodeURIComponent(m.uid) + "?message_id=" + encodeURIComponent(m.message_id));
    if (!leido) { vaciar(vista); avisoEnDialogo(dialogo, ultimoError()); return; }
    elegido = leido;
    usar.disabled = false;
    vaciar(vista,
      el("h3", { texto: leido.asunto }),
      el("p", { clase: "texto-suave", texto: (leido.sentido === "ENVIADA" ? "Enviado a " + leido.para : "De " + leido.de)
        + (leido.fecha ? " · " + fechaCorta(leido.fecha) : "") }),
      el("p", {}, enlaceMail(leido)),
      el("pre", { clase: "mail-texto", texto: leido.texto || "(sin texto)" }));
  };
  const hacerBusqueda = async (texto) => {
    const q = new URLSearchParams();
    if (texto) q.set("texto", texto);
    if (opciones.sap) q.set("sap", opciones.sap);
    vaciar(resultados, el("p", { clase: "texto-suave", texto: "Buscando en Gmail…" }));
    vaciar(vista);
    const datos = await api("GET", "/api/correo/mails?" + q.toString());
    if (!datos) { vaciar(resultados); avisoEnDialogo(dialogo, ultimoError()); return; }
    const caja = dialogo.querySelector(".dialogo-error");
    if (caja) caja.remove();
    if (!texto && datos.consulta) buscar.value = datos.consulta;
    if (!datos.consulta) { vaciar(resultados, el("p", { clase: "texto-suave", texto: "Escribí qué buscar." })); return; }
    if (!datos.mails.length) { vaciar(resultados, el("p", { clase: "texto-suave", texto: "No se encontraron mails." })); return; }
    vaciar(resultados, el("ul", { clase: "mail-lista", "aria-label": "Mails encontrados" }, ...datos.mails.map((m) => {
      const boton = el("button", { type: "button", clase: "mail-opcion", "aria-pressed": "false" },
        el("strong", { texto: m.asunto }),
        el("span", { clase: "texto-suave", texto: (m.fecha ? fechaCorta(m.fecha) + " · " : "")
          + (m.de_direccion === (datos.cuenta || "") ? "Para " + m.para : m.de) }));
      boton.addEventListener("click", () => mostrarVista(m, boton));
      return el("li", {}, boton);
    })));
  };
  const dialogo = el("dialog", { id: "dialogo-mail", clase: "dialogo dialogo-mail", "aria-labelledby": "mail-titulo" },
    el("div", { clase: "dialogo-encabezado" },
      el("h2", { id: "mail-titulo", texto: opciones.titulo || "Elegir un mail de Gmail" }),
      el("p", { clase: "texto-suave", texto: "Busca en todo el correo conectado (recibidos y enviados), igual que el buscador de Gmail. "
        + "Solo se lee: no se marca nada como leído ni se mueve." })),
    el("div", { clase: "dialogo-cuerpo" },
      el("form", { clase: "mail-busqueda", role: "search", onsubmit: (e) => { e.preventDefault(); hacerBusqueda(buscar.value.trim()); } },
        campoFormulario("mail-buscar", "Buscar", buscar),
        el("button", { type: "submit", clase: "secundario", texto: "Buscar" })),
      el("div", { clase: "mail-columnas" }, resultados, vista),
      estadoNuevo ? campoFormulario("mail-estado", "Estado de la comunicación", estadoNuevo) : null),
    el("div", { clase: "acciones dialogo-acciones" }, usar,
      el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => dialogo.close() })));
  usar.addEventListener("click", async () => {
    if (!elegido) return;
    usar.disabled = true;
    const listo = await opciones.alElegir(elegido, estadoNuevo ? estadoNuevo.value : "");
    usar.disabled = false;
    if (listo) dialogo.close();
    else avisoEnDialogo(dialogo, ultimoError());
  });
  dialogo.addEventListener("close", () => dialogo.remove());
  document.body.append(dialogo);
  dialogo.showModal();
  buscar.focus();
  if (opciones.sap) hacerBusqueda("");
}

const SENTIDO_ACTUALIZACION = { ENVIADA: "Enviada a ", RECIBIDA: "Recibida de ", NOTA: "Nota interna" };

/** Hilo de la comunicación: sus actualizaciones en orden y «Agregar actualización» (que puede resolverla o reabrirla). */
function hiloComunicacion(c, opciones) {
  const items = (c.actualizaciones || []).map((a) => itemActualizacion(a, opciones));
  const zona = el("div", {});
  const agregar = c.estado === "ANULADA" ? null : el("button", { type: "button", clase: "secundario boton-chico",
    texto: c.estado === "RESUELTA" ? "+ Agregar actualización (reabrir)" : "+ Agregar actualización",
    onclick: () => {
      if (zona.firstChild) { vaciar(zona); return; }
      zona.append(formularioActualizacion(c, opciones.recargar));
      zona.querySelector("textarea").focus();
    } });
  const vincular = c.estado === "ANULADA" ? null : el("button", { type: "button", clase: "secundario boton-chico",
    texto: "✉ Vincular un mail", onclick: () => abrirDialogoElegirMail({ sap: c.sap, comunicacion: c,
      titulo: "Vincular un mail a «" + c.asunto + "»", textoBoton: "Sumar al hilo",
      alElegir: async (mail, estadoNuevo) => {
        const hecho = await api("POST", "/api/comunicaciones/" + c.id + "/mails",
          { version: c.version, mail: { uid: mail.uid, message_id: mail.message_id }, estado: estadoNuevo });
        if (!hecho) return false;
        mostrarAviso("Mail sumado al hilo.", "exito");
        opciones.recargar();
        return true;
      } }) });
  if (!items.length && !agregar) return null;
  return el("div", { clase: "hilo" },
    items.length ? el("ol", { clase: "hilo-lista", "aria-label": "Actualizaciones de «" + c.asunto + "»" }, ...items) : null,
    zona,
    agregar ? el("div", { clase: "acciones" }, agregar, vincular) : null);
}

function itemActualizacion(a, opciones) {
  const quien = a.sentido === "NOTA" ? "Nota interna" : (a.via ? a.via + " · " : "")
    + (a.con_quien ? SENTIDO_ACTUALIZACION[a.sentido] + a.con_quien : (a.sentido === "RECIBIDA" ? "Recibida" : "Enviada"));
  const cuerpo = el("p", { clase: "hilo-texto", texto: a.texto });
  const zona = el("div", {});
  const acciones = a.anulada ? [] : [
    botonLapiz("Editar la actualización", () => {
      if (zona.firstChild) { vaciar(zona); return; }
      const fecha = entrada(a.fecha, { type: "date", id: "act-fecha-" + a.id });
      const texto = el("textarea", { id: "act-texto-" + a.id, rows: "3", clase: "texto-normal" }, a.texto);
      zona.append(el("form", { clase: "formulario", novalidate: true, onsubmit: async (e) => {
        e.preventDefault();
        limpiarAvisos();
        if (!texto.value.trim()) { mostrarAviso("Escribí la actualización.", "error"); return; }
        if (await api("PUT", "/api/comunicaciones/actualizaciones/" + a.id, { version: a.version,
          cambios: { fecha: fecha.value, texto: texto.value.trim() } })) { mostrarAviso("Actualización guardada.", "exito"); opciones.recargar(); }
      } },
      campoFormulario("act-fecha-" + a.id, "Fecha", fecha),
      el("div", { clase: "campo campo-ancho" }, el("label", { for: "act-texto-" + a.id, texto: "Texto" }), texto),
      el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar" }),
        el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => vaciar(zona) }))));
    }),
    el("button", { type: "button", clase: "secundario boton-chico", texto: "Anular…", onclick: async () => {
      const motivo = window.prompt("Motivo de la anulación de esta actualización (queda registrado):", "");
      if (motivo === null) return;
      limpiarAvisos();
      if (!motivo.trim()) { mostrarAviso("Escribí el motivo de la anulación.", "error"); return; }
      if (await api("POST", "/api/comunicaciones/actualizaciones/" + a.id + "/anular", { version: a.version, motivo: motivo.trim() })) {
        mostrarAviso("Actualización anulada.", "exito");
        opciones.recargar();
      }
    } })];
  return el("li", { clase: "hilo-item hilo-" + a.sentido.toLowerCase() + (a.anulada ? " anulada" : "") },
    el("div", { clase: "hilo-cabecera" },
      el("strong", { texto: fechaCorta(a.fecha) }),
      el("span", { clase: "texto-suave", texto: quien }),
      a.anulada ? el("span", { clase: "pastilla pastilla-neutra", texto: "Anulada" }) : null,
      el("span", { clase: "comunicacion-acciones" }, ...acciones)),
    cuerpo,
    a.mail ? el("p", { clase: "comunicacion-meta" }, el("span", { "aria-hidden": "true", texto: "✉ " }), "Mail vinculado · ", enlaceMail(a.mail)) : null,
    el("p", { clase: "comunicacion-meta", texto: [a.usuario ? "cargó " + a.usuario : "", a.anulada ? "anulada: «" + a.motivo_anulacion + "»" : ""]
      .filter(Boolean).join(" · ") }),
    zona);
}

/** Nueva actualización del hilo: fecha, si fue enviada, recibida o es una nota interna, vía, con quién, texto y estado. */
function formularioActualizacion(c, alGuardar) {
  const id = (x) => "act-" + c.id + "-" + x;
  const sentido = selector("ENVIADA", [["ENVIADA", "Enviada"], ["RECIBIDA", "Recibida"], ["NOTA", "Nota interna"]]);
  sentido.id = id("sentido");
  const via = selector(c.via, VIAS_COMUNICACION.map((v) => [v, v]));
  via.id = id("via");
  const quien = entrada(c.con_quien || "", { id: id("quien"), autocomplete: "off" });
  const opcionesEstado = c.estado === "PENDIENTE"
    ? [["", "Sigue pendiente de respuesta"], ["RESUELTA", "Resuelve la comunicación"]]
    : c.estado === "RESUELTA" ? [["PENDIENTE", "Reabre: queda pendiente de respuesta"], ["", "Sigue resuelta"]]
      : [["", "Sin cambios"], ["PENDIENTE", "Queda pendiente de respuesta"], ["RESUELTA", "Resuelve la comunicación"]];
  const estadoNuevo = selector(opcionesEstado[0][0], opcionesEstado);
  estadoNuevo.id = id("estado");
  const sinVia = () => { via.disabled = sentido.value === "NOTA"; quien.disabled = sentido.value === "NOTA"; };
  sentido.addEventListener("change", sinVia);
  const form = el("form", { clase: "formulario componer-comunicacion", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    const texto = document.getElementById(id("texto")).value.trim();
    if (!texto) { mostrarAviso("Escribí la actualización.", "error"); return; }
    const cuerpo = { version: c.version, fecha: document.getElementById(id("fecha")).value, sentido: sentido.value, via: via.value,
      con_quien: quien.value.trim(), texto, estado: estadoNuevo.value };
    if (await api("POST", "/api/comunicaciones/" + c.id + "/actualizaciones", cuerpo)) {
      mostrarAviso(cuerpo.estado === "RESUELTA" ? "Actualización agregada: comunicación resuelta." : "Actualización agregada.", "exito");
      alGuardar();
    }
  } },
  el("div", { clase: "grilla-comunicacion" },
    campoFormulario(id("fecha"), "Fecha", entrada(hoyIso(), { type: "date" })),
    campoFormulario(id("sentido"), "Tipo", sentido),
    campoFormulario(id("via"), "Vía", via),
    campoFormulario(id("quien"), "Con quién", quien)),
  el("div", { clase: "campo campo-ancho" }, el("label", { for: id("texto"), texto: "Actualización" }),
    el("textarea", { id: id("texto"), rows: "3", clase: "texto-normal", placeholder: "Qué pasó: respuesta, llamado, reclamo, novedad…" })),
  campoFormulario(id("estado"), "Estado de la comunicación", estadoNuevo),
  el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Agregar al hilo" }),
    el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => form.remove() })));
  return form;
}

function irAExpedienteComunicaciones(id) {
  expEstado.solapaInicial = "comunicaciones";
  abrirExpedienteDesdeOC(id, null);
}

/** Formulario para registrar una comunicación (fecha, vía, sentido, con quién, asunto, detalle y si queda pendiente). */
async function formularioComunicacion(opciones, alGuardar) {
  const hoy = hoyIso();
  let contactos = [];
  if (opciones.sap) {
    const ficha = await api("GET", "/api/proveedores/" + encodeURIComponent(opciones.sap));
    contactos = ficha ? ficha.contactos.filter((x) => x.activo) : [];
    limpiarAvisos();
  }
  const id = (c) => "com-" + (opciones.existente ? opciones.existente.id + "-" : "") + c;
  const lista = el("datalist", { id: id("quienes") }, ...contactos.map((x) => el("option", {
    value: x.nombre + (opciones.razon ? " (" + opciones.razon + ")" : "") })), ...DESTINOS_HABITUALES.map((d) => el("option", { value: d })));
  const previo = opciones.existente || null;
  const requiere = el("input", { type: "checkbox", id: id("requiere") });
  if (previo && previo.requiere_respuesta) requiere.checked = true;
  const urgente = el("input", { type: "checkbox", id: id("urgente") });
  if (previo && previo.urgente) urgente.checked = true;
  let mailElegido = null;
  const zonaMail = el("div", { clase: "mail-elegido" });
  const pintarMailElegido = () => {
    vaciar(zonaMail);
    if (!mailElegido) return;
    zonaMail.append(el("span", { clase: "filtro-etiqueta" },
      el("span", { texto: "✉ Vinculada al mail «" + mailElegido.asunto + "»" + (mailElegido.fecha ? " del " + fechaCorta(mailElegido.fecha) : "") }),
      el("button", { type: "button", clase: "filtro-quitar", "aria-label": "Quitar el mail", texto: "×",
        onclick: () => { mailElegido = null; pintarMailElegido(); } })));
  };
  const elegirMail = previo ? null : el("button", { type: "button", clase: "secundario", texto: "✉ Elegir un mail de Gmail…",
    onclick: () => abrirDialogoElegirMail({ sap: opciones.sap, textoBoton: "Usar este mail", alElegir: async (mail) => {
      const poner = (c, valor) => { const campo = document.getElementById(id(c)); if (campo) campo.value = valor; };
      if (mail.fecha) poner("fecha", mail.fecha);
      poner("via", "Mail");
      poner("sentido", mail.sentido);
      poner("quien", mail.sentido === "ENVIADA" ? mail.para : mail.de);
      poner("asunto", mail.asunto);
      poner("detalle", mail.texto);
      mailElegido = mail;
      pintarMailElegido();
      return true;
    } }) });
  const plazo = entrada(previo ? String(previo.plazo_dias) : "3", { id: id("plazo"), type: "number", min: "0", max: "90", inputmode: "numeric", clase: "entrada-corta" });
  const form = el("form", { clase: "panel formulario componer-comunicacion", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    const valor = (c) => document.getElementById(id(c)).value;
    const cuerpo = { fecha: valor("fecha"), via: valor("via"), sentido: valor("sentido"), con_quien: valor("quien").trim(),
      asunto: valor("asunto").trim(), detalle: valor("detalle").trim(), requiere_respuesta: requiere.checked,
      plazo_dias: Number(valor("plazo") || 3), expediente_id: opciones.expediente_id || null, sap: opciones.sap || null,
      urgente: urgente.checked };
    if (mailElegido) cuerpo.mail = { uid: mailElegido.uid, message_id: mailElegido.message_id };
    if (!cuerpo.asunto) { mostrarAviso("Escribí el asunto de la comunicación.", "error"); return; }
    if (previo) {
      const cambios = Object.fromEntries(["fecha", "via", "sentido", "con_quien", "asunto", "detalle", "requiere_respuesta", "plazo_dias", "urgente"]
        .map((k) => [k, cuerpo[k]]));
      if (await api("PUT", "/api/comunicaciones/" + previo.id, { version: previo.version, cambios })) {
        mostrarAviso("Comunicación guardada.", "exito");
        alGuardar();
      }
      return;
    }
    if (await api("POST", "/api/comunicaciones", cuerpo)) { mostrarAviso("Comunicación registrada.", "exito"); alGuardar(); }
  } },
  el("h4", { texto: previo ? "Editar comunicación" : "Nueva comunicación" }),
  elegirMail ? el("div", { clase: "acciones" }, elegirMail, zonaMail) : null,
  el("div", { clase: "grilla-comunicacion" },
    campoFormulario(id("fecha"), "Fecha", entrada(previo ? previo.fecha : hoy, { type: "date" })),
    campoFormulario(id("via"), "Vía", selector(previo ? previo.via : "Mail", VIAS_COMUNICACION.map((v) => [v, v]))),
    campoFormulario(id("sentido"), "Sentido", selector(previo ? previo.sentido : "RECIBIDA", [["RECIBIDA", "Recibida"], ["ENVIADA", "Enviada"]])),
    campoFormulario(id("quien"), "Con quién", entrada(previo ? previo.con_quien : "", { list: id("quienes"), autocomplete: "off",
      placeholder: contactos.length ? "Elegí un contacto o escribí" : "Proveedor, depósito, Nivel Central…" }))),
  lista,
  campoFormulario(id("asunto"), "Asunto", entrada(previo ? previo.asunto : "", { autocomplete: "off", placeholder: "Por ejemplo: ¿cuándo se paga la FC 759?" })),
  el("div", { clase: "campo campo-ancho" }, el("label", { for: id("detalle"), texto: "Detalle" }),
    el("textarea", { id: id("detalle"), rows: "3", clase: "texto-normal" }, previo ? previo.detalle : "")),
  el("div", { clase: "acciones" },
    el("div", { clase: "campo campo-casilla" }, requiere, el("label", { for: id("requiere"), texto: "Queda pendiente de respuesta: recordarme a los" })),
    plazo, el("span", { clase: "texto-suave", texto: "días, en Inicio" })),
  el("div", { clase: "acciones" },
    el("div", { clase: "campo campo-casilla" }, urgente, el("label", { for: id("urgente"), texto: "Urgente: va primero y, si queda pendiente, se recuerda en Inicio desde el primer día" }))),
  el("div", { clase: "acciones" }, el("button", { type: "submit", texto: previo ? "Guardar cambios" : "Guardar comunicación" }),
    el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => form.remove() })));
  return form;
}

/** Comunicaciones de un expediente o de un proveedor (o todas): línea de tiempo + «Nueva comunicación». */
async function panelComunicaciones(contenedor, opciones) {
  cargando(contenedor);
  const parametros = new URLSearchParams();
  if (opciones.expediente_id) parametros.set("expediente", opciones.expediente_id);
  else if (opciones.sap) parametros.set("sap", opciones.sap);
  if (opciones.estado) parametros.set("estado", opciones.estado);
  if (opciones.efector && opciones.efector !== "Ambos") parametros.set("efector", opciones.efector);
  const todas = await api("GET", "/api/comunicaciones?" + parametros.toString());
  if (!todas) { vaciar(contenedor); return; }
  const lista = opciones.soloUrgentes ? todas.filter((c) => c.urgente && (c.estado === "PENDIENTE" || c.estado === "REGISTRADA")) : todas;
  const recargar = () => { panelComunicaciones(contenedor, opciones); actualizarContadores(); if (opciones.alCambiar) opciones.alCambiar(); };
  const pendientes = lista.filter((c) => c.estado === "PENDIENTE").length;
  const zonaForm = el("div", {});
  const nueva = el("button", { type: "button", texto: "+ Nueva comunicación", onclick: async () => {
    if (zonaForm.firstChild) return;
    zonaForm.append(await formularioComunicacion(opciones, recargar));
    zonaForm.querySelector("input").focus();
  } });
  vaciar(contenedor, el("div", { clase: "panel" },
    el("div", { clase: "panel-titulo" }, el("h3", { texto: opciones.titulo || "Comunicaciones" }),
      pendientes ? el("span", { clase: "pastilla pastilla-aviso", texto: pendientes + " sin responder" }) : null,
      opciones.sinNueva ? null : nueva),
    zonaForm,
    lista.length ? el("ol", { clase: "linea-tiempo" }, ...lista.map((c) => itemComunicacion(c, { recargar, conContexto: opciones.conContexto })))
      : el("p", { clase: "texto-suave", texto: "Todavía no hay comunicaciones registradas." })));
}

// Pantalla Comunicaciones: todas, con filtro (sin responder / todas) y alta general (de un proveedor, sin expediente).
const comEstado = { filtro: "PENDIENTE" };

async function cargarComunicaciones() {
  const contenedor = document.getElementById("comunicaciones-contenido");
  estado.recargar = cargarComunicaciones;
  const zona = el("div", {});
  document.getElementById("com-nueva").onclick = () => nuevaComunicacionGeneral(zona);
  const filtros = barraLista([["PENDIENTE", "Sin responder"], ["URGENTE", "Urgentes"], ["", "Todas"], ["RESUELTA", "Resueltas"], ["ANULADA", "Anuladas"]],
    comEstado.filtro, (valor) => { comEstado.filtro = valor; cargarComunicaciones(); }, null, null, "Filtro de comunicaciones");
  const lista = el("div", {});
  vaciar(contenedor, zona, filtros, lista);
  const urgentes = comEstado.filtro === "URGENTE";
  panelComunicaciones(lista, { estado: urgentes ? "" : comEstado.filtro, soloUrgentes: urgentes, efector: estado.efector,
    conContexto: true, sinNueva: true,
    titulo: comEstado.filtro === "PENDIENTE" ? "Sin responder" : urgentes ? "Urgentes abiertas" : "Comunicaciones" });
}

/** «+ Nueva comunicación» general de un proveedor (sin expediente): primero se elige el proveedor. */
async function nuevaComunicacionGeneral(zona) {
  limpiarAvisos();
  const proveedores = (await api("GET", "/api/proveedores")) || [];
  const elegir = el("select", { id: "com-general-sap" }, el("option", { value: "", texto: "Elegí un proveedor…" }),
    ...proveedores.map((p) => el("option", { value: p.sap, texto: p.razon_social + " (SAP " + p.sap + ")" })));
  const formulario = el("div", {});
  vaciar(zona, el("div", { clase: "panel filtros-lista" },
    campoFormulario("com-general-sap", "Proveedor (comunicación general, sin expediente)", elegir),
    el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: () => vaciar(zona) })), formulario);
  elegir.addEventListener("change", async () => {
    if (!elegir.value) { vaciar(formulario); return; }
    const prov = proveedores.find((p) => p.sap === elegir.value);
    vaciar(formulario, await formularioComunicacion({ sap: elegir.value, razon: prov ? prov.razon_social : "" }, cargarComunicaciones));
  });
  elegir.focus();
}

// Pantalla Proveedores: lista con búsqueda y ficha (datos, contactos, OC, expedientes y comunicaciones).
const provEstado = { abierto: null, buscar: "" };

function abrirProveedor(sap) {
  provEstado.abierto = sap;
  mostrarPantalla("pantalla-proveedores", true);
}

async function cargarProveedores() {
  const contenedor = document.getElementById("proveedores-contenido");
  estado.recargar = cargarProveedores;
  modoFicha("pantalla-proveedores", Boolean(provEstado.abierto));
  notarLugar();
  if (provEstado.abierto) { await pintarFichaProveedor(contenedor, provEstado.abierto); return; }
  cargando(contenedor);
  const lista = await api("GET", "/api/proveedores?buscar=" + encodeURIComponent(provEstado.buscar));
  if (!lista) { vaciar(contenedor); return; }
  const buscar = entrada(provEstado.buscar, { id: "prov-buscar", type: "search", placeholder: "Razón social, SAP o CUIT", autocomplete: "off" });
  const abrirProv = (sap) => () => { provEstado.abierto = sap; cargarProveedores(); };
  const vistas = [["todos", "Todos", () => true], ["en_curso", "Con expedientes en curso", (p) => p.expedientes_en_curso > 0],
    ["consultas", "Con consultas pendientes", (p) => p.pendientes > 0]];
  const vista = vistas.find(([clave]) => clave === provEstado.vista) || vistas[0];
  const visibles = lista.filter(vista[2]);
  const filas = visibles.map((p) => filaLista(abrirProv(p.sap),
    celdaPrincipal(p.razon_social, "Abrir el proveedor " + p.razon_social, "SAP " + p.sap, abrirProv(p.sap)),
    el("td", { clase: "mono", texto: p.cuit || "—" }),
    el("td", { clase: "numero", texto: String(p.ocs) }),
    el("td", { clase: "numero", texto: p.expedientes_en_curso ? String(p.expedientes_en_curso) : "—" }),
    el("td", {}, p.pendientes ? el("span", { clase: "pastilla pastilla-aviso", texto: p.pendientes + " sin responder" }) : el("span", { clase: "texto-suave", texto: "—" })),
    el("td", { clase: "izq", texto: p.email || "—" })));
  vaciar(contenedor,
    el("form", { clase: "panel filtros-lista", novalidate: true, onsubmit: (e) => { e.preventDefault(); provEstado.buscar = buscar.value.trim(); cargarProveedores(); } },
      el("div", { clase: "campo campo-buscar" }, el("label", { for: "prov-buscar", texto: "Buscar" }), buscar),
      el("button", { type: "submit", texto: "Buscar" })),
    barraLista(vistas.map(([clave, texto, f]) => [clave, texto, lista.filter(f).length]), vista[0],
      (clave) => { provEstado.vista = clave; cargarProveedores(); }, cuentaDe(visibles.length, "proveedor", "proveedores"), null,
      "Vistas de proveedores"),
    visibles.length ? tablaLista([["Proveedor", "izq"], ["CUIT"], ["OC"], ["Expedientes en curso"], ["Comunicaciones"], ["Correo", "izq"]], filas)
      : el("p", { clase: "texto-suave", texto: "No hay proveedores en esta vista." }));
}

async function pintarFichaProveedor(contenedor, sap) {
  cargando(contenedor);
  const ficha = await api("GET", "/api/proveedores/" + encodeURIComponent(sap));
  if (!ficha) { provEstado.abierto = null; vaciar(contenedor); return; }
  const p = ficha.proveedor;
  const dato = (rotulo, ...valor) => el("div", { clase: "atributo" }, el("dt", { texto: rotulo }), el("dd", {}, ...valor));
  const recargar = () => pintarFichaProveedor(contenedor, sap);
  const editarDatos = el("form", { clase: "formulario", novalidate: true, hidden: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    const cambios = { cuit: document.getElementById("prov-cuit").value, email: document.getElementById("prov-email").value,
      notas: document.getElementById("prov-notas").value };
    if (await api("PUT", "/api/proveedores/" + encodeURIComponent(sap), { version: p.version, cambios })) { mostrarAviso("Datos guardados.", "exito"); recargar(); }
  } },
  campoFormulario("prov-cuit", "CUIT", entrada(p.cuit || "", { autocomplete: "off" })),
  campoFormulario("prov-email", "Mail", entrada(p.email || "", { type: "email", autocomplete: "off" })),
  el("div", { clase: "campo" }, el("label", { for: "prov-notas", texto: "Notas" }), el("textarea", { id: "prov-notas", rows: "3", clase: "texto-normal" }, p.notas || "")),
  el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar" })));
  const contactos = ficha.contactos.map((c) => el("li", { clase: "contacto" + (c.activo ? "" : " inactivo") },
    el("span", { clase: "iniciales", "aria-hidden": "true", texto: iniciales(c.nombre) }),
    el("div", {}, el("strong", { texto: c.nombre }), c.cargo ? el("span", { clase: "texto-suave", texto: " · " + c.cargo }) : null,
      el("div", { clase: "texto-suave", texto: [c.email, c.telefono].filter(Boolean).join(" · ") || "Sin datos de contacto" }),
      c.activo ? null : el("span", { clase: "pastilla pastilla-neutra", texto: "De baja" })),
    el("button", { type: "button", clase: "secundario boton-chico", texto: c.activo ? "Dar de baja" : "Reactivar", onclick: async () => {
      limpiarAvisos();
      if (await api("PUT", "/api/contactos/" + c.id, { version: c.version, activo: !c.activo })) recargar();
    } })));
  const nuevoContacto = el("form", { clase: "formulario grilla-comunicacion", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    limpiarAvisos();
    const cuerpo = Object.fromEntries(["nombre", "cargo", "email", "telefono"].map((c) => [c, document.getElementById("cto-" + c).value.trim()]));
    if (await api("POST", "/api/proveedores/" + encodeURIComponent(sap) + "/contactos", cuerpo)) { mostrarAviso("Contacto agregado.", "exito"); recargar(); }
  } },
  campoFormulario("cto-nombre", "Nombre", entrada("", { autocomplete: "off" })),
  campoFormulario("cto-cargo", "Cargo / área", entrada("", { autocomplete: "off" })),
  campoFormulario("cto-email", "Mail", entrada("", { type: "email", autocomplete: "off" })),
  campoFormulario("cto-telefono", "Teléfono", entrada("", { autocomplete: "off" })),
  el("div", { clase: "acciones" }, el("button", { type: "submit", clase: "secundario", texto: "+ Agregar contacto" })));
  const comunicaciones = el("div", {});
  vaciar(contenedor,
    el("div", { clase: "acciones registro-barra" }, el("button", { type: "button", clase: "secundario", texto: "‹ Volver a proveedores",
      onclick: () => { provEstado.abierto = null; cargarProveedores(); } })),
    el("div", { clase: "registro" },
      el("div", { clase: "registro-cuerpo" },
        el("div", { clase: "registro-cabecera" }, el("span", { clase: "registro-avatar", "aria-hidden": "true", texto: iniciales(p.razon_social) }),
          el("div", {}, el("h2", { texto: p.razon_social }), el("p", { clase: "texto-suave", texto: "SAP " + p.sap + (p.cuit ? " · CUIT " + p.cuit : "") }))),
        el("div", { clase: "tarjetas-resumen" },
          tarjetaResumen("Expedientes en curso", String(ficha.expedientes.filter((x) => !ESTADOS_TERMINADOS.has(x.estado)).length), ficha.expedientes.length + " en total"),
          tarjetaResumen("Órdenes de compra", String(ficha.ocs.length), ""),
          tarjetaResumen("Sin responder", String(ficha.comunicaciones.filter((c) => c.estado === "PENDIENTE").length), "comunicaciones"),
          tarjetaResumen("Contactos", String(ficha.contactos.filter((c) => c.activo).length), "")),
        comunicaciones,
        el("div", { clase: "panel" }, el("h3", { texto: "Expedientes" }), ficha.expedientes.length ? tablaExpedientesLista(ficha.expedientes, true)
          : el("p", { clase: "texto-suave", texto: "Sin expedientes." })),
        el("div", { clase: "panel" }, el("h3", { texto: "Órdenes de compra" }), ficha.ocs.length ? el("div", { clase: "tabla-desplazable" }, el("table", {},
          el("thead", {}, el("tr", {}, ...["OC", "Efector", "Objeto", "Vigencia"].map((t) => el("th", { scope: "col", clase: t === "Objeto" ? "izq" : null, texto: t })))),
          el("tbody", {}, ...ficha.ocs.map((o) => el("tr", { clase: "fila-clic", onclick: () => { ocEstado.ficha = { oc: { numero: o.numero } }; mostrarPantalla("pantalla-oc", true); } },
            el("td", { clase: "mono", texto: o.numero }), el("td", { texto: o.efector }), el("td", { clase: "izq", texto: o.objeto || "—" }),
            el("td", { texto: o.vig_desde ? fechaCorta(o.vig_desde) + " – " + fechaCorta(o.vig_hasta) : "—" })))))) : el("p", { clase: "texto-suave", texto: "Sin OC." }))),
      el("aside", { clase: "registro-lateral" },
        el("h3", { clase: "lateral-titulo" }, "Datos ", botonLapiz("Editar los datos del proveedor", () => { editarDatos.hidden = !editarDatos.hidden; })),
        el("dl", { clase: "atributos" }, dato("SAP", el("span", { clase: "mono", texto: p.sap })), dato("CUIT", p.cuit || "—"),
          dato("Mail", p.email || "—"), dato("Notas", p.notas || "—")),
        editarDatos,
        el("h3", { clase: "lateral-titulo", texto: "Contactos" }),
        ficha.contactos.length ? el("ul", { clase: "contactos" }, ...contactos) : el("p", { clase: "texto-suave", texto: "Sin contactos cargados." }),
        el("details", { clase: "detalle-controles" }, el("summary", { texto: "+ Agregar contacto" }), nuevoContacto))));
  panelComunicaciones(comunicaciones, { sap, razon: p.razon_social, titulo: "Comunicaciones con " + p.razon_social, conContexto: true });
}

/** Contadores del menú: alertas de Inicio, comunicaciones sin responder y expedientes en curso. */
async function actualizarContadores() {
  const [alertas, pendientes] = [await apiSilenciosa("/api/inicio/alertas"), await apiSilenciosa("/api/comunicaciones?estado=PENDIENTE")];
  const poner = (clave, n) => {
    const nodo = document.querySelector('[data-contador="' + clave + '"]');
    if (!nodo) return;
    nodo.hidden = !n;
    nodo.textContent = n ? String(n) : "";
  };
  if (alertas) poner("inicio", alertas.filter((a) => a.urgencia === 1).length);
  if (pendientes) poner("comunicaciones", pendientes.length);
  if (alertas) {
    const correo = alertas.find((a) => a.tipo === "oc_por_correo");
    poner("oc-correo", correo ? Number(correo.mensaje.split(" ")[0]) || 0 : 0);
  }
}

/** Pedido GET que no muestra errores (para los contadores del menú). */
async function apiSilenciosa(ruta) {
  pedidosSilenciosos += 1;
  try {
    return await api("GET", ruta);
  } finally {
    pedidosSilenciosos -= 1;
  }
}

/** Buscador del menú (Ctrl K): N° de expediente, N° de OC (45…), N° de factura o nombre de proveedor. */
async function buscarGlobal(evento) {
  evento.preventDefault();
  const campo = document.getElementById("buscar-global");
  const texto = campo.value.trim();
  if (!texto) return;
  limpiarAvisos();
  if (/^45\d{8}$/.test(texto)) { ocEstado.ficha = { oc: { numero: texto } }; mostrarPantalla("pantalla-oc", true); return; }
  if (/^\d{1,6}$/.test(texto)) { abrirExpedienteDesdeOC(Number(texto), null); return; }
  provEstado.abierto = null;
  provEstado.buscar = texto;
  mostrarPantalla("pantalla-proveedores", true);
}

document.addEventListener("DOMContentLoaded", arrancar);

let appIniciada = false;

function iniciarApp() {
  if (appIniciada) { if (estado.recargar) estado.recargar(); return; }
  appIniciada = true;
  iniciarEfector();
  iniciarImportar();
  iniciarExpedientes();
  iniciarCalendario();
  iniciarCentralizadas();
  iniciarNavegacion();
  document.getElementById("buscador-global").addEventListener("submit", buscarGlobal);
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); document.getElementById("buscar-global").focus(); }
  });
  actualizarContadores();
  setInterval(actualizarContadores, 5 * 60 * 1000);
}

// --- Servicios CASPH: autorizaciones de AySA y Edenor (dentro de Expedientes) ---------------

function pintarServiciosCasph() {
  const contenedor = document.getElementById("expedientes-servicios-casph");
  if (!contenedor) return;
  if (estado.efector === "HBI") { vaciar(contenedor); return; }
  if (contenedor.querySelector("details")) return; // conserva lo que se estaba cargando
  const hoy = new Date();
  const anterior = new Date(hoy.getFullYear(), hoy.getMonth() - 1, 1);
  const resultado = el("div", { id: "servicios-casph-resultado", "aria-live": "polite" });
  const formulario = el("form", { clase: "formulario filtros", novalidate: true, onsubmit: (e) => generarServicioCasph(e, resultado) },
    campoFormulario("casph-empresa", "Empresa", selector("AYSA", [["AYSA", "AySA (cloaca)"], ["EDENOR", "Edenor (energía eléctrica)"]])),
    campoFormulario("casph-factura", "N° de factura", entrada("", { autocomplete: "off", placeholder: "0001-00012345" })),
    campoFormulario("casph-importe", "Importe $", entrada("", { inputmode: "decimal", clase: "entrada-corta" })),
    campoFormulario("casph-mes", "Mes", selector(MESES[anterior.getMonth()], MESES.map((m) => [m, m]))),
    campoFormulario("casph-anio", "Año", entrada(String(anterior.getFullYear()), { inputmode: "numeric", clase: "entrada-corta" })),
    campoFormulario("casph-expediente", "Expediente (EX)", entrada("", { autocomplete: "off" })),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Generar autorización" })));
  vaciar(contenedor, el("details", { clase: "panel" },
    el("summary", { texto: "Servicios CASPH (AySA / Edenor)" }),
    formulario, resultado));
}

async function generarServicioCasph(evento, destino) {
  evento.preventDefault();
  limpiarAvisos();
  const centavos = pesosACentavos(document.getElementById("casph-importe").value);
  if (centavos === null || Number.isNaN(centavos)) { mostrarAviso("El importe no es válido.", "error"); return; }
  const anio = Number(document.getElementById("casph-anio").value.trim());
  if (!Number.isInteger(anio)) { mostrarAviso("El año no es válido.", "error"); return; }
  const empresa = document.getElementById("casph-empresa").value;
  const datos = await api("POST", "/api/textos/servicio-casph", {
    empresa,
    factura: document.getElementById("casph-factura").value.trim(),
    centavos,
    mes: document.getElementById("casph-mes").value,
    anio,
    expediente: document.getElementById("casph-expediente").value.trim(),
  });
  if (!datos) { vaciar(destino); return; }
  const nombre = empresa === "AYSA" ? "AySA" : "Edenor";
  vaciar(destino, bloqueTexto("Autorización de pago " + nombre, datos.parrafos.join("\n"), true));
}

// --- Modo servidor: ingreso, contraseña y usuarios ------------------------------------------------------------
// Con el programa instalado en el servidor, cada persona entra con su usuario. En la PC (modo local) no se ve nada de esto.

const sesionEstado = { modo: "local", usuario: null, roles: {} };

function esAdministradora() {
  return sesionEstado.modo === "local" || (sesionEstado.usuario && sesionEstado.usuario.rol === "ADMIN");
}

async function arrancar() {
  const sesion = await apiSilenciosa("/api/sesion");
  if (sesion) Object.assign(sesionEstado, { modo: sesion.modo, usuario: sesion.usuario, roles: sesion.roles || {}, minutos: sesion.minutos_inactividad });
  if (sesionEstado.modo === "servidor") {
    if (!sesionEstado.usuario) { mostrarIngreso(); return; }
    if (sesionEstado.usuario.debe_cambiar_clave) { mostrarCambioClave(true); return; }
    pintarUsuario();
  }
  iniciarApp();
}

/** Pantalla completa (ingreso o cambio de contraseña) que tapa el programa hasta terminar. */
function pantallaDeSesion(...hijos) {
  let capa = document.getElementById("capa-sesion");
  if (!capa) {
    capa = el("div", { id: "capa-sesion", clase: "capa-sesion" });
    document.body.append(capa);
  }
  document.body.classList.add("sin-sesion");
  vaciar(capa, el("div", { clase: "panel tarjeta-sesion", role: "dialog", "aria-modal": "true", "aria-labelledby": "titulo-sesion" },
    el("div", { clase: "sesion-marca" }, el("span", { clase: "menu-logo", "aria-hidden": "true" }), "Gestor de expedientes"),
    ...hijos));
  const primero = capa.querySelector("input");
  if (primero) primero.focus();
}

function cerrarPantallaDeSesion() {
  const capa = document.getElementById("capa-sesion");
  if (capa) capa.remove();
  document.body.classList.remove("sin-sesion");
}

function mensajeSesion(id) {
  return el("p", { id, clase: "sesion-error", role: "alert", hidden: true });
}

function mostrarMensajeSesion(id, texto) {
  const nodo = document.getElementById(id);
  if (!nodo) return;
  nodo.textContent = texto;
  nodo.hidden = !texto;
}

function mostrarIngreso(motivo) {
  sesionEstado.usuario = null;
  const formulario = el("form", { clase: "formulario", novalidate: true, onsubmit: ingresar },
    el("h1", { id: "titulo-sesion", texto: "Ingresar" }),
    motivo ? el("p", { clase: "texto-suave", texto: motivo }) : null,
    campoFormulario("ingreso-usuario", "Usuario", entrada("", { autocomplete: "username", autocapitalize: "none", spellcheck: "false" })),
    campoFormulario("ingreso-clave", "Contraseña", entrada("", { type: "password", autocomplete: "current-password" })),
    mensajeSesion("ingreso-error"),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Ingresar" })),
    el("p", { clase: "texto-suave nota-sesion", texto: "Si te olvidaste la contraseña o quedaste bloqueada, pedile a una administradora "
      + "que te la blanquee. Por seguridad, la sesión se cierra sola tras " + (sesionEstado.minutos || 30) + " minutos sin uso." }));
  pantallaDeSesion(formulario);
}

async function ingresar(evento) {
  evento.preventDefault();
  const usuario = document.getElementById("ingreso-usuario").value.trim();
  const clave = document.getElementById("ingreso-clave").value;
  if (!usuario || !clave) { mostrarMensajeSesion("ingreso-error", "Escribí tu usuario y tu contraseña."); return; }
  const boton = evento.target.querySelector("button[type=submit]");
  boton.disabled = true;
  const datos = await apiCrudo("POST", "/api/sesion/ingresar", { usuario, clave });
  boton.disabled = false;
  if (!datos.ok) {
    document.getElementById("ingreso-clave").value = "";
    mostrarMensajeSesion("ingreso-error", (datos && datos.error && datos.error.mensaje) || "No se pudo comunicar con el servidor.");
    return;
  }
  sesionEstado.usuario = datos.datos.usuario;
  if (sesionEstado.usuario.debe_cambiar_clave) { mostrarCambioClave(true); return; }
  entrarAlPrograma();
}

function entrarAlPrograma() {
  cerrarPantallaDeSesion();
  limpiarAvisos();
  pintarUsuario();
  iniciarApp();
}

/** Cambio de contraseña: obligatorio con la provisoria; si no, se puede cancelar. */
function mostrarCambioClave(obligatorio) {
  const formulario = el("form", { clase: "formulario", novalidate: true, onsubmit: (e) => cambiarClave(e, obligatorio) },
    el("h1", { id: "titulo-sesion", texto: "Cambiar la contraseña" }),
    obligatorio ? el("p", { clase: "texto-suave", texto: "Tu contraseña es provisoria: elegí una nueva para seguir." }) : null,
    campoFormulario("clave-actual", obligatorio ? "Contraseña provisoria" : "Contraseña actual",
      entrada("", { type: "password", autocomplete: "current-password" })),
    campoFormulario("clave-nueva", "Contraseña nueva", entrada("", { type: "password", autocomplete: "new-password" }),
      "Al menos 12 caracteres. Conviene una frase de varias palabras; no uses la misma que en otro lado."),
    campoFormulario("clave-repetida", "Repetila", entrada("", { type: "password", autocomplete: "new-password" })),
    mensajeSesion("clave-error"),
    el("div", { clase: "acciones" },
      el("button", { type: "submit", texto: "Guardar contraseña" }),
      obligatorio
        ? el("button", { type: "button", clase: "secundario", texto: "Salir", onclick: salir })
        : el("button", { type: "button", clase: "secundario", texto: "Cancelar", onclick: cerrarPantallaDeSesion })));
  pantallaDeSesion(formulario);
}

async function cambiarClave(evento, obligatorio) {
  evento.preventDefault();
  const actual = document.getElementById("clave-actual").value;
  const nueva = document.getElementById("clave-nueva").value;
  if (nueva !== document.getElementById("clave-repetida").value) {
    mostrarMensajeSesion("clave-error", "La contraseña nueva y la repetida no coinciden.");
    return;
  }
  const datos = await apiCrudo("POST", "/api/sesion/clave", { actual, nueva });
  if (!datos.ok) {
    if (datos && datos.error && datos.error.codigo === "sin_sesion") { mostrarIngreso(datos.error.mensaje); return; }
    mostrarMensajeSesion("clave-error", (datos && datos.error && datos.error.mensaje) || "No se pudo comunicar con el servidor.");
    return;
  }
  sesionEstado.usuario = datos.datos.usuario;
  entrarAlPrograma();
  mostrarAviso("Contraseña cambiada." + (obligatorio ? "" : " Se cerraron tus otras sesiones abiertas."), "exito");
}

async function salir() {
  await apiCrudo("POST", "/api/sesion/salir", {});
  location.reload();
}

/** Quién está usando el programa, al pie del menú, con «Cambiar contraseña» y «Salir». */
function pintarUsuario() {
  const usuario = sesionEstado.usuario;
  if (!usuario) return;
  document.body.classList.toggle("rol-consulta", usuario.rol === "CONSULTA");
  const menu = document.querySelector("nav.menu");
  let caja = document.getElementById("menu-usuario");
  if (!caja) { caja = el("div", { id: "menu-usuario", clase: "menu-usuario" }); menu.append(caja); }
  vaciar(caja,
    el("p", { clase: "menu-usuario-nombre", texto: usuario.nombre }),
    el("p", { clase: "menu-usuario-rol", texto: usuario.nombre_usuario + " · " + usuario.rol_nombre }),
    el("div", { clase: "menu-usuario-acciones" },
      el("button", { type: "button", clase: "secundario", texto: "Contraseña", title: "Cambiar la contraseña", onclick: () => mostrarCambioClave(false) }),
      el("button", { type: "button", clase: "secundario", texto: "Salir", title: "Cerrar la sesión", onclick: salir })));
  if (usuario.rol === "CONSULTA" && !document.getElementById("aviso-consulta")) {
    document.querySelector(".barra-arriba").append(el("span", { id: "aviso-consulta", clase: "pastilla pastilla-neutra",
      texto: "Solo consulta: podés ver y exportar, no cambiar datos" }));
  }
}

// --- Configuración en el servidor ------------------------------------------------------------------------------

async function cargarConfiguracionServidor(contenedor) {
  const base = await api("GET", "/api/base/estado");
  if (!base) { vaciar(contenedor); return; }
  const copia = el("div", { clase: "panel" },
    el("h2", { clase: "titulo-chico", texto: "Copias de seguridad" }),
    el("p", { id: "conf-ultimo-backup", texto: base.ultimo_backup ? "Última copia: " + base.ultimo_backup : "Todavía no hay copias de seguridad." }),
    el("p", { id: "conf-backup-diario", clase: "texto-suave", texto: base.ultimo_backup_diario
      ? "Copia diaria (en el servidor, carpeta «diarios»): " + base.ultimo_backup_diario : "Todavía no hay copia diaria." }),
    sesionEstado.usuario.rol === "CONSULTA" ? null
      : el("div", { clase: "acciones" }, el("button", { type: "button", texto: "Copia de seguridad ahora", onclick: copiaManual })));
  if (!esAdministradora()) {
    vaciar(contenedor, copia, el("div", { clase: "panel" },
      el("p", { clase: "texto-suave", texto: "Los usuarios, el correo y los parámetros compartidos los maneja una administradora." })));
    return;
  }
  const datos = await api("GET", "/api/parametros");
  if (!datos) { vaciar(contenedor, copia); return; }
  confEstado.parametros = datos.parametros;
  confEstado.versiones = datos.versiones;
  const parametros = el("form", { clase: "panel formulario", novalidate: true, onsubmit: guardarParametros },
    el("h2", { clase: "titulo-chico", texto: "Parámetros compartidos" }),
    ...CAMPOS_PARAMETROS.map((campo) => campoFormulario(campo.id, campo.etiqueta,
      entrada(valorParaCampo(campo, leerRuta(datos.parametros[campo.clave], campo.ruta)),
        Object.assign({ autocomplete: "off" }, campo.tipo === "entero" ? { inputmode: "numeric", clase: "entrada-corta" } : {})),
      campo.ayuda)),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Guardar parámetros" })));
  const usuarios = el("div", { clase: "panel", id: "conf-usuarios" }, el("p", { texto: "Cargando usuarios…" }));
  const accesos = el("details", { clase: "panel", id: "conf-accesos", ontoggle: (e) => { if (e.target.open) cargarAccesos(); } },
    el("summary", { texto: "Ingresos recientes (quién entró, desde qué PC, intentos fallidos)" }),
    el("div", { id: "conf-accesos-tabla" }));
  vaciar(contenedor, usuarios, copia, accesos, panelCorreo(), panelAreas(datos.parametros, datos.versiones), parametros);
  pintarEstadoCorreo();
  cargarUsuarios();
}

async function cargarUsuarios() {
  const contenedor = document.getElementById("conf-usuarios");
  if (!contenedor) return;
  const datos = await api("GET", "/api/usuarios");
  if (!datos) return;
  const opcionesRol = Object.entries(datos.roles);
  const filas = datos.usuarios.map((u) => {
    const rol = selector(u.rol, opcionesRol);
    rol.setAttribute("aria-label", "Rol de " + u.nombre_usuario);
    rol.disabled = !u.activo;
    const estadoUsuario = !u.activo ? ["De baja", "neutra"] : u.bloqueado ? ["Bloqueado", "error"]
      : u.debe_cambiar_clave ? ["Clave provisoria", "aviso"] : ["Activo", "exito"];
    return el("tr", {},
      el("td", { clase: "izq" }, el("strong", { texto: u.nombre_usuario })),
      el("td", { clase: "izq", texto: u.nombre }),
      el("td", {}, rol),
      el("td", {}, el("span", { clase: "pastilla pastilla-" + estadoUsuario[1], texto: estadoUsuario[0] })),
      el("td", { texto: u.ultimo_ingreso ? formatoFechaHora(u.ultimo_ingreso) : "Nunca" }),
      el("td", {}, el("div", { clase: "acciones acciones-fila" },
        u.activo ? el("button", { type: "button", clase: "secundario", texto: "Guardar rol",
          onclick: () => editarUsuario(u, { rol: rol.value }, "Rol guardado.") }) : null,
        u.activo ? el("button", { type: "button", clase: "secundario", texto: "Blanquear contraseña",
          onclick: () => blanquearClave(u) }) : null,
        u.bloqueado ? el("button", { type: "button", clase: "secundario", texto: "Desbloquear", onclick: () => desbloquearUsuario(u) }) : null,
        el("button", { type: "button", clase: "secundario", texto: u.activo ? "Dar de baja" : "Reactivar",
          onclick: () => editarUsuario(u, { activo: !u.activo }, u.activo ? "Usuario dado de baja." : "Usuario reactivado.",
            u.activo ? "¿Dar de baja a " + u.nombre + "? No va a poder ingresar (su historial se conserva)." : null) }))));
  });
  const nuevo = el("form", { clase: "formulario filtros", novalidate: true, onsubmit: crearUsuario },
    campoFormulario("usuario-nuevo", "Usuario", entrada("", { autocomplete: "off", autocapitalize: "none", placeholder: "nombre.apellido" })),
    campoFormulario("usuario-nombre", "Nombre y apellido", entrada("", { autocomplete: "off" })),
    campoFormulario("usuario-rol", "Rol", selector("CONTABLE", opcionesRol)),
    el("div", { clase: "acciones" }, el("button", { type: "submit", texto: "Agregar usuario" })));
  vaciar(contenedor,
    el("h2", { clase: "titulo-chico", texto: "Usuarios" }),
    el("p", { clase: "texto-suave", texto: "Administradora: todo, también usuarios y configuración. Contable: trabaja con expedientes, "
      + "OC, entregas e importaciones. Solo consulta: ve y exporta, no cambia nada. Los usuarios no se borran: se dan de baja." }),
    el("div", { id: "usuario-clave-temporal" }),
    el("div", { clase: "tabla-desplazable" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["Usuario", "Nombre", "Rol", "Estado", "Último ingreso", "Acciones"].map((t) =>
        el("th", { scope: "col", clase: claseColumna(t), texto: t })))),
      el("tbody", {}, ...filas))),
    el("h3", { clase: "titulo-chico", texto: "Agregar un usuario" }),
    nuevo);
}

/** La contraseña provisoria se muestra una sola vez: la administradora se la pasa a la persona en mano (no por mail). */
function mostrarClaveTemporal(usuario) {
  vaciar(document.getElementById("usuario-clave-temporal"), el("div", { clase: "mensaje mensaje-exito mensaje-columna", role: "status" },
    el("p", { texto: "Contraseña provisoria de " + usuario.nombre_usuario + " (se muestra una sola vez; dásela en persona, "
      + "no por mail ni chat; al ingresar le va a pedir que la cambie):" }),
    el("code", { clase: "clave-temporal", texto: usuario.clave_temporal })));
}

async function crearUsuario(evento) {
  evento.preventDefault();
  limpiarAvisos();
  const datos = await api("POST", "/api/usuarios", {
    nombre_usuario: document.getElementById("usuario-nuevo").value.trim(),
    nombre: document.getElementById("usuario-nombre").value.trim(),
    rol: document.getElementById("usuario-rol").value,
  });
  if (!datos) return;
  await cargarUsuarios();
  mostrarClaveTemporal(datos);
}

async function editarUsuario(usuario, cambios, mensaje, confirmacion) {
  if (confirmacion && !window.confirm(confirmacion)) return;
  limpiarAvisos();
  const datos = await api("PUT", "/api/usuarios/" + usuario.id, Object.assign({ version: usuario.version }, cambios));
  if (!datos) return;
  await cargarUsuarios();
  mostrarAviso(mensaje, "exito");
}

async function blanquearClave(usuario) {
  if (!window.confirm("¿Blanquear la contraseña de " + usuario.nombre + "? Se le cierra la sesión y va a tener que entrar con una provisoria.")) return;
  limpiarAvisos();
  const datos = await api("POST", "/api/usuarios/" + usuario.id + "/blanquear", { version: usuario.version });
  if (!datos) return;
  await cargarUsuarios();
  mostrarClaveTemporal(datos);
}

async function desbloquearUsuario(usuario) {
  limpiarAvisos();
  if (!await api("POST", "/api/usuarios/" + usuario.id + "/desbloquear", {})) return;
  await cargarUsuarios();
  mostrarAviso("Usuario desbloqueado.", "exito");
}

const RESULTADOS_ACCESO = { INGRESO: "Ingresó", FALLIDO: "Intento fallido", BLOQUEADO: "Rechazado (bloqueado)", SALIDA: "Salió",
  DESBLOQUEO: "Desbloqueado", CAMBIO_CLAVE: "Cambió la contraseña" };

async function cargarAccesos() {
  const destino = document.getElementById("conf-accesos-tabla");
  cargando(destino);
  const datos = await api("GET", "/api/accesos");
  if (!datos) { vaciar(destino); return; }
  vaciar(destino, tabla(["Fecha", "Usuario", "PC (IP)", "Resultado", "Detalle"], datos.accesos.map((a) =>
    [formatoFechaHora(a.fecha), a.nombre_usuario, a.ip, RESULTADOS_ACCESO[a.resultado] || a.resultado, a.detalle])));
}
