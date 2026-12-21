// Buscar un título, elegir qué bajar y mandarlo a qBittorrent.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { openModuleSettings } from "/js/modules.js";
import { idioma } from "./comun.js";
import { cargar as cargarProveedores, montar, tmdb } from "./proveedores.js";

const $ = (id) => document.getElementById(id);
let tipo = "todo";
let lengua = "";       // ver solo las de un idioma de los ajustes; vacío: todos ellos
let packs = localStorage.getItem("medios-packs") !== "0";  // si salen temporadas completas al pedir un episodio
let turno = 0;      // la última búsqueda manda: lo que llegue tarde de otra se ignora
let timer = null;
let tecleo = null;
let resultados = [];
let populares = false;   // lo que hay en `resultados`: lo más visto, o lo que se ha buscado
let titulos = [];        // lo último de /descargas: lo que baja, lo bajado y lo que se sigue, por título
let alRefrescar = null;  // lo que hay que repintar del título abierto cuando llega lo anterior
let deDescargas = false; // si se ha llegado a un título desde su tarjeta de Descargas

const pinta = (...n) => $("med-body").replaceChildren(...n.flat().filter(Boolean));
const aviso = (t, bad = false) => el("p", { class: bad ? "form-error" : "muted small" }, t);
const nombre = (t) => (t.anio ? `${t.titulo} (${t.anio})` : t.titulo);

/** Vuelve a algo que ya se tenía, sin esperar a nada. */
function ir(nodos) {
  turno++;
  alRefrescar = null;
  pinta(nodos);
}

/** Hace `fn` y pinta lo que devuelva, salvo que mientras tanto se haya pedido otra cosa. Sin `espera` deja lo que haya hasta entonces. */
async function paso(espera, fn) {
  const mio = ++turno;
  if (espera) pinta(aviso(espera));
  try {
    const nodos = await fn();
    if (mio !== turno) return;
    alRefrescar = null;
    pinta(nodos);
    const vivos = [nodos].flat().filter((n) => n?.refresca);
    if (vivos.length) alRefrescar = () => { for (const n of vivos) n.refresca(); };
    alRefrescar?.();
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

/** En el móvil se ve un apartado cada vez. */
const estrecho = () => getComputedStyle($("med-ver")).display !== "none";

function volver() {
  const abajo = deDescargas && estrecho();
  return el("button", { class: "btn btn-sm", onclick: () => {
    if (abajo) ver("descargas");
    deDescargas = false;
    if (resultados.length) ir(lista());
    else verPopulares();
  } }, abajo ? "← Descargas" : populares || !resultados.length ? "← Populares" : "← Resultados");
}

function verPopulares() {
  deDescargas = false;
  return paso(resultados.length ? "" : "Cargando lo más visto…", async () => {
    populares = true;
    resultados = (await api(`/api/medios/populares?tipo=${tipo}`)).resultados;
    return lista();
  });
}

function buscar(q) {
  deDescargas = false;
  return paso("", async () => {  // mientras se escribe, se queda lo que hubiera: sin parpadeos
    const r = (await api(`/api/medios/buscar?q=${encodeURIComponent(q)}&tipo=${tipo}`)).resultados;
    if (q !== $("med-q").value.trim()) return lista();  // ya se ha escrito otra cosa
    resultados = r;
    populares = false;
    return lista();
  });
}

function abrir(t) {
  if (t.tipo === "movie") return verOpciones(t);
  return paso("Cargando temporadas…", async () => {
    const [x] = await Promise.all([api(`/api/medios/titulo/series/${t.id}`), descargas()]);
    return serie(x);
  });
}

/** En qué carpeta se guarda un título, si el anime va aparte. Se sabe por sus etiquetas, y se puede cambiar. `c`: la de /titulo
 *  o /opciones; se actualiza aquí, para que valga al volver. */
function dondeVa(t, c) {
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

/* ---------- Elegir qué se sigue ---------- */

const num = (s, e) => `${s}x${String(e).padStart(2, "0")}`;
const temp = (n) => (n ? `Temporada ${n}` : "Especiales");
const cap = (n) => (n === 1 ? "1 capítulo" : `${n} capítulos`);
const deId = (id) => titulos.find((v) => v.id === id);
const dia = (s) => new Date(s * 1000).toLocaleDateString("es-ES", { day: "numeric", month: "short" });

/** El botón de seguir y, debajo, qué temporadas. `hay`: {temporada: [episodios]} que ya se tienen. */
function seguir(t, hay) {
  const panel = el("div", { class: "med-seguir", hidden: true });
  const btn = el("button", { class: "btn btn-sm", "aria-expanded": "false", onclick: () => {
    panel.hidden = !panel.hidden;
    btn.setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) pon();
  } });
  const sigue = () => deId(t.id)?.siguiendo;
  function rotulo() {
    const s = sigue();
    btn.classList.toggle("btn-primary", !s);
    btn.textContent = s ? `✓ Siguiendo${s.temporadas.length ? ` T${s.temporadas.join(", T")}` : ""}` : "+ Seguir";
  }

  async function manda(opts, dicho) {
    for (const b of panel.querySelectorAll("button")) b.disabled = true;
    try {
      const x = await api(`/api/medios/seguidas/${t.id}`, opts);
      if (x.fallos?.length) toast(`No se ha podido añadir ${x.fallos.join(". ")}`, true);
      else toast(dicho);
      await descargas();
      panel.hidden = true;
      btn.setAttribute("aria-expanded", "false");
    } catch (e) {
      toast(e.message, true);
      pon();
    }
    rotulo();
  }

  function pon() {
    const s = sigue(), tengo = hay();
    const normales = t.temporadas.filter((x) => x.temporada);
    const marcadas = new Set(s ? s.temporadas : normales.slice(-1).map((x) => x.temporada));
    const sinTener = (x) => x.episodios.filter((e) => e.emitido && !(tengo[x.temporada] || []).includes(e.episodio));
    const faltan = (x) => sinTener(x).length;
    const nuevas = el("input", { type: "checkbox" });
    nuevas.checked = s ? s.nuevas : false;
    const lang = el("select", { "aria-label": "Idioma" }, [["", "el mejor de mis idiomas"], ...idiomas.map(([v, n]) => [v, n])].map(([v, n]) => el("option", { value: v }, n)));
    lang.value = s ? s.idioma || "" : lengua;
    const pie = el("div", { class: "med-acciones" });
    const pinta_ = () => {
      const n = t.temporadas.filter((x) => marcadas.has(x.temporada)).reduce((a, x) => a + faltan(x), 0);
      const nada = !marcadas.size && !nuevas.checked;
      const sigue_ = (f) => elegirVersion(t, {
        panel, atras: pon, faltan: f ? t.temporadas.filter((x) => marcadas.has(x.temporada)).flatMap((x) => sinTener(x).map((e) => [x.temporada, e.episodio])) : [],
        muestra: t.temporadas.filter((x) => marcadas.has(x.temporada) || !marcadas.size && x.temporada).flatMap((x) => x.episodios.filter((e) => e.emitido).map((e) => [x.temporada, e.episodio])).at(-1),
        idioma: lang.value, como: s?.como,
        seguir: (mas, dicho) => manda({ method: "PUT", body: { temporadas: [...marcadas], nuevas: nuevas.checked, idioma: lang.value, faltan: f, ...mas } }, dicho) });
      pie.replaceChildren(...[
        n ? el("button", { class: "btn btn-sm btn-primary", onclick: () => sigue_(true) }, `Elegir torrents de ${n === 1 ? "el que falta" : `los ${n} que faltan`}`) : null,
        el("button", { class: `btn btn-sm ${n ? "" : "btn-primary"}`, disabled: nada, onclick: () => sigue_(false) }, n ? "Solo lo que salga desde ahora" : "Elegir versión"),
        s ? el("button", { class: "btn btn-sm", onclick: () => manda({ method: "DELETE" }, `Ya no sigues ${t.titulo}. Lo descargado no se toca`) }, "Dejar de seguir") : null].filter(Boolean));
    };
    nuevas.onchange = pinta_;
    panel.replaceChildren(
      ...t.temporadas.map((x) => {
        const i = el("input", { type: "checkbox" });
        i.checked = marcadas.has(x.temporada);
        i.onchange = () => { if (i.checked) marcadas.add(x.temporada); else marcadas.delete(x.temporada); pinta_(); };
        const n = faltan(x), por = x.episodios.filter((e) => !e.emitido).length;
        return el("label", { class: "med-check" }, i, el("span", {}, temp(x.temporada)),
          el("span", { class: "muted small" }, [n ? `${n === 1 ? "falta" : "faltan"} ${n}` : "al día", por ? `${por} por salir` : null].filter(Boolean).join(" · ")));
      }),
      el("label", { class: "med-check" }, nuevas, el("span", {}, "Las temporadas nuevas que salgan")),
      el("label", { class: "med-check" }, el("span", {}, "Idioma"), lang), pie);
    pinta_();
  }
  rotulo();
  return [btn, panel, rotulo];
}

/** Una opción en dos líneas: lo que sirve para decidir y, debajo, el nombre entero. */
function resumen(o, ...mas) {
  const [subs_, cls] = SUBS_ES[o.subs_es] || [];
  return [el("span", { class: "med-marcas" }, el("span", { class: "badge med-cal" }, o.calidad || "calidad desconocida"),
    el("span", { class: "small" }, [o.equipo, o.tamano ? `${fmtBytes(o.tamano)}${o.pack && o.tamano_de === "torrent" ? " el pack" : ""}` : null,
      o.seeds == null ? null : `${o.seeds} ${o.seeds === 1 ? "seed" : "seeds"}`, o.audio.map(idioma).join(", ")].filter(Boolean).join(" · ")),
    subs_ && o.subs_es !== "no_dice" ? el("span", { class: `badge ${cls}` }, subs_) : null),
  el("span", { class: "muted small" }, [...mas, o.nombre].filter(Boolean).join(" · "))];
}

const sirve = (o) => !o.raro && o.seeds !== 0 && o.calidad !== "cam";

const MAX_ELEGIR = 12;  // capítulos que se enseñan; si faltan más, los demás van con el mismo criterio

/** Segundo paso de seguir: qué versión (grupo y calidad) y qué torrent de cada capítulo. `faltan`: [[temporada, episodio]].
 *  `solo`: se descargan esos y ya está, sin seguir la serie. Sin ninguno que falte, solo la versión de los que salgan, mirando lo que hay del último emitido (`muestra`). */
async function elegirVersion(t, { panel, atras, faltan, muestra, idioma: lang, como, solo, seguir: manda }) {
  const pide = faltan.slice(0, solo ? 60 : MAX_ELEGIR), mira = pide.length ? pide : muestra ? [muestra] : [];
  if (!mira.length) return manda({ como: null }, "Lo que salga se descargará solo");
  const vuelta = {};  // si se sale de aquí mientras llegan las respuestas, no se pinta
  panel.vuelta = vuelta;
  const filas = mira.map(([s, e]) => ({ s, e, ops: null, error: "", suya: null, si: true, abierta: false }));
  const clave = (o) => `${o.equipo}|${o.calidad || ""}`;
  const rotulo = (o) => `${o.equipo || "Sin grupo"} · ${o.calidad || "calidad desconocida"}`;
  const bajadas = (deId(t.id)?.descargas || []).map((d) => d.version.join("|"));
  const veces = (k) => bajadas.filter((x) => x === k).length;
  let elegida = como ? `${como.equipo}|${como.calidad}` : null, tocada = !!como, todas = false;

  /** Las versiones que hay, la que más capítulos cubre delante. */
  function versiones() {
    const vs = new Map();
    for (const f of filas) for (const o of f.ops || []) {
      const k = clave(o);
      if (!vs.has(k)) vs.set(k, { k, o, eps: new Map() });
      const v = vs.get(k);
      if (!v.eps.has(f)) v.eps.set(f, o);
    }
    const cuenta = (v, vale) => [...v.eps.values()].filter(vale).length;
    const subs = (v) => cuenta(v, (o) => o.subs_es === "si");
    // Delante, la que se entiende (audio o subtítulos en español) en al menos la mitad de los capítulos
    const bien = (v) => { const n = cuenta(v, (o) => o.subs_es === "si" || o.audio.some((a) => a === "es" || a === "lat")); return n * 2 >= filas.length ? n : 0; };
    return [...vs.values()].map((v) => ({ ...v, subs: subs(v), bien: bien(v), seeds: Math.min(...[...v.eps.values()].map((o) => o.seeds ?? 0)) }))
      .sort((a, b) => b.bien - a.bien || b.eps.size - a.eps.size || b.seeds - a.seeds);
  }
  const deFila = (f) => f.suya || f.ops?.find((o) => clave(o) === elegida) || f.ops?.[0] || null;

  function pintaTodo() {
    if (panel.vuelta !== vuelta) return;
    const listas = filas.filter((f) => f.ops || f.error).length, vs = versiones();
    if (!tocada && vs.length) elegida = [...vs].sort((a, b) => veces(b.k) - veces(a.k))[0].k;  // la que más se haya bajado de esta serie; si ninguna, la primera
    const radio = (k, cuerpo) => {
      const i = el("input", { type: "radio", name: "med-version" });
      i.checked = k === elegida;
      i.onchange = () => { elegida = k; tocada = true; for (const f of filas) f.suya = null; pintaTodo(); };
      return el("label", { class: "med-version" }, i, el("span", { class: "med-prov-n" }, cuerpo));
    };
    const ver_ = todas ? vs : vs.filter((v, i) => i < 5 || v.k === elegida);
    const sueltas = filas.filter((f) => f.si && deFila(f));
    const quedan = faltan.length - pide.length;
    const alto = panel.querySelector(".med-elegir")?.scrollTop;
    panel.replaceChildren(el("div", { class: "med-pie" }, el("b", {}, "¿Qué versión quieres?"),
      listas < filas.length ? el("span", { class: "muted small" }, `Mirando ${listas} de ${filas.length}…`) : null),
    ...ver_.map((v) => radio(v.k, [el("b", {}, rotulo(v.o)), el("span", { class: "muted small" }, [
      filas.length > 1 ? `${v.eps.size} de ${filas.length} capítulos` : null, `desde ${v.seeds} ${v.seeds === 1 ? "seed" : "seeds"}`,
      v.subs === v.eps.size ? "✓ subs en español" : v.subs ? `subs en español en ${v.subs}` : null, v.o.audio.map(idioma).join(", ") || null].filter(Boolean).join(" · "))])),
    vs.length > ver_.length ? el("button", { class: "btn btn-sm med-mas", onclick: () => { todas = true; pintaTodo(); } }, `Ver las ${vs.length}`) : "",
    vs.length ? radio("", [el("b", {}, "La mejor en cada momento"), el("span", { class: "muted small" }, "Sin atarse a un grupo ni a una calidad")]) : "",
    pide.length ? el("div", { class: "med-elegir" }, filas.map((f) => {
      const o = deFila(f), c = el("input", { type: "checkbox", "aria-label": `Descargar ${num(f.s, f.e)}` });
      c.checked = f.si;
      c.onchange = () => { f.si = c.checked; pintaTodo(); };
      return el("div", { class: `med-fila ${f.si ? "" : "no"}` }, c, el("b", { class: "mono" }, num(f.s, f.e)),
        el("div", { class: "med-prov-n" }, !o ? el("span", { class: "muted small" }, f.error || (f.ops ? `Aún no hay ninguno en tus idiomas${solo ? "" : ": se seguirá buscando"}` : "Mirando…"))
          : resumen(o, elegida && clave(o) !== elegida && !f.suya ? "no está en esa versión" : null, o.pack ? "de un pack: solo este capítulo" : null)),
        f.ops?.length > 1 ? el("button", { class: "btn btn-sm", "aria-expanded": String(f.abierta), onclick: () => { f.abierta = !f.abierta; pintaTodo(); } }, f.abierta ? "Cerrar" : "Cambiar") : null,
        f.abierta ? el("ul", { class: "med-otras" }, f.ops.map((x) => el("li", {}, el("button", { class: x === o ? "on" : "", onclick: () => { f.suya = x; f.si = true; f.abierta = false; pintaTodo(); } },
          resumen(x, x.pack ? "de un pack: solo este capítulo" : null))))) : null);
    })) : "",
    el("p", { class: "muted small" }, [quedan > 0 ? solo ? `Son los ${pide.length} primeros: los otros ${quedan}, después.` : `Los otros ${quedan} que faltan irán con el mismo criterio.` : null,
      solo || !vs.length ? null : elegida ? "De los que salgan se baja el primero que haya. Si en una semana aparece el de esta versión, lo remplaza." : "De los que salgan se baja el primero que haya. Si en una semana aparece en 1080p, lo remplaza."].filter(Boolean).join(" ")),
    el("div", { class: "med-acciones" },
      el("button", { class: "btn btn-sm btn-primary", disabled: listas < filas.length || solo && !sueltas.length, onclick: (ev) => {
        panel.vuelta = null;
        ev.currentTarget.replaceChildren(el("span", { class: "spinner" }), "Añadiendo…");
        for (const b of panel.querySelectorAll("button, input")) b.disabled = true;
        const v = vs.find((x) => x.k === elegida), m = filas.findLast((f) => f.suya && clave(f.suya) === elegida)?.suya || v?.o;
        manda({ como: m ? { equipo: m.equipo, calidad: m.calidad || "", nombre: m.nombre } : null,
          ...(pide.length ? { elegidas: sueltas.map((f) => ({ opcion: deFila(f).opcion, episodio: [f.s, f.e] })), omitidos: filas.filter((f) => !f.si).map((f) => [f.s, f.e]) } : {}) },
        sueltas.length && pide.length ? `${cap(sueltas.length)} en qBittorrent${solo ? "" : ". Los que salgan, solos"}` : "Lo que salga se descargará solo");
      } }, pide.length && sueltas.length ? `Descargar ${sueltas.length}${solo ? "" : " y seguir"}` : solo ? "Descargar" : "Seguir"),
      atras ? el("button", { class: "btn btn-sm", onclick: () => { panel.vuelta = null; atras(); } }, "← Atrás") : ""));
    if (alto) panel.querySelector(".med-elegir").scrollTop = alto;
  }

  pintaTodo();
  const cola = [...filas].reverse();  // de dos en dos, para no agotar el límite de los proveedores
  await Promise.all([0, 1].map(async () => {
    for (let f; (f = cola.pop()) && panel.vuelta === vuelta;) {
      try {
        const q = new URLSearchParams({ tipo: "series", id: t.id, temporada: f.s, episodio: f.e, idioma: lang, limite: 50, esperar: true });
        f.ops = (await api(`/api/medios/opciones?${q}`)).opciones.filter(sirve);
      } catch (e) {
        f.error = e.message;
      }
      pintaTodo();
    }
  }));
  return null;
}

let idiomas = [];  // [["es", "Español"], …] de los ajustes; lo dice /descargas

/** La temporada que se está bajando o siguiendo: es la que se abre. */
function laSuya(t) {
  const v = deId(t.id), d = v?.descargas.find((x) => !x.done) || v?.descargas[0];
  return v?.siguiendo?.temporadas.at(-1) ?? d?.episodios?.[0][0] ?? d?.temporada ?? null;
}

/** Las temporadas, una debajo de otra; al pulsar una se abre con sus episodios y se cierra la que hubiera. */
function serie(t, abierta = t.temporadas.length === 1 ? t.temporadas[0].temporada : laSuya(t)) {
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

/* ---------- Lo que se está descargando de un título ---------- */

const deHash = (h) => titulos.flatMap((v) => v.descargas).find((d) => d.hash === h);
const trae = (d, s, e) => (d.episodios ? d.episodios.some(([a, b]) => a === s && (e == null || b === e)) : d.pack === "varias" || d.temporada === s);
/** Lo que se acaba de pedir y qBittorrent aún no refleja: se enseña ya, y se pregunta más a menudo hasta que lo haga. */
const pidiendo = new Map();  // hash → {pausa: true | false} o {quita: true}, y `hasta` cuándo se espera
let prisa;

const PIDIENDO = (p) => (p.quita ? "quitando…" : p.pausa ? "pausando…" : "reanudando…");

async function pide(ds, que) {
  const { quita, pausa } = que;
  for (const d of ds) pidiendo.set(d.hash, { ...que, hasta: Date.now() + 10000 });
  repinta();
  const rs = await Promise.allSettled(ds.map((d) => (quita ? api(`/api/medios/descargas/${d.hash}${que.archivos ? "?archivos=true" : ""}`, { method: "DELETE" })
    : api(`/api/medios/descargas/${d.hash}`, { method: "PUT", body: { pausa } }))));
  rs.forEach((r, i) => { if (r.status === "rejected") pidiendo.delete(ds[i].hash); });
  const mal = rs.find((r) => r.status === "rejected");
  if (mal) toast(mal.reason.message, true);
  await descargas();
  return !mal;
}

/** Apunta en cada descarga lo que tenga pedido y olvida lo que ya se ha cumplido. */
function cumplido() {
  const ds = new Map(titulos.flatMap((v) => v.descargas).map((d) => [d.hash, d]));
  for (const [h, p] of pidiendo) {
    const d = ds.get(h);
    if (!d || Date.now() > p.hasta || !p.quita && (d.done || d.paused === p.pausa)) pidiendo.delete(h);
  }
  clearTimeout(prisa);
  if (pidiendo.size) prisa = setTimeout(descargas, 700);
}

const hora = (s) => new Date(s * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
const comoVa = (d) => (pidiendo.has(d.hash) ? PIDIENDO(pidiendo.get(d.hash)) : d.eligiendo ? "preparando" : `${Math.floor(d.progress * 100)}%${d.paused ? " · en pausa" : d.parado && d.cambia && !d.auto ? ` · parado, se cambia a las ${hora(d.cambia)}` : d.parado ? (d.auto ? " · parado, buscando otro" : " · parado") : d.cambia ? ` · parado, se cambia a las ${hora(d.cambia)}` : d.state?.startsWith("queued") ? " · en cola" : ""}`);

function queTrae(d) {
  if (!d.episodios) return d.pack === "varias" ? "Varias temporadas" : d.temporada != null ? temp(d.temporada) : "Película";
  if (d.episodios.length > 3) return `${cap(d.episodios.length)} de la ${d.episodios[0][0]}`;
  return d.episodios.map(([s, e]) => num(s, e)).join(", ");
}

/** Las descargas de una película, una temporada o un episodio, por orden de capítulo y con lo que se puede hacer con ellas. Se
 *  refresca solo. En una temporada, cada una se puede cambiar por otra; en lo demás, las otras ya están debajo. */
function enCurso(t, s, e, emitidos) {
  const caja = el("div", { class: "med-suyas" }), entera = t.tipo === "series" && e == null;
  let quitando = null;  // la que está preguntando si se borran los archivos
  let cambio = null;    // la que se está cambiando: {hash, ops, error}
  let pintado = "";
  const quita = async (d, archivos, dicho) => { quitando = null; if (await pide([d], { quita: true, archivos })) toast(dicho); };
  const releva = (d) => deId(t.id).descargas.some((x) => x.sustituye === d.hash);  // se quitará cuando esté el otro: solo se enseña el nuevo
  const viejo = (d) => d.sustituye && deHash(d.sustituye);
  const bien = (d) => d.done && ["bajados", "incluidos"].includes(d.subs?.estado);
  const orden = (d) => (d.episodios ? d.episodios[0][0] * 1000 + d.episodios[0][1] : -1);
  const completo = (d) => d.pack && d.pack !== "varias" && (!d.episodios || d.episodios.length >= emitidos);
  const uno = (d) => d.episodios?.length === 1;

  async function cambiar(d) {
    if (cambio?.hash === d.hash) { cambio = null; return caja.refresca(); }
    const mio = cambio = { hash: d.hash, ops: null, error: "" };
    quitando = null;
    caja.refresca();
    try {
      const q = new URLSearchParams({ tipo: "series", id: t.id, temporada: uno(d) ? d.episodios[0][0] : s, idioma: lengua, limite: 50, esperar: true });
      if (uno(d)) q.set("episodio", d.episodios[0][1]);
      mio.ops = (await api(`/api/medios/opciones?${q}`)).opciones.filter((o) => sirve(o) && o.hash !== d.hash);
    } catch (err) {
      mio.error = err.message;
    }
    return caja.refresca();
  }

  async function pon(d, o) {
    cambio.poniendo = true;
    caja.refresca();
    try {
      await api("/api/medios/anadir", { method: "POST", body: { opcion: o.opcion, cambiar: d.hash, ...(uno(d) ? o.pack ? { solo: "este" } : {} : { pack: true }) } });
      toast(d.done ? "Descargando el nuevo. El que tienes se quita cuando termine" : "Cambiado");
      cambio = null;
    } catch (err) {
      cambio.poniendo = false;
      toast(err.message, true);
    }
    await descargas();
    caja.refresca();
  }

  const otras = () => (cambio.poniendo ? el("p", { class: "muted small" }, "Cambiando…") : cambio.error ? aviso(cambio.error, true) : !cambio.ops ? aviso("Buscando otras opciones…")
    : !cambio.ops.length ? aviso("No hay ninguna otra en tus idiomas.")
      : el("ul", { class: "med-otras" }, cambio.ops.map((o) => el("li", {}, el("button", { onclick: () => pon(deId(t.id).descargas.find((d) => d.hash === cambio.hash), o) },
        resumen(o, uno(deHash(cambio.hash) || {}) && o.pack ? "de un pack: solo este capítulo" : null))))));

  function fila(d) {
    const espera = pidiendo.get(d.hash), [equipo, calidad] = d.version;
    return el("li", { title: d.name },
      el("div", { class: "med-pie" },
        el("div", { class: "med-prov-n" },
          el("div", { class: "med-marcas" }, el("b", {}, queTrae(d)), el("span", { class: "badge med-cal" }, calidad || "calidad desconocida"),
            el("span", { class: d.done && !espera ? "med-ya small" : "small" }, d.done && !espera ? "✓ descargado" : `${comoVa(d)}${d.dl ? ` · ${fmtBytes(d.dl)}/s` : ""}`),
            bien(d) ? el("span", { class: "badge ok" }, SUBS[d.subs.estado][0]) : null,
            viejo(d) ? el("span", { class: "badge" }, `remplaza al ${viejo(d).version[1] || "que tienes"}`) : null),
          el("span", { class: "muted small med-una" }, [d.size > 0 ? fmtBytes(d.size) : null, equipo, d.name].filter(Boolean).join(" · "))),
        espera ? el("span", { class: "spinner", role: "status", "aria-label": PIDIENDO(espera) }) : quitando === d.hash ? null : el("div", { class: "med-acciones" },
          d.done || d.eligiendo ? null : el("button", { class: "btn btn-sm", onclick: () => pide([d], { pausa: !d.paused }) }, d.paused ? "Reanudar" : "Pausar"),
          entera && !d.eligiendo && (uno(d) || completo(d)) ? el("button", { class: "btn btn-sm", "aria-expanded": String(cambio?.hash === d.hash), onclick: () => cambiar(d) }, cambio?.hash === d.hash ? "Cerrar" : "Cambiar") : null,
          el("button", { class: "btn btn-sm", onclick: () => { quitando = d.hash; cambio = null; caja.refresca(); } }, "Quitar"))),
      d.done ? null : el("div", { class: "bar" }, el("i", { style: `width:${d.progress * 100}%` })),
      quitando === d.hash ? el("div", { class: "med-acciones" },
        el("button", { class: "btn btn-sm btn-danger", onclick: () => quita(d, true, "Quitado y borrado") }, d.done ? "Borrar también los archivos" : "Quitar y borrar lo bajado"),
        d.done ? el("button", { class: "btn btn-sm", onclick: () => quita(d, false, "Quitado de qBittorrent") }, "Solo quitar de qBittorrent") : null,
        el("button", { class: "btn btn-sm", onclick: () => { quitando = null; caja.refresca(); } }, "Cancelar")) : null,
      cambio?.hash === d.hash ? otras() : null,
      d.parado && !d.paused ? el("span", { class: "muted small" }, d.auto ? "No avanza. Se está buscando otro para cambiarlo." : d.cambia ? `No avanza. Si sigue así, a las ${hora(d.cambia)} se cambia por otra opción igual.` : `No avanza. ${entera ? "Puedes cambiarlo por otro." : "Puedes cambiarlo por otra opción de abajo."}`) : null,
      bien(d) ? null : subs(d));
  }

  caja.refresca = () => {
    const ds = (deId(t.id)?.descargas || []).filter((d) => (t.tipo === "movie" || trae(d, s, e)) && !releva(d)).sort((a, b) => orden(a) - orden(b));
    if (cambio && !ds.some((d) => d.hash === cambio.hash)) cambio = null;
    const ahora = JSON.stringify([ds, ds.map((d) => pidiendo.get(d.hash)), quitando, cambio]);
    if (ahora === pintado) return;  // nada nuevo: no se mueve lo que se esté leyendo
    pintado = ahora;
    const alto = caja.querySelector(".med-otras")?.scrollTop;
    const listos = ds.filter((d) => d.done).length;
    caja.replaceChildren(...(ds.length ? [entera ? el("div", { class: "med-pie" }, el("h2", { class: "section-title" }, "Tus descargas"),
      el("span", { class: "muted small" }, listos < ds.length ? `${listos} de ${ds.length} listas` : "")) : null, el("ul", { class: "med-bajando" }, ds.map(fila))].filter(Boolean) : []));
    if (alto && caja.querySelector(".med-otras")) caja.querySelector(".med-otras").scrollTop = alto;
  };
  return caja;
}

/* ---------- Opciones ---------- */

const SUBS_ES = { si: ["✓ subs en español", "ok"], quiza: ["puede traer subs en español", ""], no: ["sin subs en español", "warn"],
  no_dice: ["no dice si trae subs", ""] };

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
      marcas(o, mios)), btn), elige,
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
    elegirVersion(t, { panel, atras: r.opciones.length ? cierra : null, faltan: eps, idioma: lengua, solo: true, seguir: async ({ elegidas }, dicho) => {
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
    const [r] = await Promise.all([api(`/api/medios/opciones?${q}`), descargas()]);
    cargarProveedores(false);  // cada búsqueda dice cómo contesta cada uno
    const entera = t.tipo === "series" && episodio == null;
    const que = temporada == null ? "" : entera ? ` · ${temporada ? `temporada ${temporada}` : "especiales"}` : ` · ${temporada}x${String(episodio).padStart(2, "0")}`;
    const atras = t.tipo === "movie" ? volver()
      : el("button", { class: "btn btn-sm", onclick: () => paso("", async () => serie(t, temporada)) }, "← Temporadas");
    const mios = todos ? null : r.idiomas;
    const idiomaPedido = lengua ? `en ${lengua === "es" ? "español" : idioma(lengua)}` : "en tus idiomas";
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

/** Pausar, reanudar o cancelar todo lo que esté bajando de un título. */
async function enTodas(k, method) {
  const bajan = (titulos.find((v) => (v.id || v.descargas[0]?.hash) === k)?.descargas || []).filter((d) => !d.done);
  const ok = await pide(bajan, method === "PUT" ? { pausa: !bajan.every((d) => d.paused) } : { quita: true, archivos: true });
  if (ok && method === "DELETE") toast("Descarga cancelada");
}

/** Una tarjeta por título: lo que baja, lo que se sigue y lo ya bajado. Se conserva entre refrescos para que no parpadee. */
const tarjetas = new Map();

function tarjeta(v) {
  const k = v.id || v.descargas[0].hash;
  if (!tarjetas.has(k)) {
    const sello = el("span", { class: "med-sello" }), sub = el("span", { class: "muted small" }), barra = el("i", {});
    const bar = el("div", { class: "bar" }, barra);
    const btn = el("button", { class: "med-titulo", title: v.titulo, disabled: !v.id, onclick: () => {
      deDescargas = true;
      ver("buscar");
      abrir({ id: v.id, tipo: v.tipo, titulo: v.titulo, anio: v.anio });
    } }, el("span", { class: "med-cartel" }, cartel(v), bar), sello, el("b", {}, v.titulo), sub);
    const mando = (onclick) => el("button", { class: "med-mando", onclick });
    const quita = mando(() => enTodas(k, "DELETE")), pausa = mando(() => enTodas(k, "PUT"));
    quita.textContent = "✕";
    const mandos = el("div", { class: "med-mandos" }, quita, pausa);
    tarjetas.set(k, { nodo: el("li", { class: "med-tarj" }, btn, mandos), sello, sub, barra, bar, mandos, quita, pausa });
  }
  const c = tarjetas.get(k), bajan = v.descargas.filter((d) => !d.done), s = v.siguiendo;
  const peso = bajan.reduce((a, d) => a + (d.size > 0 ? d.size : 1), 0);
  const pct = bajan.reduce((a, d) => a + d.progress * (d.size > 0 ? d.size : 1), 0) / (peso || 1) * 100;
  c.bar.hidden = !bajan.length;
  c.barra.style.width = `${pct}%`;
  c.sello.hidden = !bajan.length;
  c.sello.textContent = `${Math.floor(pct)}%`;
  // En la esquina, pausar; y solo con todo en pausa, seguir o cancelar
  const parada = bajan.length > 0 && bajan.every((d) => d.paused);
  const p = bajan.map((d) => pidiendo.get(d.hash)).find(Boolean);
  c.mandos.hidden = !bajan.length;
  c.mandos.classList.toggle("fijo", !!p);
  c.quita.hidden = !parada || !!p;
  c.pausa.disabled = !!p;
  if (p) c.pausa.replaceChildren(el("span", { class: "spinner" }));
  else c.pausa.textContent = parada ? "▶" : "";
  c.pausa.classList.toggle("med-pausa", !parada && !p);
  for (const [b, txt] of [[c.pausa, parada ? "Reanudar" : "Pausar"], [c.quita, "Cancelar y borrar lo bajado"]]) {
    b.title = txt;
    b.setAttribute("aria-label", `${txt}: ${v.titulo}`);
  }
  const eps = bajan.reduce((a, d) => a + (d.episodios?.length || 0), 0);
  const dl = bajan.reduce((a, d) => a + (d.dl || 0), 0);
  c.sub.textContent = bajan.length
    ? [eps > 2 ? cap(eps) : v.tipo === "series" ? bajan.map(queTrae).join(", ") : null,
      p ? PIDIENDO(p) : dl ? `${fmtBytes(dl)}/s` : bajan.every((d) => d.paused) ? "en pausa" : bajan.some((d) => d.parado || d.cambia) ? "parado" : "esperando"].filter(Boolean).join(" · ")
    : s?.buscando?.length ? `buscando ${s.buscando.length > 2 ? cap(s.buscando.length) : s.buscando.join(", ")}`
      : s?.proximo ? `${s.proximo.episodio} el ${dia(s.proximo.cuando)}`
        : s ? "al día" : v.descargas.some((d) => d.subs?.estado === "faltan") ? "sin subs en español" : "descargada";
  return c.nodo;
}

function repinta() {
  const ns = titulos.slice(0, 24).map(tarjeta), caja = $("med-descargas").querySelector(".med-titulos");
  if (!ns.length) $("med-descargas").replaceChildren(aviso("Aquí sale lo que descargues y las series que sigas."));
  else if (!caja) $("med-descargas").replaceChildren(el("ul", { class: "med-titulos" }, ns));
  else if (ns.length !== caja.children.length || ns.some((n, i) => caja.children[i] !== n)) caja.replaceChildren(...ns);
  alRefrescar?.();
}

async function descargas() {
  try {
    const d = await api("/api/medios/descargas");
    titulos = d.titulos;
    idiomas = d.idiomas.filter((k) => k !== "lat" || !d.idiomas.includes("es")).map((k) => (["es", "lat"].includes(k) ? ["es", "Español"] : [k, idioma(k)[0].toUpperCase() + idioma(k).slice(1)]));
    cumplido();
    repinta();
  } catch (e) {
    if (e.message !== "no autenticado") $("med-descargas").replaceChildren(aviso(e.message, true));
  }
}

/* ---------- Tarjeta de Estado ---------- */

const ANCHO_VIG = 86, HUECO_VIG = 8;  // px de cada carátula y de lo que hay entre ellas
let pagVigila = 0, porPagina = 0, repintaVigila = null, mideVigila = null;

/** Cuántas caben a lo ancho en la tarjeta, que cambia con la pantalla. */
function caben() {
  const w = $("med-vigila")?.clientWidth || 0;
  return Math.max(2, Math.floor((w + HUECO_VIG) / (ANCHO_VIG + HUECO_VIG)));
}

/** Cuándo sale el próximo episodio: «1x12 · sáb 26». */
function proximo(s) {
  if (s.buscando?.length) return [`buscando ${s.buscando[0]}`, "warn"];
  if (!s.proximo) return ["sin fecha", ""];
  const f = new Date(s.proximo.cuando * 1000).toLocaleDateString("es-ES", { weekday: "short", day: "numeric" });
  return [`${s.proximo.episodio} · ${f}`, ""];
}

/** Tarjeta de Estado: un buscador, las series que sigues y siguen en emisión (de tres en tres) y cómo van los proveedores. */
export async function loadCard() {
  try {
    const [d, s] = await Promise.all([api("/api/medios/estado"), api("/api/medios/seguidas")]);
    const series = s.series.filter((x) => x.emision);
    const pinta = () => {
      const primera = pagVigila * (porPagina || 1);
      porPagina = caben();
      const paginas = Math.max(1, Math.ceil(series.length / porPagina));
      pagVigila = Math.min(Math.floor(primera / porPagina), paginas - 1);
      $("med-vigila").style.setProperty("--n", porPagina);
      const trozo = series.slice(pagVigila * porPagina, (pagVigila + 1) * porPagina);
      $("med-vigila").replaceChildren(...(trozo.length ? trozo.map((x) => {
        const [txt, cls] = proximo(x);
        return el("a", { class: "med-vig", href: `#medios/serie/${x.id}`, title: `${x.titulo} · ${txt}` },
          x.poster ? el("img", { src: x.poster, alt: "", loading: "lazy" }) : el("span", { class: "med-vig-sin" }, "▷"),
          el("span", { class: "med-vig-tit" }, x.titulo),
          el("span", { class: `med-vig-sub ${cls}` }, txt));
      }) : [el("span", { class: "muted small" }, s.series.length ? "Ninguna de las que sigues está en emisión" : "No sigues ninguna serie")]));
      const flecha = (txt, paso, etiqueta) => el("button", { class: "btn btn-sm btn-ghost", "aria-label": etiqueta, disabled: pagVigila + paso < 0 || pagVigila + paso >= paginas,
        onclick: () => { pagVigila += paso; pinta(); } }, txt);
      $("med-vig-flechas").replaceChildren(...(paginas > 1 ? [flecha("‹", -1, "Anteriores"), el("span", { class: "muted small" }, `${pagVigila + 1}/${paginas}`), flecha("›", 1, "Siguientes")] : []));
    };
    repintaVigila = pinta;
    pinta();
    if (!mideVigila && window.ResizeObserver && $("med-vigila")) {
      mideVigila = new ResizeObserver(() => { if (repintaVigila && caben() !== porPagina) repintaVigila(); });
      mideVigila.observe($("med-vigila"));
    }
    const caidos = d.proveedores.filter((p) => p.ok === false || p.apartado_s).length;
    $("med-card-sub").replaceChildren(...(d.proveedores.length
      ? [el("span", {}, `${d.proveedores.length} proveedores`), caidos ? el("span", { class: "warn" }, ` · ${caidos} sin contestar`) : el("span", { class: "muted" }, " · todos bien")]
      : ["Elige dónde buscar →"]));
  } catch (e) {
    if (e.message !== "no autenticado") $("med-vigila").replaceChildren(el("span", { class: "muted small" }, e.message));
  }
}

/* ---------- Vista ---------- */

/** En el móvil va una cosa cada vez; en una pantalla ancha se ve todo y esto no hace nada. */
function ver(que) {
  $("med-cols").dataset.ver = que;
  for (const x of $("med-ver").children) x.classList.toggle("active", x.dataset.ver === que);
  if (estrecho()) for (const d of document.querySelectorAll("#med-cols .med-sec")) if (d.dataset.sec === que || que === "proveedores" && d.dataset.sec === "subtitulos") d.open = true;
}

/** Los apartados del lateral se pliegan, y se recuerda cuáles. En el móvil, el que se elige arriba va abierto. */
function apartados() {
  const abiertos = new Set((localStorage.getItem("medios-apartados") ?? "descargas").split(","));
  for (const d of document.querySelectorAll("#med-cols .med-sec")) {
    d.open = abiertos.has(d.dataset.sec);
    d.querySelector("summary").onclick = () => setTimeout(() => {  // solo cuando lo pliega la persona
      if (d.open) abiertos.add(d.dataset.sec);
      else abiertos.delete(d.dataset.sec);
      localStorage.setItem("medios-apartados", [...abiertos].filter(Boolean).join(","));
    });
  }
}

/** La página principal: sin búsqueda y con lo más visto. */
function inicio() {
  clearTimeout(tecleo);
  $("med-q").value = "";
  tipo = "todo";
  for (const x of $("med-tipo").children) x.classList.toggle("active", x.dataset.tipo === tipo);
  ver("buscar");
  verPopulares();
  document.querySelector("#view-medios .scroll").scrollTop = 0;
}

function pedir(q) {
  $("med-q").value = q;
  ver("buscar");
  buscar(q);
}

export function init() {
  montar($("med-provs"), $("med-subs"));
  apartados();
  $("med-inicio").onclick = inicio;
  // En el móvil no cabe el título: hace lo mismo volver a tocar la pestaña estando ya en ella
  document.querySelector('.tabbar a[data-tab="medios"]')?.addEventListener("click", () => { if (!$("view-medios").hidden) inicio(); });
  $("med-cols").after(tmdb());
  $("med-ver").onclick = (e) => { const b = e.target.closest("[data-ver]"); if (b) ver(b.dataset.ver); };
  $("med-q").oninput = () => {  // se busca mientras se escribe
    clearTimeout(tecleo);
    const q = $("med-q").value.trim();
    if (!q) verPopulares();
    else if (q.length > 1) tecleo = setTimeout(() => buscar(q), 300);
  };
  $("med-card-form").onsubmit = (e) => {
    e.preventDefault();
    const i = e.target.querySelector("input");
    if (i.value.trim()) location.hash = `#medios/buscar/${encodeURIComponent(i.value.trim())}`;
    i.value = "";
  };
  $("med-form").onsubmit = (e) => {
    e.preventDefault();
    const q = $("med-q").value.trim();
    clearTimeout(tecleo);
    $("med-q").blur();  // en el móvil, fuera el teclado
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
  if (args[0] === "serie" && /^tt\d+$/.test(args[1] || "")) {
    ver("buscar");
    abrir({ tipo: "series", id: args[1] });
  } else if (args[0] === "buscar" && args[1]) pedir(decodeURIComponent(args[1]));
  else if (!turno) verPopulares();
  if (args[0] === "proveedores") {
    ver("proveedores");
    $("med-provs").closest("details").open = true;
    $("med-provs").scrollIntoView({ block: "nearest" });
  }
  cargarProveedores();
  descargas();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) descargas(); }, 5000);
}

export function hide() {
  clearInterval(timer);
  clearTimeout(prisa);
  clearTimeout(tecleo);
  timer = null;
}
