// Las opciones de un título, un capítulo o una temporada, y añadirlas.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { idioma } from "./comun.js";
import { comoVa, descargas, enCurso, pidiendo, queTrae } from "./descargas.js";
import { aviso, cap, cuadrado, deHash, deId, est, nombre, num, paso, trae } from "./pantalla.js";
import { elegirVersion, SUBS_ES } from "./seguir.js";
import { dondeVa, serie, volver } from "./titulos.js";
import { cargar as cargarProveedores } from "./proveedores.js";

let packs = localStorage.getItem("medios-packs") !== "0";  // si salen temporadas completas al pedir un episodio

/** En qué se oye, solo con los idiomas que interesan (o todos, si se están viendo todos), y qué hay de los subtítulos. */
function marcas(o, mios) {
  const audio = mios ? o.audio.filter((k) => mios.includes(k)) : o.audio;
  const [txt, cls] = SUBS_ES[o.subs_es] || [];
  return [
    ...(audio.length ? audio.map((k) => o.dudoso && (k === "es" || k === "lat")
      ? el("span", { class: "badge warn", title: "Solo lo dicen las banderas del proveedor: pueden ser los subtítulos" }, `¿${idioma(k)}?`)
      : el("span", { class: "badge ok" }, idioma(k))) : [el("span", { class: "badge" }, "no dice el idioma")]),
    txt ? el("span", { class: `badge ${cls}`, title: o.subs_por ? `Lo confirma ${o.subs_por}` : "Según lo que publica el proveedor" },
      o.subs_por ? `${txt} (${o.subs_por})` : txt) : null];
}

function tamano(o, peli) {
  if (!o.tamano) return "tamaño desconocido";
  // En un pack, casi todos dicen lo que ocupa el episodio, no lo que se va a bajar
  return o.pack && o.tamano_de === "archivo" ? `${fmtBytes(o.tamano)} ${peli ? "esta película" : "por episodio"}` : fmtBytes(o.tamano);
}

/** Qué se puede hacer con una opción: [[texto, lo que se manda], …]. Con una sola, no se pregunta. */
function maneras(o, r, t) {
  const { temporada: s, episodio: e, faltan } = r, peli = t.tipo === "movie";
  const suyas = deId(t.id)?.descargas || [];
  const suya = suyas.filter((d) => !suyas.some((x) => x.sustituye === d.hash)).find((d) => peli || e != null && d.episodios?.length === 1 && trae(d, s, e));
  const ya = deHash(o.hash);  // esta misma: de un pack, aún se pueden pedir los capítulos que no se bajaron
  if (ya && (!o.pack || peli)) return [];
  const solo = o.pack && !peli && e != null && !(ya && trae(ya, s, e)) ? { solo: "este" } : null;
  const out = [];
  if (!ya && suya && (!o.pack || solo)) out.push(["¿Remplazar?", { ...solo, cambiar: suya.hash }]);
  if (!o.pack) return out.length ? out : [["Descargar", {}]];
  if (peli) return [...out, ["Bajar todas las películas del pack", { pack: true }]];
  if (solo && !out.length) out.push([`Solo el ${num(s, e)}`, solo]);
  const puede = faltan.filter((n) => !o.tramo || (n >= o.tramo[0] && n <= o.tramo[1]));
  const emitidos = e == null ? r.emitidos : 0;
  if (puede.length > (e != null ? 1 : 0) && puede.length !== emitidos) out.push([`Los ${puede.length} que me faltan`.replace("Los 1 que me faltan", "El que me falta"), { solo: "faltan" }]);
  if (ya) return out;
  return [...out, [o.tramo ? `Del ${o.tramo[0]} al ${o.tramo[1]}` : o.pack === "varias" ? "Todas las temporadas" : "La temporada entera", { pack: true }]];
}

function opcion(o, r, t, mios) {
  const episodio = r.episodio, peli = t.tipo === "movie";
  const datos = [tamano(o, peli), o.seeds == null ? "seeds desconocidos" : `${o.seeds} ${o.seeds === 1 ? "seed" : "seeds"}`, o.proveedores.join(", ")];
  const elige = el("div", { class: "med-acciones", hidden: true });
  async function anade(cuerpo) {
    btn.disabled = true;
    elige.hidden = true;
    try {
      const x = await api("/api/medios/anadir", { method: "POST", body: { opcion: o.opcion, ...cuerpo } });
      btn.textContent = "✓";
      btn.title = "Añadido";
      toast(`En qBittorrent, en ${x.carpeta}`);
      descargas();
    } catch (e) {
      btn.disabled = false;
      toast(e.message, true);
    }
  }
  let seguro = null;  // el botón está preguntando si se remplaza: vuelve solo a como estaba
  const pregunta = (txt) => {
    clearTimeout(seguro);
    seguro = txt ? setTimeout(() => pregunta(null), 6000) : null;
    btn.classList.toggle("med-cuadrado", !txt);
    btn.textContent = txt || "↓";
    btn.title = txt || "Descargar";
    btn.setAttribute("aria-label", btn.title);
  };
  const btn = cuadrado("↓", "Descargar", () => {
    const ms = maneras(o, r, t);
    if (ms.length === 1 && ms[0][1].cambiar) {
      if (!seguro) return pregunta(ms[0][0]);
      pregunta(null);
    }
    // Si lo que hay viene en un pack con más capítulos, no se puede quitar solo ese: se avisa de que quedarán los dos
    const pack = episodio != null && !ms.some(([, c]) => c.cambiar) ? (deId(t.id)?.descargas || []).find((d) => d.hash !== o.hash && d.pack && trae(d, r.temporada, episodio)) : null;
    if (ms.length === 1 && !(peli && o.pack) && !pack) return anade(ms[0][1]);
    if (pack && ms[0][0] === "Descargar") ms[0][0] = "Descargar igualmente";
    elige.replaceChildren(pack ? el("p", { class: "small med-ojo" }, `Este capítulo ya lo tienes dentro de un pack${pack.episodios ? ` de ${cap(pack.episodios.length)}` : ""}. El pack no se puede remplazar por uno suelto: tendrás los dos.`) : "", ...ms.map(([txt, cuerpo], i) => el("button", { class: `btn btn-sm ${i ? "" : "btn-primary"}`, onclick: () => anade(cuerpo) }, txt)));
    elige.hidden = !elige.hidden;
    return null;
  });
  const sello = el("span", { class: "badge med-mio", hidden: true });
  const li = el("li", {},
    el("div", { class: "med-nombre" }, o.nombre),
    el("div", { class: "med-pie" }, el("div", { class: "med-marcas" }, sello,
      el("span", { class: "badge" }, o.calidad === "cam" ? "grabada en cine" : o.calidad || "calidad desconocida"),
      o.pack ? el("span", { class: "badge warn" }, o.tramo ? `episodios ${o.tramo.join(" a ")}` : o.pack === "varias" ? (peli ? "varias películas" : "varias temporadas") : "temporada completa") : null,
      marcas(o, mios), o.pega ? el("span", { class: "badge warn", title: "Por tus preferencias no se elegiría sola" }, o.pega) : null), btn), elige,
    el("span", { class: "muted small mono" }, datos.join(" · ")));
  /** Si es la que se tiene, o la que está bajando, que se vea. */
  li.refresca = () => {
    const d = deHash(o.hash);
    li.classList.toggle("mia", !!d);
    sello.hidden = !d;
    btn.hidden = !!d && !maneras(o, r, t).length;
    if (d) sello.textContent = `${d.done && !pidiendo.has(d.hash) ? "✓ Descargado" : `⬇ ${comoVa(d)}`}${o.pack && !peli ? `: ${queTrae(d)}` : ""}`;
    else if (btn.title === "Añadido") { btn.disabled = false; btn.textContent = "↓"; btn.title = "Descargar"; }
  };
  return li;
}

/** La lista de opciones, que se refresca con las descargas. */
function listaOpciones(r, t, mios) {
  const ul = el("ul", { class: "med-ops" }, r.opciones.map((o) => opcion(o, r, t, mios)));
  ul.refresca = () => { for (const li of ul.children) li.refresca(); };
  return ul;
}

function quien(ps) {
  const mal = ps.filter((p) => !p.ok);
  if (!mal.length) return null;
  return el("details", { class: "med-quien small muted" },
    el("summary", {}, `${ps.length - mal.length} de ${ps.length} proveedores han contestado`),
    el("ul", {}, mal.map((p) => el("li", {}, `${p.nombre}: ${p.error}`))));
}

function porEpisodios(t, r) {
  const s = r.temporada, panel = el("div", { class: "med-seguir", hidden: true });
  const eps = r.faltan.map((e) => [s, e]);
  const btn = el("button", { class: "btn", onclick: () => abre() }, `Descargar capítulo a capítulo (${eps.length})`);
  const cierra = () => { panel.hidden = true; btn.hidden = false; };
  function abre() {
    btn.hidden = true;
    panel.hidden = false;
    elegirVersion(t, { panel, atras: r.opciones.length ? cierra : null, faltan: eps, idioma: est.lengua, solo: true, seguir: async ({ elegidas }, dicho) => {
      try {
        const x = await api("/api/medios/temporada", { method: "POST", body: { id: t.id, temporada: s, elegidas } });
        if (x.fallos.length) toast(`No se ha podido añadir ${x.fallos.join(". ")}`, true);
        else toast(dicho);
        await descargas();
        paso("", async () => serie(t, s));
      } catch (e) {
        toast(e.message, true);
        abre();
      }
    } });
  }
  if (!eps.length) return null;
  if (!r.opciones.length) abre();  // no hay ningún pack: es lo único que se puede hacer
  return el("div", {}, btn, panel);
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
      const on = !todos && v === est.lengua;
      return el("button", { class: `seg-btn ${on ? "active" : ""}`, "aria-pressed": String(on), onclick: () => { est.lengua = v; otra({}); } }, txt);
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

export function verOpciones(t, temporada, episodio, { limite = 5, todos = false } = {}) {
  const otra = (x) => verOpciones(t, temporada, episodio, { limite, ...x });
  const q = new URLSearchParams({ tipo: t.tipo, id: t.id, idioma: est.lengua, todos, packs, limite });
  if (temporada != null) q.set("temporada", temporada);
  if (episodio != null) q.set("episodio", episodio);
  return paso("Preguntando a los proveedores…", async () => {
    const [r] = await Promise.all([api(`/api/medios/opciones?${q}`), descargas()]);
    cargarProveedores(false);  // cada búsqueda dice cómo contesta cada uno
    const entera = t.tipo === "series" && episodio == null;
    const que = temporada == null ? "" : entera ? ` · ${temporada ? `temporada ${temporada}` : "especiales"}` : ` · ${temporada}x${String(episodio).padStart(2, "0")}`;
    const atras = t.tipo === "movie" ? volver()
      : el("button", { class: "btn btn-sm", onclick: () => paso("", async () => serie(t, temporada)) }, "← Temporadas");
    const mios = todos ? null : r.idiomas;
    const idiomaPedido = est.lengua ? `en ${est.lengua === "es" ? "español" : idioma(est.lengua)}` : "en tus idiomas";
    return [
      el("div", { class: "med-cab" }, atras, el("b", {}, nombre(r.titulo) + que)),
      dondeVa(t, t.carpeta || r.carpeta),
      filtros(r, episodio, todos, otra),
      enCurso(t, temporada, episodio, r.emitidos),
      r.tengo && !(deId(t.id)?.descargas || []).some((d) => t.tipo === "movie" || trae(d, temporada, episodio)) ? el("p", { class: "med-ya small" }, entera ? "✓ Ya tienes esta temporada." : t.tipo === "movie" ? "✓ Ya tienes esta película." : "✓ Ya tienes este capítulo.") : null,
      sueltos(r, t, todos),
      r.opciones.length ? listaOpciones(r, t, mios)
        : aviso(`No hay ${entera ? "ningún torrent con la temporada entera" : "ninguna opción"}${todos ? "" : ` ${idiomaPedido}`}${!packs && r.packs ? ", salvo temporadas completas" : ""}.${entera && r.faltan.length ? " Puedes bajarla capítulo a capítulo, de la misma versión:" : ""}`),
      r.total > r.opciones.length ? el("div", { class: "med-pie" }, aviso(`Las ${r.opciones.length} mejores de ${r.total}.`),
        limite < 50 ? el("button", { class: "btn btn-sm", onclick: () => otra({ limite: 50, todos }) }, "Ver más") : null) : null,
      r.otros_idiomas ? el("div", { class: "med-pie" }, aviso(todos ? "Viendo también otros idiomas." : `${r.otros_idiomas} más en otros idiomas.`),
        el("button", { class: "btn btn-sm", onclick: () => otra({ todos: !todos }) }, todos ? "Ocultar" : "Mostrar")) : null,
      entera ? porEpisodios(t, r) : null,
      quien(r.proveedores)];
  });
}
