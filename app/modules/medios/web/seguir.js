// Seguir una serie: qué temporadas, qué versión y qué torrent de cada capítulo.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { idioma } from "./comun.js";
import { descargas } from "./descargas.js";
import { cap, deId, est, num, sirve, temp } from "./pantalla.js";

/** El botón de seguir y, debajo, qué temporadas. `hay`: {temporada: [episodios]} que ya se tienen. */
export function seguir(t, hay) {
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
    const lang = el("select", { "aria-label": "Idioma" }, [["", "el mejor de mis idiomas"], ...est.idiomas.map(([v, n]) => [v, n])].map(([v, n]) => el("option", { value: v }, n)));
    lang.value = s ? s.idioma || "" : est.lengua;
    const suya = (k, etiqueta, ops) => {
      const x = el("select", { "aria-label": etiqueta }, [["", "la de los ajustes"], ...ops].map(([v, n]) => el("option", { value: v }, n)));
      x.value = String(s?.prefs?.[k] || "");
      return x;
    };
    const calidad = suya("calidad", "Calidad", [[720, "720p"], [1080, "1080p"], [2160, "4K"]]);
    const gb = suya("gb", "Tamaño máximo de cada capítulo", [1, 2, 3, 5, 8, 15, 30].map((n) => [n, `hasta ${n} GB`]));
    gb.options[0].textContent = "el de los ajustes";
    const prefs = () => ({ calidad: +calidad.value || null, gb: +gb.value || null });
    const pie = el("div", { class: "med-acciones" });
    const pinta_ = () => {
      const n = t.temporadas.filter((x) => marcadas.has(x.temporada)).reduce((a, x) => a + faltan(x), 0);
      const nada = !marcadas.size && !nuevas.checked;
      const sigue_ = (f) => elegirVersion(t, {
        panel, atras: pon, faltan: f ? t.temporadas.filter((x) => marcadas.has(x.temporada)).flatMap((x) => sinTener(x).map((e) => [x.temporada, e.episodio])) : [],
        muestra: t.temporadas.filter((x) => marcadas.has(x.temporada) || !marcadas.size && x.temporada).flatMap((x) => x.episodios.filter((e) => e.emitido).map((e) => [x.temporada, e.episodio])).at(-1),
        idioma: lang.value, prefs: prefs(), como: s?.como,
        seguir: (mas, dicho) => manda({ method: "PUT", body: { temporadas: [...marcadas], nuevas: nuevas.checked, idioma: lang.value, prefs: prefs(), faltan: f, ...mas } }, dicho) });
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
      el("label", { class: "med-check" }, el("span", {}, "Idioma"), lang),
      el("label", { class: "med-check" }, el("span", {}, "Calidad"), calidad),
      el("label", { class: "med-check" }, el("span", {}, "Cada capítulo"), gb), pie);
    pinta_();
  }
  rotulo();
  return [btn, panel, rotulo];
}
export const SUBS_ES = { si: ["✓ subs en español", "ok"], quiza: ["puede traer subs en español", ""], no: ["sin subs en español", "warn"],
  no_dice: ["no dice si trae subs", ""] };

/** Una opción en dos líneas: lo que sirve para decidir y, debajo, el nombre entero. */
export function resumen(o, ...mas) {
  const [subs_, cls] = SUBS_ES[o.subs_es] || [];
  return [el("span", { class: "med-marcas" }, el("span", { class: "badge med-cal" }, o.calidad || "calidad desconocida"),
    el("span", { class: "small" }, [o.equipo, o.tamano ? `${fmtBytes(o.tamano)}${o.pack && o.tamano_de === "torrent" ? " el pack" : ""}` : null,
      o.seeds == null ? null : `${o.seeds} ${o.seeds === 1 ? "seed" : "seeds"}`, o.audio.map(idioma).join(", ")].filter(Boolean).join(" · ")),
    o.pega ? el("span", { class: "badge warn" }, o.pega) : null,
    subs_ && o.subs_es !== "no_dice" ? el("span", { class: `badge ${cls}` }, subs_) : null),
  el("span", { class: "muted small" }, [...mas, o.nombre].filter(Boolean).join(" · "))];
}
const MAX_ELEGIR = 12;  // capítulos que se enseñan; si faltan más, los demás van con el mismo criterio

/** Segundo paso de seguir: qué versión (grupo y calidad) y qué torrent de cada capítulo. `faltan`: [[temporada, episodio]].
 *  `solo`: se descargan esos y ya está, sin seguir la serie. Sin ninguno que falte, solo la versión de los que salgan, mirando lo que hay del último emitido (`muestra`). */
export async function elegirVersion(t, { panel, atras, faltan, muestra, idioma: lang, prefs, como, solo, seguir: manda }) {
  const pide = faltan.slice(0, solo ? 60 : MAX_ELEGIR), mira = pide.length ? pide : muestra ? [muestra] : [];
  if (!mira.length) return manda({ como: null }, "Lo que salga se descargará solo");
  const vuelta = {};  // si se sale de aquí mientras llegan las respuestas, no se pinta
  panel.vuelta = vuelta;
  const filas = mira.map(([s, e]) => ({ s, e, ops: null, error: "", suya: null, si: true, abierta: false }));
  const clave = (o) => `${o.equipo}|${o.calidad || ""}`;
  const rotulo = (o) => `${o.equipo || "Sin grupo"} · ${o.calidad || "calidad desconocida"}`;
  const bajadas = (deId(t.id)?.descargas || []).map((d) => d.version.join("|"));
  const veces = (k) => bajadas.filter((x) => x === k).length;
  /** Cuánto se ha bajado ya, si sigue valiendo: no si se acaba de pedir otra calidad o si pasa de lo que se quiere. */
  const suele = (v) => (v.pega || prefs?.calidad && v.o.calidad !== `${prefs.calidad}p` ? 0 : veces(v.k));
  let elegida = como ? `${como.equipo}|${como.calidad}` : null, tocada = !!como, todas = false;

  /** Las versiones que hay. Delante, la que se entiende, la que más capítulos cubre y la que más se parece a lo que se prefiere. */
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
    // Lo que pasa del tamaño o lleva algo que no se quiere, detrás; de lo demás, en qué puesto sale en su lista
    const pegas = (v) => cuenta(v, (o) => o.pega) * 2 > v.eps.size;
    const puesto = (v) => [...v.eps].reduce((a, [f, o]) => a + f.ops.indexOf(o), 0) / v.eps.size;
    const bien = (v) => { const n = cuenta(v, (o) => o.subs_es === "si" || o.audio.some((a) => a === "es" || a === "lat")); return n * 2 >= filas.length ? n : 0; };
    return [...vs.values()].map((v) => ({ ...v, subs: subs(v), bien: bien(v), pega: pegas(v), puesto: puesto(v), seeds: Math.min(...[...v.eps.values()].map((o) => o.seeds ?? 0)) }))
      .sort((a, b) => a.pega - b.pega || b.bien - a.bien || b.eps.size - a.eps.size || a.puesto - b.puesto || b.seeds - a.seeds);
  }
  const deFila = (f) => f.suya || f.ops?.find((o) => clave(o) === elegida) || f.ops?.[0] || null;

  function pintaTodo() {
    if (panel.vuelta !== vuelta) return;
    const listas = filas.filter((f) => f.ops || f.error).length, vs = versiones();
    if (!tocada && vs.length) elegida = [...vs].sort((a, b) => suele(b) - suele(a))[0].k;  // la que más se haya bajado de esta serie; si ninguna, la primera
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
        el("div", { class: "med-prov-n" }, !o ? el("span", { class: "muted small" }, f.error || (f.ops ? `Aún no hay ninguno en tus est.idiomas${solo ? "" : ": se seguirá buscando"}` : "Mirando…"))
          : resumen(o, elegida && clave(o) !== elegida && !f.suya ? "no está en esa versión" : null, o.pack ? "de un pack: solo este capítulo" : null)),
        f.ops?.length > 1 ? el("button", { class: "btn btn-sm", "aria-expanded": String(f.abierta), onclick: () => { f.abierta = !f.abierta; pintaTodo(); } }, f.abierta ? "Cerrar" : "Cambiar") : null,
        f.abierta ? el("ul", { class: "med-otras" }, f.ops.map((x) => el("li", {}, el("button", { class: x === o ? "on" : "", onclick: () => { f.suya = x; f.si = true; f.abierta = false; pintaTodo(); } },
          resumen(x, x.pack ? "de un pack: solo este capítulo" : null))))) : null);
    })) : "",
    el("p", { class: "muted small" }, [quedan > 0 ? solo ? `Son los ${pide.length} primeros: los otros ${quedan}, después.` : `Los otros ${quedan} que faltan irán con el mismo criterio.` : null,
      solo || !vs.length ? null : elegida ? "De los que salgan se baja el primero que haya. Si en una semana aparece el de esta versión, lo remplaza." : "De los que salgan se baja el primero que haya. Si en una semana aparece en la calidad que prefieres, lo remplaza."].filter(Boolean).join(" ")),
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
        const q = new URLSearchParams({ tipo: "series", id: t.id, temporada: f.s, episodio: f.e, idioma: lang, limite: 50, esperar: true, ...(prefs ? { calidad: prefs.calidad || 0, gb: prefs.gb || 0 } : {}) });
        f.ops = (await api(`/api/medios/opciones?${q}`)).opciones.filter(sirve);
      } catch (e) {
        f.error = e.message;
      }
      pintaTodo();
    }
  }));
  return null;
}
