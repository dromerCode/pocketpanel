// Buscar un título, elegir qué bajar y mandarlo a qBittorrent.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { watchJob } from "/js/ui.js";
import { idioma, luz, resumen } from "./comun.js";
import { cargar as cargarProveedores, montar, tmdb } from "./proveedores.js";

const $ = (id) => document.getElementById(id);
let tipo = "todo";
let perfil = "auto";   // auto | doblaje | vos
let repetir = null;    // vuelve a pedir las opciones que se están viendo (al cambiar de idioma)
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
  repetir = null;
  pinta(nodos);
}

/** Hace `fn` y pinta lo que devuelva, salvo que mientras tanto se haya pedido otra cosa. */
async function paso(espera, fn) {
  const mio = ++turno;
  repetir = null;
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

function lista() {
  if (!resultados.length) return aviso("No hay nada con ese nombre. Prueba con el título original.");
  return [populares ? el("h2", { class: "section-title" }, "Populares ahora") : null,
    el("ul", { class: "med-titulos" }, resultados.map((t) => el("li", {},
      el("button", { class: "med-titulo", title: t.titulo, onclick: () => abrir(t) }, cartel(t), el("b", {}, t.titulo),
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
  return paso("Cargando temporadas…", async () => serie(await api(`/api/medios/titulo/series/${t.id}`)));
}

function serie(t) {
  if (!t.temporadas.length) return [volver(), aviso("Cinemeta no tiene los episodios de esta serie.")];
  const eps = el("div", { class: "med-eps" });
  const sel = el("select", { "aria-label": "Temporada" }, t.temporadas.map((s) =>
    el("option", { value: s.temporada }, s.temporada ? `Temporada ${s.temporada}` : "Especiales")));
  const pon = () => {
    const s = t.temporadas.find((x) => x.temporada === Number(sel.value));
    eps.replaceChildren(
      el("button", { class: "btn", onclick: () => verOpciones(t, s.temporada) }, `Temporada entera (${s.episodios.length})`),
      ...s.episodios.map((e) => el("button", { class: "med-ep", disabled: !e.emitido, onclick: () => verOpciones(t, s.temporada, e.episodio) },
        el("b", { class: "mono" }, String(e.episodio)), el("span", {}, e.titulo || `Episodio ${e.episodio}`),
        e.emitido ? null : el("span", { class: "muted small" }, "sin emitir"))));
  };
  sel.onchange = pon;
  pon();
  return [el("div", { class: "med-cab" }, volver(), el("b", {}, nombre(t)), sel),
    t.perfil ? aviso(`En automático, ${porque(t.perfil)}`) : null, eps].filter(Boolean);
}

/* ---------- Opciones ---------- */

const PERFIL = { doblaje: "Doblaje", vos: "VO + subs" };

/** «VO + subs: anime», para que se sepa qué se ha elegido y por qué. */
const porque = (p) => (p.manual ? `${PERFIL[p.id]}, elegido a mano (${p.motivo})` : `${PERFIL[p.id]}: ${p.motivo}`);

const GRUPO = { solo_ingles: "solo inglés", doblaje: "doblada", otro: "otro idioma" };

function marcas(o) {
  return [
    GRUPO[o.grupo] ? el("span", { class: "badge warn" }, GRUPO[o.grupo]) : null,
    o.necesita_subs ? el("span", { class: "badge warn" }, "necesita subs") : null,
    o.necesita_subs === null ? el("span", { class: "badge" }, "puede traer subs en español") : null];
}

function tamano(o, peli) {
  if (!o.tamano) return "tamaño desconocido";
  // En un pack, casi todos dicen lo que ocupa el episodio, no lo que se va a bajar
  return o.pack && o.tamano_de === "archivo" ? `${fmtBytes(o.tamano)} ${peli ? "esta película" : "por episodio"}` : fmtBytes(o.tamano);
}

function opcion(o, episodio, peli) {
  const datos = [tamano(o, peli), o.seeds == null ? "seeds desconocidos" : `${o.seeds} ${o.seeds === 1 ? "seed" : "seeds"}`, o.proveedores.join(", ")];
  const btn = el("button", { class: "btn btn-sm btn-primary", onclick: async () => {
    if (o.pack && (peli || episodio != null)
      && !confirm(`Este torrent es un pack: se descargará entero, no solo ${peli ? "la película" : "el episodio"} que has elegido.\n\n¿Añadirlo?`)) return;
    btn.disabled = true;
    try {
      const r = await api("/api/medios/anadir", { method: "POST", body: { opcion: o.opcion, pack: !!o.pack } });
      btn.textContent = "✓ Añadido";
      toast(`En qBittorrent, en ${r.carpeta}`);
      setTimeout(descargas, 1500);
    } catch (e) {
      btn.disabled = false;
      toast(e.message, true);
    }
  } }, "Descargar");
  return el("li", {},
    el("div", { class: "med-nombre" }, o.nombre),
    el("div", { class: "med-marcas" },
      el("span", { class: "badge" }, o.calidad === "cam" ? "grabada en cine" : o.calidad || "calidad desconocida"),
      o.pack ? el("span", { class: "badge warn" }, o.pack === "varias" ? (peli ? "varias películas" : "varias temporadas") : "temporada completa") : null,
      o.idiomas.map((k) => el("span", { class: "badge ok" }, idioma(k))),
      ...marcas(o),
      o.subs.length ? el("span", { class: "badge" }, `subs: ${o.subs.map(idioma).join(", ")}`) : null),
    el("div", { class: "med-pie" }, el("span", { class: "muted small mono" }, datos.join(" · ")), btn));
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
      const { tarea } = await api("/api/medios/temporada", { method: "POST", body: { id: t.id, temporada, perfil } });
      watchJob(`/api/medios/tareas/${tarea}`, `${t.titulo}, temporada ${temporada}`,
        { ok: ["Terminado", true], failed: ["No se ha añadido nada", false] }, descargas);
    } catch (e) {
      toast(e.message, true);
    }
  } }, "Añadir episodio a episodio");
}

function verOpciones(t, temporada, episodio, limite = 5) {
  const q = new URLSearchParams({ tipo: t.tipo, id: t.id, perfil, limite });
  if (temporada != null) q.set("temporada", temporada);
  if (episodio != null) q.set("episodio", episodio);
  const p = paso("Preguntando a los proveedores… Si hay uno parado, tarda lo que tarde en arrancar.", async () => {
    const r = await api(`/api/medios/opciones?${q}`);
    cargarProveedores(false);  // cada búsqueda dice cómo contesta cada uno
    const entera = t.tipo === "series" && episodio == null;
    const que = temporada == null ? "" : entera ? ` · temporada ${temporada}` : ` · ${temporada}x${String(episodio).padStart(2, "0")}`;
    const atras = t.tipo === "movie" ? volver()
      : el("button", { class: "btn btn-sm", onclick: () => ir(serie(t)) }, "← Episodios");
    return [
      el("div", { class: "med-cab" }, atras, el("b", {}, nombre(r.titulo) + que)),
      aviso(porque(r.perfil)),
      r.opciones.length ? el("ul", { class: "med-ops" }, r.opciones.map((o) => opcion(o, episodio, t.tipo === "movie")))
        : aviso(entera ? "No hay ningún pack con la temporada entera." : "No hay ninguna opción."),
      r.total > r.opciones.length ? el("div", { class: "med-pie" }, aviso(`Las ${r.opciones.length} mejores de ${r.total}.`),
        limite < 50 ? el("button", { class: "btn btn-sm", onclick: () => verOpciones(t, temporada, episodio, 50) }, "Ver más") : null) : null,
      entera ? porEpisodios(t, temporada) : null,
      quien(r.proveedores)];
  });
  repetir = () => verOpciones(t, temporada, episodio, limite);
  return p;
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
  $("med-descargas").replaceChildren(nodo);
}

/* ---------- Tarjeta de Estado ---------- */

export async function loadCard() {
  try {
    const d = await api("/api/medios/estado");
    $("med-card").replaceChildren(...(d.proveedores.length ? d.proveedores.map((p) => el("li", {}, luz(p),
      el("span", { class: "ellipsis" }, p.nombre),
      el("span", { class: "muted small mono" }, p.contenedor === "parado" ? "en reposo" : p.ms != null ? `${p.ms} ms` : "")))
      : [el("li", { class: "muted small" }, "Elige dónde buscar →")]));
    $("med-card-sub").textContent = d.proveedores.length ? resumen(d.consumo) : "";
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
  $("med-perfil").onclick = (e) => {
    const b = e.target.closest("[data-perfil]");
    if (!b) return;
    perfil = b.dataset.perfil;
    for (const x of $("med-perfil").children) x.classList.toggle("active", x === b);
    repetir?.();
  };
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
