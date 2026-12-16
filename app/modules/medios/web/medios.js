// Buscar un título, elegir qué bajar y mandarlo a qBittorrent.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { openModuleSettings } from "/js/modules.js";
import { watchJob } from "/js/ui.js";
import { idioma, luz } from "./comun.js";
import { cargar as cargarProveedores, montar, tmdb } from "./proveedores.js";

const $ = (id) => document.getElementById(id);
let tipo = "todo";
let lengua = "";       // ver solo las de un idioma de los ajustes; vacío: todos ellos
let packs = localStorage.getItem("medios-packs") !== "0";  // si salen temporadas completas al pedir un episodio
let turno = 0;      // la última búsqueda manda: lo que llegue tarde de otra se ignora
let timer = null;
let resultados = [];
let populares = false;   // lo que hay en `resultados`: lo más visto, o lo que se ha buscado

const pinta = (...n) => $("med-body").replaceChildren(...n.flat().filter(Boolean));
const aviso = (t, bad = false) => el("p", { class: bad ? "form-error" : "muted small" }, t);
const nombre = (t) => (t.anio ? `${t.titulo} (${t.anio})` : t.titulo);

/** Vuelve a algo que ya se tenía, sin esperar a nada. */
function ir(nodos) {
  turno++;
  pinta(nodos);
}

/** Hace `fn` y pinta lo que devuelva, salvo que mientras tanto se haya pedido otra cosa. */
async function paso(espera, fn) {
  const mio = ++turno;
  pinta(aviso(espera));
  try {
    const nodos = await fn();
    if (mio === turno) pinta(nodos);
  } catch (e) {
    if (mio === turno && e.message !== "no autenticado") pinta(aviso(e.message, true), resultados.length ? volver() : null);
  }
}

/* ---------- Títulos ---------- */

function cartel(t) {
  if (!/^https:\/\//.test(t.poster || "")) return el("span", { class: "med-poster" }, "▷");
  const img = el("img", { class: "med-poster", src: t.poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
  img.onerror = () => img.replaceWith(el("span", { class: "med-poster" }, "▷"));
  return img;
}

/** Un botón cuadrado con un icono; `texto` es lo que hace. */
const cuadrado = (icono, texto, onclick, disabled = false) =>
  el("button", { class: "btn btn-primary med-cuadrado", "aria-label": texto, title: texto, onclick, disabled }, icono);

/** Pregunta qué hay ya de esos títulos y lo pinta donde toque. Llega después: no hace esperar a nada. */
function loQueTengo(ids, pinta_) {
  const mio = turno;
  api(`/api/medios/tengo?ids=${ids.join(",")}`).then((hay) => { if (mio === turno) pinta_(hay); }).catch(() => {});
}

function lista() {
  if (!resultados.length) return aviso("No hay nada con ese nombre. Prueba con el título original.");
  const sellos = new Map(resultados.map((t) => [t.id, el("span", { class: "med-sello", hidden: true })]));
  loQueTengo([...sellos.keys()], (hay) => {
    for (const [id, x] of Object.entries(hay)) {
      const n = x === true ? 0 : Object.values(x).flat().length;
      sellos.get(id).textContent = n ? `✓ ${n} cap.` : "✓ la tienes";
      sellos.get(id).hidden = false;
    }
  });
  return [populares ? el("h2", { class: "section-title" }, "Populares ahora") : null,
    el("ul", { class: "med-titulos" }, resultados.map((t) => el("li", {},
      el("button", { class: "med-titulo", title: t.titulo, onclick: () => abrir(t) }, cartel(t), sellos.get(t.id), el("b", {}, t.titulo),
        el("span", { class: "muted small" }, [t.anio, t.tipo === "movie" ? "película" : "serie"].filter(Boolean).join(" · "))))))];
}

const volver = () => el("button", { class: "btn btn-sm", onclick: () => ir(lista()) }, populares ? "← Populares" : "← Resultados");

function verPopulares() {
  resultados = [];
  populares = true;
  return paso("Cargando lo más visto…", async () => {
    resultados = (await api(`/api/medios/populares?tipo=${tipo}`)).resultados;
    return lista();
  });
}

function buscar(q) {
  resultados = [];
  populares = false;
  return paso("Buscando…", async () => {
    resultados = (await api(`/api/medios/buscar?q=${encodeURIComponent(q)}&tipo=${tipo}`)).resultados;
    return lista();
  });
}

function abrir(t) {
  if (t.tipo === "movie") return verOpciones(t);
  return paso("Cargando temporadas…", async () => {
    const [s] = await Promise.all([api(`/api/medios/titulo/series/${t.id}`), siguiendo()]);
    return serie(s);
  });
}

/* ---------- Series que se siguen ---------- */

let seguidas = [];
const siguiendo = async () => { seguidas = (await api("/api/medios/seguidas")).series; };

function seguir(t) {
  const si = seguidas.some((s) => s.id === t.id);
  return el("button", { class: `btn btn-sm ${si ? "" : "btn-primary"}`, "aria-pressed": String(si),
    title: si ? "Dejar de seguirla" : "Descargar solos los capítulos que salgan desde ahora", onclick: async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        await api(`/api/medios/seguidas/${t.id}`, si ? { method: "DELETE" } : { method: "PUT", body: { idioma: lengua } });
        toast(si ? `Ya no sigues ${t.titulo}` : "Los capítulos que salgan desde ahora se descargarán solos");
        await siguiendo();
      } catch (err) {
        toast(err.message, true);
      }
      btn.replaceWith(seguir(t));
      descargas();
    } }, si ? "✓ Siguiendo" : "+ Seguir");
}

function listaSeguidas() {
  if (!seguidas.length) return null;
  const dia = (s) => new Date(s * 1000).toLocaleDateString("es-ES", { day: "numeric", month: "short" });
  return [el("h2", { class: "section-title" }, "Series que sigues"), el("ul", { class: "med-bajando" }, seguidas.map((s) => el("li", { class: "med-seguida" },
    el("button", { class: "med-temp-t", onclick: () => { ver("buscar"); abrir({ id: s.id, tipo: "series" }); } }, el("span", { class: "med-prov-n" }, el("b", {}, s.titulo),
      el("span", { class: "muted small" }, [s.buscando?.length ? `buscando ${s.buscando.join(", ")}` : null,
        s.proximo ? `${s.proximo.episodio} el ${dia(s.proximo.cuando)}` : s.buscando?.length ? null : "sin capítulos anunciados",
        s.idioma ? `en ${s.idioma === "es" ? "español" : idioma(s.idioma)}` : null].filter(Boolean).join(" · ")))),
    el("button", { class: "icon-btn", "aria-label": `Dejar de seguir ${s.titulo}`, title: "Dejar de seguirla", onclick: async () => {
      if (!confirm(`¿Dejar de seguir ${s.titulo}? Lo descargado no se toca.`)) return;
      await api(`/api/medios/seguidas/${s.id}`, { method: "DELETE" }).catch((e) => toast(e.message, true));
      descargas();
    } }, "✕"))))];
}

/** Las temporadas, una debajo de otra; al pulsar una se abre con sus episodios y se cierra la que hubiera. */
function serie(t, abierta = t.temporadas.length === 1 ? t.temporadas[0].temporada : null) {
  if (!t.temporadas.length) return [volver(), aviso("Cinemeta no tiene los episodios de esta serie.")];
  const filas = t.temporadas.map((s) => {
    const titulo = s.temporada ? `Temporada ${s.temporada}` : "Especiales";
    const eps = el("div", { class: "med-eps" }, s.episodios.map((e) => el("button", { class: "med-ep", disabled: !e.emitido, onclick: () => verOpciones(t, s.temporada, e.episodio) },
      el("b", { class: "mono" }, String(e.episodio)), el("span", {}, e.titulo || `Episodio ${e.episodio}`),
      el("span", { class: "med-ya", "data-ep": e.episodio, hidden: true, title: "Ya lo tienes" }, "✓"),
      e.emitido ? null : el("span", { class: "muted small" }, "sin emitir"))));
    const cuenta = el("span", { class: "muted small" }, s.episodios.length === 1 ? "1 episodio" : `${s.episodios.length} episodios`);
    const abre = el("button", { class: "med-temp-t", onclick: () => pon(abre.getAttribute("aria-expanded") === "true" ? null : s.temporada) },
      el("span", { class: "med-flecha", "aria-hidden": "true" }, "›"), el("b", {}, titulo), cuenta);
    return { n: s.temporada, abre, eps, cuenta, total: s.episodios.length, nodo: el("section", { class: "med-temp" },
      el("div", { class: "med-temp-cab" }, abre,
        cuadrado("↓", `Descargar entera: ${titulo}`, () => verOpciones(t, s.temporada), !s.episodios.some((e) => e.emitido))), eps) };
  });
  function pon(n) {
    for (const f of filas) {
      f.eps.hidden = f.n !== n;
      f.abre.setAttribute("aria-expanded", String(f.n === n));
    }
  }
  pon(abierta);
  loQueTengo([t.id], (hay) => {
    for (const f of filas) {
      const mios = (hay[t.id]?.[f.n] || []).map((n) => f.eps.querySelector(`[data-ep="${n}"]`)).filter(Boolean);
      for (const x of mios) x.hidden = false;
      if (mios.length) f.cuenta.textContent = mios.length >= f.total ? `✓ ${f.total} episodios` : `tienes ${mios.length} de ${f.total}`;
      if (mios.length) f.cuenta.classList.add("med-ya");
    }
  });
  return [el("div", { class: "med-cab" }, volver(), el("b", {}, nombre(t)), seguir(t)), el("div", { class: "med-temps" }, filas.map((f) => f.nodo))];
}

/* ---------- Opciones ---------- */

const SUBS_ES = { si: ["✓ subs en español", "ok"], quiza: ["puede traer subs en español", ""], no: ["sin subs en español", "warn"],
  no_dice: ["no dice si trae subs", ""] };

/** En qué se oye, solo con los idiomas que interesan (o todos, si se están viendo todos), y qué hay de los subtítulos. */
function marcas(o, mios) {
  const audio = mios ? o.audio.filter((k) => mios.includes(k)) : o.audio;
  const [txt, cls] = SUBS_ES[o.subs_es] || [];
  return [
    ...(audio.length ? audio.map((k) => el("span", { class: "badge ok" }, idioma(k))) : [el("span", { class: "badge" }, "no dice el idioma")]),
    txt ? el("span", { class: `badge ${cls}`, title: o.subs_por ? `Lo confirma ${o.subs_por}` : "Según lo que publica el proveedor" },
      o.subs_por ? `${txt} (${o.subs_por})` : txt) : null];
}

function tamano(o, peli) {
  if (!o.tamano) return "tamaño desconocido";
  // En un pack, casi todos dicen lo que ocupa el episodio, no lo que se va a bajar
  return o.pack && o.tamano_de === "archivo" ? `${fmtBytes(o.tamano)} ${peli ? "esta película" : "por episodio"}` : fmtBytes(o.tamano);
}

function opcion(o, episodio, peli, mios) {
  const datos = [tamano(o, peli), o.seeds == null ? "seeds desconocidos" : `${o.seeds} ${o.seeds === 1 ? "seed" : "seeds"}`, o.proveedores.join(", ")];
  const btn = cuadrado("↓", "Descargar", async () => {
    if (o.pack && (peli || episodio != null)
      && !confirm(`Este torrent es un pack: se descargará entero, no solo ${peli ? "la película" : "el episodio"} que has elegido.\n\n¿Añadirlo?`)) return;
    btn.disabled = true;
    try {
      const r = await api("/api/medios/anadir", { method: "POST", body: { opcion: o.opcion, pack: !!o.pack } });
      btn.textContent = "✓";
      btn.title = "Añadido";
      toast(`En qBittorrent, en ${r.carpeta}`);
      setTimeout(descargas, 1500);
    } catch (e) {
      btn.disabled = false;
      toast(e.message, true);
    }
  });
  return el("li", {},
    el("div", { class: "med-nombre" }, o.nombre),
    el("div", { class: "med-pie" }, el("div", { class: "med-marcas" },
      el("span", { class: "badge" }, o.calidad === "cam" ? "grabada en cine" : o.calidad || "calidad desconocida"),
      o.pack ? el("span", { class: "badge warn" }, o.pack === "varias" ? (peli ? "varias películas" : "varias temporadas") : "temporada completa") : null,
      o.raro ? el("span", { class: "badge warn", title: "El nombre no se parece al título: puede que el proveedor se haya equivocado" }, "parece otro título") : null,
      marcas(o, mios)), btn),
    el("span", { class: "muted small mono" }, datos.join(" · ")));
}

function quien(ps) {
  const mal = ps.filter((p) => !p.ok);
  if (!mal.length) return null;
  return el("details", { class: "med-quien small muted" },
    el("summary", {}, `${ps.length - mal.length} de ${ps.length} proveedores han contestado`),
    el("ul", {}, mal.map((p) => el("li", {}, `${p.nombre}: ${p.error}`))));
}

function porEpisodios(t, temporada) {
  return el("button", { class: "btn", onclick: async () => {
    if (!confirm(`Se buscará cada episodio de la temporada ${temporada} y se añadirá la mejor opción de cada uno, sin preguntar.\n\n¿Seguir?`)) return;
    try {
      const { tarea } = await api("/api/medios/temporada", { method: "POST", body: { id: t.id, temporada, idioma: lengua } });
      watchJob(`/api/medios/tareas/${tarea}`, `${t.titulo}, temporada ${temporada}`,
        { ok: ["Terminado", true], failed: ["No se ha añadido nada", false] }, descargas);
    } catch (e) {
      toast(e.message, true);
    }
  } }, "Añadir episodio a episodio");
}

/** Qué idioma ver y si salen las temporadas completas. Cambiarlo no vuelve a preguntar a los proveedores. */
function filtros(r, episodio, todos, otra) {
  const seg = [["", "Todos"]];
  for (const k of r.idiomas) {
    const [v, txt] = ["es", "lat"].includes(k) ? ["es", "Español"] : [k, idioma(k)[0].toUpperCase() + idioma(k).slice(1)];
    if (!seg.some(([x]) => x === v)) seg.push([v, txt]);
  }
  return el("div", { class: "med-filtros" },
    seg.length > 2 ? el("div", { class: "seg", role: "group", "aria-label": "Idioma" }, seg.map(([v, txt]) => {
      const on = !todos && v === lengua;
      return el("button", { class: `seg-btn ${on ? "active" : ""}`, "aria-pressed": String(on), onclick: () => { lengua = v; otra({}); } }, txt);
    })) : null,
    r.packs ? el("div", { class: "chips" }, el("button", { class: packs ? "on" : "", "aria-pressed": String(packs), onclick: () => {
      packs = !packs;
      localStorage.setItem("medios-packs", packs ? "1" : "0");
      otra({ todos });
    } }, `Temporadas completas (${r.packs})`)) : null);
}

/** Si hay subtítulos sueltos en español por si el vídeo no los trae. Llega después: no hace esperar a la lista. */
function sueltos(r, t, todos) {
  const p = el("p", { class: "muted small", hidden: true });
  if (r.perfil.idioma_original === "es" || (r.perfil.id !== "vos" && !todos)) return p;  // doblado no hacen falta
  const q = new URLSearchParams({ tipo: t.tipo, id: t.id });
  if (r.temporada != null) q.set("temporada", r.temporada);
  if (r.episodio != null) q.set("episodio", r.episodio);
  api(`/api/medios/hay-subtitulos?${q}`).then((s) => {
    p.hidden = false;
    if (!s.activo) {
      if (r.perfil.id === "vos") p.replaceChildren("Para añadir los subtítulos que falten, enciende OpenSubtitles en ", el("a", { class: "link", href: "#medios/proveedores" }, "Proveedores"), ".");
      return;
    }
    const solos = s.solos ? " Si el vídeo no los trae, se añaden al terminar la descarga." : "";
    p.textContent = !s.hay ? "OpenSubtitles no tiene subtítulos en español: elige una opción que ya los traiga."
      : s.de === 1 ? `OpenSubtitles tiene subtítulos en español.${solos}`
        : `OpenSubtitles tiene subtítulos en español para ${s.hay === s.de ? "todos los episodios" : `${s.hay} de ${s.de} episodios`}.${solos}`;
  }).catch(() => {});
  return p;
}

function verOpciones(t, temporada, episodio, { limite = 5, todos = false } = {}) {
  const otra = (x) => verOpciones(t, temporada, episodio, { limite, ...x });
  const q = new URLSearchParams({ tipo: t.tipo, id: t.id, idioma: lengua, todos, packs, limite });
  if (temporada != null) q.set("temporada", temporada);
  if (episodio != null) q.set("episodio", episodio);
  return paso("Preguntando a los proveedores…", async () => {
    const r = await api(`/api/medios/opciones?${q}`);
    cargarProveedores(false);  // cada búsqueda dice cómo contesta cada uno
    const entera = t.tipo === "series" && episodio == null;
    const que = temporada == null ? "" : entera ? ` · ${temporada ? `temporada ${temporada}` : "especiales"}` : ` · ${temporada}x${String(episodio).padStart(2, "0")}`;
    const atras = t.tipo === "movie" ? volver()
      : el("button", { class: "btn btn-sm", onclick: () => ir(serie(t, temporada)) }, "← Temporadas");
    const mios = todos ? null : r.idiomas;
    const idiomaPedido = lengua ? `en ${lengua === "es" ? "español" : idioma(lengua)}` : "en tus idiomas";
    return [
      el("div", { class: "med-cab" }, atras, el("b", {}, nombre(r.titulo) + que)),
      filtros(r, episodio, todos, otra),
      r.tengo ? el("p", { class: "med-ya small" }, entera ? "✓ Ya tienes esta temporada." : t.tipo === "movie" ? "✓ Ya tienes esta película." : "✓ Ya tienes este capítulo.") : null,
      sueltos(r, t, todos),
      r.opciones.length ? el("ul", { class: "med-ops" }, r.opciones.map((o) => opcion(o, episodio, t.tipo === "movie", mios)))
        : aviso(`No hay ${entera ? "ningún pack con la temporada entera" : "ninguna opción"}${todos ? "" : ` ${idiomaPedido}`}${!packs && r.packs ? ", salvo temporadas completas" : ""}.`),
      r.total > r.opciones.length ? el("div", { class: "med-pie" }, aviso(`Las ${r.opciones.length} mejores de ${r.total}.`),
        limite < 50 ? el("button", { class: "btn btn-sm", onclick: () => otra({ limite: 50, todos }) }, "Ver más") : null) : null,
      r.otros_idiomas ? el("div", { class: "med-pie" }, aviso(todos ? "Viendo también otros idiomas." : `${r.otros_idiomas} más en otros idiomas.`),
        el("button", { class: "btn btn-sm", onclick: () => otra({ todos: !todos }) }, todos ? "Ocultar" : "Mostrar")) : null,
      entera ? porEpisodios(t, temporada) : null,
      quien(r.proveedores)];
  });
}

/* ---------- Descargas ---------- */

const SUBS = { pendiente: ["comprobando subs", ""], bajados: ["subs añadidos", "ok"], incluidos: ["con subs en español", "ok"],
  faltan: ["sin subs en español", "warn"], error: ["subs sin comprobar", "bad"] };

/** Cómo van los subtítulos de una descarga terminada y, si faltan, un botón para volver a mirar. */
function subs(d) {
  const [txt, cls] = SUBS[d.subs?.estado] || [];
  if (!d.done || !txt) return null;
  const otra = ["pendiente", "faltan", "error"].includes(d.subs.estado) && d.subs.detalle;
  return el("div", { class: "med-marcas" }, el("span", { class: `badge ${cls}` }, txt),
    d.subs.detalle ? el("span", { class: "muted small" }, d.subs.detalle) : null,
    otra ? el("button", { class: "btn btn-sm", onclick: async (e) => {
      e.target.disabled = true;
      try {
        await api("/api/medios/subtitulos", { method: "POST", body: { hash: d.hash } });
        toast("Se vuelven a mirar en menos de un minuto");
      } catch (err) {
        toast(err.message, true);
      }
      descargas();
    } }, "Volver a mirar") : null);
}

async function descargas() {
  let nodo;
  await siguiendo().catch(() => {});
  try {
    const ts = (await api("/api/medios/descargas")).descargas;
    nodo = !ts.length ? aviso("Aquí sale lo que añadas desde el indexador.")
      : el("ul", { class: "med-bajando" }, ts.slice(0, 20).map((d) => {
        const pct = Math.round(d.progress * 100);
        return el("li", {}, el("span", { class: "med-nombre" }, d.name),
          d.done ? null : el("div", { class: "bar" }, el("i", { style: `width:${pct}%` })),
          el("span", { class: "muted small mono" }, d.done ? "completado" : `${pct}%${d.paused ? " · en pausa" : ` · ↓ ${fmtBytes(d.dl)}/s`}`), subs(d));
      }));
  } catch (e) {
    if (e.message === "no autenticado") return;
    nodo = aviso(e.message, true);
  }
  $("med-seguidas").replaceChildren(...(listaSeguidas() || []).flat());
  $("med-descargas").replaceChildren(nodo);
}

/* ---------- Tarjeta de Estado ---------- */

export async function loadCard() {
  try {
    const d = await api("/api/medios/estado");
    $("med-card").replaceChildren(...(d.proveedores.length ? d.proveedores.map((p) => el("li", {}, luz(p),
      el("span", { class: "ellipsis" }, p.nombre),
      el("span", { class: "muted small mono" }, p.ms != null ? `${p.ms} ms` : "")))
      : [el("li", { class: "muted small" }, "Elige dónde buscar →")]));
  } catch (e) {
    if (e.message !== "no autenticado") $("med-card").replaceChildren(el("li", { class: "muted small" }, e.message));
  }
}

/* ---------- Vista ---------- */

/** En el móvil va una cosa cada vez; en una pantalla ancha se ve todo y esto no hace nada. */
function ver(que) {
  $("med-cols").dataset.ver = que;
  for (const x of $("med-ver").children) x.classList.toggle("active", x.dataset.ver === que);
}

function pedir(q) {
  $("med-q").value = q;
  ver("buscar");
  buscar(q);
}

export function init() {
  montar($("med-provs"));
  $("med-cols").after(tmdb());
  $("med-ver").onclick = (e) => { const b = e.target.closest("[data-ver]"); if (b) ver(b.dataset.ver); };
  $("med-q").oninput = (e) => { if (!e.target.value && !populares) verPopulares(); };  // al vaciarlo, vuelta al principio
  $("med-card-form").onsubmit = (e) => {
    e.preventDefault();
    const i = e.target.querySelector("input");
    if (i.value.trim()) location.hash = `#medios/buscar/${encodeURIComponent(i.value.trim())}`;
    i.value = "";
  };
  $("med-form").onsubmit = (e) => {
    e.preventDefault();
    const q = $("med-q").value.trim();
    if (q) buscar(q);
  };
  $("med-tipo").onclick = (e) => {
    const b = e.target.closest("[data-tipo]");
    if (!b) return;
    tipo = b.dataset.tipo;
    for (const x of $("med-tipo").children) x.classList.toggle("active", x === b);
    if ($("med-q").value.trim()) $("med-form").requestSubmit();
    else verPopulares();
  };
  $("med-ajustes").onclick = () => openModuleSettings("medios");
}

export function show(args = []) {
  if (args[0]) history.replaceState(null, "", "#medios");  // que «atrás» no repita la búsqueda
  if (args[0] === "buscar" && args[1]) pedir(decodeURIComponent(args[1]));
  else if (!turno) verPopulares();
  if (args[0] === "proveedores") {
    ver("proveedores");
    $("med-provs").scrollIntoView({ block: "nearest" });
  }
  cargarProveedores();
  descargas();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) descargas(); }, 5000);
}

export function hide() {
  clearInterval(timer);
  timer = null;
}
