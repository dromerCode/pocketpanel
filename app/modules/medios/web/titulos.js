// Buscar un título, lo más visto y las temporadas de una serie.
import { api, el, toast } from "/js/api.js";
import { comoVa, descargas } from "./descargas.js";
import { verOpciones } from "./opciones.js";
import { $, aviso, cap, cuadrado, deId, dia, est, estrecho, ir, loQueTengo, nombre, num, paso, temp, trae, ver } from "./pantalla.js";
import { seguir } from "./seguir.js";

export function cartel(t) {
  if (!/^https:\/\//.test(t.poster || "")) return el("span", { class: "med-poster" }, "▷");
  const img = el("img", { class: "med-poster", src: t.poster, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
  img.onerror = () => img.replaceWith(el("span", { class: "med-poster" }, "▷"));
  return img;
}

function lista() {
  if (!est.resultados.length) return aviso("No hay nada con ese nombre. Prueba con el título original.");
  const sellos = new Map(est.resultados.map((t) => [t.id, el("span", { class: "med-sello", hidden: true })]));
  loQueTengo([...sellos.keys()], (hay) => {
    for (const [id, x] of Object.entries(hay)) {
      const n = x === true ? 0 : Object.values(x).flat().length;
      sellos.get(id).textContent = n ? `✓ ${n} cap.` : "✓ la tienes";
      sellos.get(id).hidden = false;
    }
  });
  return [est.populares ? el("h2", { class: "section-title" }, "Populares ahora") : null,
    el("ul", { class: "med-titulos" }, est.resultados.map((t) => el("li", {},
      el("button", { class: "med-titulo", title: t.titulo, onclick: () => abrir(t) }, cartel(t), sellos.get(t.id), el("b", {}, t.titulo),
        el("span", { class: "muted small" }, [t.anio, t.tipo === "movie" ? "película" : "serie"].filter(Boolean).join(" · "))))))];
}

export function volver() {
  const abajo = est.deDescargas && estrecho();
  return el("button", { class: "btn btn-sm", onclick: () => {
    if (abajo) ver("descargas");
    est.deDescargas = false;
    if (est.resultados.length) ir(lista());
    else verPopulares();
  } }, abajo ? "← Descargas" : est.populares || !est.resultados.length ? "← Populares" : "← Resultados");
}

export function verPopulares() {
  est.deDescargas = false;
  return paso(est.resultados.length ? "" : "Cargando lo más visto…", async () => {
    est.populares = true;
    est.resultados = (await api(`/api/medios/populares?tipo=${est.tipo}`)).resultados;
    return lista();
  });
}

export function buscar(q) {
  est.deDescargas = false;
  return paso("", async () => {  // mientras se escribe, se queda lo que hubiera: sin parpadeos
    const r = (await api(`/api/medios/buscar?q=${encodeURIComponent(q)}&tipo=${est.tipo}`)).resultados;
    if (q !== $("med-q").value.trim()) return lista();  // ya se ha escrito otra cosa
    est.resultados = r;
    est.populares = false;
    return lista();
  });
}

export function abrir(t) {
  if (t.tipo === "movie") return verOpciones(t);
  return paso("Cargando temporadas…", async () => {
    const [x] = await Promise.all([api(`/api/medios/titulo/series/${t.id}`), descargas()]);
    return serie(x);
  });
}

/** En qué carpeta se guarda un título, si el anime va aparte. Se sabe por sus etiquetas, y se puede cambiar. `c`: la de /titulo
 *  o /opciones; se actualiza aquí, para que valga al volver. */
export function dondeVa(t, c) {
  if (!c) return null;
  const caja = el("div", { class: "med-donde" });
  let moviendo = false;
  async function pon(anime) {
    if (moviendo || c.anime === anime) return;
    moviendo = true;
    pinta_();
    try {
      const r = await api(`/api/medios/carpeta/${t.tipo}/${t.id}`, { method: "PUT", body: { anime } });
      Object.assign(c, r.carpeta);
      toast(r.movidas ? `Irá a ${c.nombres[+anime]}. Lo que tenías se está moviendo` : `Irá a ${c.nombres[+anime]}`);
    } catch (e) {
      toast(e.message, true);
    }
    moviendo = false;
    pinta_();
  }
  const pinta_ = () => caja.replaceChildren(
    el("span", { class: `small ${c.anime == null ? "med-ojo" : "muted"}` }, c.anime == null ? "No está claro si es anime. Elige la carpeta:" : "Se guarda en"),
    el("div", { class: "seg", role: "group", "aria-label": "Carpeta" }, c.nombres.map((n, i) => el("button", { class: `seg-btn ${c.anime === !!i ? "active" : ""}`,
      "aria-pressed": String(c.anime === !!i), disabled: moviendo, onclick: () => pon(!!i) }, n))));
  pinta_();
  return caja;
}

/** La temporada que se está bajando o siguiendo: es la que se abre. */
function laSuya(t) {
  const v = deId(t.id), d = v?.descargas.find((x) => !x.done) || v?.descargas[0];
  return v?.siguiendo?.temporadas.at(-1) ?? d?.episodios?.[0][0] ?? d?.temporada ?? null;
}

/** Las temporadas, una debajo de otra; al pulsar una se abre con sus episodios y se cierra la que hubiera. */
export function serie(t, abierta = t.temporadas.length === 1 ? t.temporadas[0].temporada : laSuya(t)) {
  if (!t.temporadas.length) return [volver(), aviso("Cinemeta no tiene los episodios de esta serie.")];
  const filas = t.temporadas.map((s) => {
    const titulo = temp(s.temporada);
    const filasEp = new Map(s.episodios.map((e) => [e.episodio, el("span", { class: "muted small" })]));
    const eps = el("div", { class: "med-eps" }, s.episodios.map((e) => el("button", { class: "med-ep", disabled: !e.emitido, onclick: () => verOpciones(t, s.temporada, e.episodio) },
      el("b", { class: "mono" }, String(e.episodio)), el("span", {}, e.titulo || `Episodio ${e.episodio}`), filasEp.get(e.episodio))));
    const cuenta = el("span", { class: "muted small" });
    const abre = el("button", { class: "med-temp-t", onclick: () => pon(abre.getAttribute("aria-expanded") === "true" ? null : s.temporada) },
      el("span", { class: "med-flecha", "aria-hidden": "true" }, "›"), el("b", {}, titulo), cuenta);
    return { n: s.temporada, abre, eps, cuenta, filasEp, s, nodo: el("section", { class: "med-temp" },
      el("div", { class: "med-temp-cab" }, abre,
        cuadrado("↓", `Descargar: ${titulo}`, () => verOpciones(t, s.temporada), !s.episodios.some((e) => e.emitido))), eps) };
  });
  function pon(n) {
    for (const f of filas) {
      f.eps.hidden = f.n !== n;
      f.abre.setAttribute("aria-expanded", String(f.n === n));
    }
  }
  pon(abierta);
  let hay = {};
  const [btn, panel, rotulo] = seguir(t, () => hay);
  /** Lo que pasa con cada episodio: si ya está, cuánto lleva, si se busca o cuándo sale. */
  function estados() {
    rotulo();
    const v = deId(t.id);
    for (const f of filas) {
      const mios = new Set(hay[f.n] || []);
      for (const e of f.s.episodios) {
        const ds = (v?.descargas || []).filter((d) => !d.done && trae(d, f.n, e.episodio)).sort((a, b) => b.progress - a.progress);
        if (ds.length) mios.delete(e.episodio);
        const [txt, ok] = ds.length ? [comoVa(ds[0]), true] : mios.has(e.episodio) ? ["✓", true]
          : !e.emitido ? [e.fecha ? `sale el ${dia(new Date(e.fecha) / 1000)}` : "sin emitir", false]
            : v?.siguiendo?.buscando?.includes(num(f.n, e.episodio)) ? ["buscando", false] : ["", false];
        const x = f.filasEp.get(e.episodio);
        x.textContent = txt;
        x.className = ok ? "med-ya small" : "muted small";
      }
      const total = f.s.episodios.length;
      f.cuenta.textContent = !mios.size ? cap(total) : mios.size >= total ? `✓ ${cap(total)}` : `tienes ${mios.size} de ${total}`;
      f.cuenta.className = mios.size ? "med-ya small" : "muted small";
    }
  }
  const mirar = () => loQueTengo([t.id], (x) => { hay = x[t.id] || {}; estados(); });
  let hechas = "";
  const cab = el("div", { class: "med-cab" }, volver(), el("b", {}, nombre(t)), btn);
  cab.refresca = () => {  // cuando termina o se quita una, cambia lo que se tiene
    const ahora = (deId(t.id)?.descargas || []).map((d) => `${d.hash}${d.done}${d.episodios?.length}`).join();
    if (ahora !== hechas) mirar();
    hechas = ahora;
    estados();
  };
  return [cab, dondeVa(t, t.carpeta), panel, el("div", { class: "med-temps" }, filas.map((f) => f.nodo))];
}
