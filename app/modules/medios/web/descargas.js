// Lo que se está bajando: las tarjetas de cada título y lo que se puede hacer con cada descarga.
import { api, el, fmtBytes, toast } from "/js/api.js";
import { idioma } from "./comun.js";
import { $, aviso, cap, deHash, deId, dia, est, hora, num, sirve, temp, trae, ver } from "./pantalla.js";
import { resumen } from "./seguir.js";
import { abrir, cartel } from "./titulos.js";

/** Lo que se acaba de pedir y qBittorrent aún no refleja: se enseña ya, y se pregunta más a menudo hasta que lo haga. */
export const pidiendo = new Map();  // hash → {pausa: true | false} o {quita: true}, y `hasta` cuándo se espera
export let prisa;
const PIDIENDO = (p) => (p.quita ? "quitando…" : p.pausa ? "pausando…" : "reanudando…");

export async function pide(ds, que) {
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
  const ds = new Map(est.titulos.flatMap((v) => v.descargas).map((d) => [d.hash, d]));
  for (const [h, p] of pidiendo) {
    const d = ds.get(h);
    if (!d || Date.now() > p.hasta || !p.quita && (d.done || d.paused === p.pausa)) pidiendo.delete(h);
  }
  clearTimeout(prisa);
  if (pidiendo.size) prisa = setTimeout(descargas, 700);
}
export const comoVa = (d) => (pidiendo.has(d.hash) ? PIDIENDO(pidiendo.get(d.hash)) : d.eligiendo ? "preparando" : `${Math.floor(d.progress * 100)}%${d.paused ? " · en pausa" : d.parado && d.cambia && !d.auto ? ` · parado, se cambia a las ${hora(d.cambia)}` : d.parado ? (d.auto ? " · parado, buscando otro" : " · parado") : d.cambia ? ` · parado, se cambia a las ${hora(d.cambia)}` : d.state?.startsWith("queued") ? " · en cola" : ""}`);

export function queTrae(d) {
  if (!d.episodios) return d.pack === "varias" ? "Varias temporadas" : d.temporada != null ? temp(d.temporada) : "Película";
  if (d.episodios.length > 3) return `${cap(d.episodios.length)} de la ${d.episodios[0][0]}`;
  return d.episodios.map(([s, e]) => num(s, e)).join(", ");
}

/** Las descargas de una película, una temporada o un episodio, por orden de capítulo y con lo que se puede hacer con ellas. Se
 *  refresca solo. En una temporada, cada una se puede cambiar por otra; en lo demás, las otras ya están debajo. */
export function enCurso(t, s, e, emitidos) {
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
      const q = new URLSearchParams({ tipo: "series", id: t.id, temporada: uno(d) ? d.episodios[0][0] : s, idioma: est.lengua, limite: 50, esperar: true });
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
      d.sospecha ? el("span", { class: "small med-ojo" }, `Parado: ${d.sospecha}. Mejor quítalo y elige otro.`) : null,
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
const SUBS = { pendiente: ["comprobando subs", ""], bajados: ["subs añadidos", "ok"], incluidos: ["con subs en español", "ok"],
  faltan: ["sin subs en español", "warn"], error: ["subs sin comprobar", "bad"] };

/** Cómo van los subtítulos de una descarga terminada y, si faltan, un botón para volver a mirar. */
export function subs(d) {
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
  const bajan = (est.titulos.find((v) => (v.id || v.descargas[0]?.hash) === k)?.descargas || []).filter((d) => !d.done);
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
      est.deDescargas = true;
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
  const ns = est.titulos.slice(0, 24).map(tarjeta), caja = $("med-descargas").querySelector(".med-titulos");
  if (!ns.length) $("med-descargas").replaceChildren(aviso("Aquí sale lo que descargues y las series que sigas."));
  else if (!caja) $("med-descargas").replaceChildren(el("ul", { class: "med-titulos" }, ns));
  else if (ns.length !== caja.children.length || ns.some((n, i) => caja.children[i] !== n)) caja.replaceChildren(...ns);
  est.alRefrescar?.();
}

export async function descargas() {
  try {
    const d = await api("/api/medios/descargas");
    est.titulos = d.titulos;
    est.idiomas = d.idiomas.filter((k) => k !== "lat" || !d.idiomas.includes("es")).map((k) => (["es", "lat"].includes(k) ? ["es", "Español"] : [k, idioma(k)[0].toUpperCase() + idioma(k).slice(1)]));
    cumplido();
    repinta();
  } catch (e) {
    if (e.message !== "no autenticado") $("med-descargas").replaceChildren(aviso(e.message, true));
  }
}
