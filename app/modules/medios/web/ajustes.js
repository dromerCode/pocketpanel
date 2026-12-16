// Proveedores (en la hoja ⚙ del módulo): añadir, encender, probar y, los autoalojados, medir lo que consumen.
// Se guarda solo, sin reiniciar el panel.
import { api, el, fmtAgo, toast } from "/js/api.js";
import { watchJob } from "/js/ui.js";
import { idioma, luz, mb, resumen, seg } from "./comun.js";

const URLP = "/api/medios/proveedores";
let box = null;
let abiertos = new Set();  // las fichas desplegadas, para que no se cierren al repintar

function interruptor(on, label, cambia) {
  const input = el("input", { type: "checkbox", role: "switch", "aria-label": label });
  input.checked = on;
  input.onchange = async () => {
    input.disabled = true;
    await cambia(input.checked);
  };
  return el("span", { class: "switch" }, input, el("span", {}));
}

/** Llama a la API, cuenta el error si lo hay y repinta siempre (así un interruptor que falla vuelve a su sitio). */
async function hacer(path, opts, bien) {
  try {
    const r = await api(path, opts);
    if (bien) toast(bien);
    if (r.tarea) seguir(r.tarea, "Proveedor local");
    await cargar();
    return r;
  } catch (e) {
    toast(e.message, true);
    await cargar();
    return null;
  }
}

function seguir(tarea, titulo) {
  watchJob(`/api/medios/tareas/${tarea}`, titulo, { ok: ["Terminado", true], failed: ["Ha fallado", false] }, cargar);
}

/* ---------- Consumo ---------- */

function semaforo(cabe) {
  const [cls, txt] = cabe == null ? ["", "sin medir"] : cabe ? ["ok", "dentro del presupuesto"] : ["bad", "pasa del presupuesto"];
  return el("span", { class: `badge ${cls}` }, txt);
}

function total(d) {
  const c = d.consumo;
  return el("div", { class: "med-total" },
    el("div", { class: "med-fila" }, el("b", {}, "Consumo del módulo"), semaforo(c.cabe)),
    el("p", { class: "small" }, resumen(c)),
    el("p", { class: "muted small" }, `Presupuesto: ${mb(c.presupuesto.reposo_mb)} en reposo y ${mb(c.presupuesto.uso_mb)} en uso. `
      + "«En uso» suma el pico de cada proveedor local y lo que crece el panel mientras busca."),
    c.locales ? null : el("button", { class: "btn btn-sm", disabled: !!d.midiendo, onclick: () => hacer("/api/medios/medir-panel", { method: "POST", body: {} }) },
      "Medir el coste en el panel"));
}

function prueba(x) {
  const fila = (k, v) => [el("dt", {}, k), el("dd", { class: "mono" }, v)];
  return el("dl", { class: "med-prueba" },
    fila("Encendido, sin buscar", mb(x.ram_reposo_mb)), fila("RAM buscando", `${mb(x.ram_media_mb)} de media, ${mb(x.ram_pico_mb)} de pico`),
    fila("CPU buscando", x.cpu_media == null ? "sin medir" : `${x.cpu_media.toLocaleString("es-ES")} %`),
    fila("Respuesta", `${seg(x.p50_ms)} (p50), ${seg(x.p95_ms)} (p95)`), fila("Arranque en frío", seg(x.arranque_ms)),
    fila("Coste en el panel", mb(x.panel_mb)),
    fila("Búsquedas", `${x.titulos.length - x.errores} de ${x.titulos.length} bien, ${x.streams} resultados`),
    x.repetidos ? fila("Ojo", `${x.repetidos} títulos ya los tenía guardados: los contesta más deprisa`) : []);
}

function consumo(p) {
  const c = p.consumo;
  return el("div", { class: "med-sub" },
    el("div", { class: "med-fila" }, el("b", {}, "Consumo"), semaforo(c.cabe)),
    c.medido ? el("p", { class: "small" }, `${p.local.modo === "demanda" ? "Parado en reposo: 0 MB" : `En reposo: ${mb(c.reposo_mb)}`} · pico en uso: ${mb(c.uso_mb)}`) : null,
    c.otras_fuentes ? el("p", { class: "small med-ojo" }, "Se midió con otras fuentes: vuelve a medir.") : null,
    c.prueba ? [el("p", { class: "muted small" }, `Medido ${fmtAgo(c.prueba.fecha)}`), prueba(c.prueba)] : el("p", { class: "muted small" }, "Sin medir."),
    el("button", { class: "btn btn-sm", disabled: !!p.bloqueo || ["no existe", "desconocido"].includes(p.contenedor),
      onclick: async () => {
        if (p.contenedor !== "en marcha" || confirm("Durante algo más de un minuto este proveedor no contestará a las búsquedas.\n\n¿Medir ahora?")) {
          await hacer(`${URLP}/${p.id}/medir`, { method: "POST", body: {} });
        }
      } }, "Medir consumo"));
}

/* ---------- Un proveedor ---------- */

function campo(label, input) {
  return el("label", {}, label, input);
}

function probar(p) {
  const out = el("p", { class: "small", "aria-live": "polite" });
  const btn = el("button", { class: "btn btn-sm", onclick: async () => {
    btn.disabled = true;
    out.textContent = p.contenedor === "parado" ? "Arrancando y probando…" : "Probando…";
    try {
      const r = await api(`${URLP}/${p.id}/probar`, { method: "POST", body: {} });
      out.textContent = !r.ok ? `✗ ${r.error}`
        : [`✓ ${r.ms} ms`, `${r.streams} streams`, `${r.con_hash} con torrent`, r.inutiles ? `${r.inutiles} inútiles (solo debrid)` : null,
          r.idiomas.length ? r.idiomas.map(idioma).join(", ") : null].filter(Boolean).join(" · ");
      if (r.ok && !r.con_hash) out.textContent += r.inutiles ? ". No sirve sin debrid." : ". Puede que necesite configuración.";
    } catch (e) {
      out.textContent = `✗ ${e.message}`;
    }
    btn.disabled = false;
  } }, "Probar");
  return [btn, out];
}

function ajustesLocal(p) {
  const cambia = (body) => hacer(`${URLP}/${p.id}`, { method: "PUT", body });
  const modo = el("select", {}, el("option", { value: "demanda" }, "Bajo demanda: se enciende al buscar"),
    el("option", { value: "siempre" }, "Siempre encendido"));
  modo.value = p.local.modo;
  modo.onchange = () => cambia({ modo: modo.value });
  const checks = p.fuentes.map((f) => {
    const i = el("input", { type: "checkbox" });
    i.checked = p.local.fuentes.includes(f.id);
    i.dataset.id = f.id;
    return el("label", { class: "med-check" }, i, f.nombre);
  });
  const guardar = el("button", { class: "btn btn-sm", onclick: () =>
    cambia({ fuentes: checks.map((c) => c.firstChild).filter((i) => i.checked).map((i) => i.dataset.id) }) }, "Guardar fuentes");
  return [
    el("div", { class: "form" }, campo("Modo", modo)),
    el("p", { class: "muted small" }, `Contenedor: ${p.contenedor} · arranque en frío: ${seg(p.local.arranque_ms)}`),
    el("div", { class: "med-sub" }, el("b", {}, "Fuentes"), el("div", { class: "med-checks" }, checks), guardar),
    consumo(p)];
}

function ajustesUrl(p, d) {
  const url = el("input", { type: "url", autocapitalize: "off", spellcheck: "false", placeholder: "https://…/manifest.json" });
  const formato = el("select", {}, d.formatos.map((f) => el("option", { value: f }, f)));
  formato.value = p.formato;
  return [
    el("p", { class: "muted small" }, `${p.base}${p.config ? " · con configuración guardada" : ""}`),
    el("form", { class: "form", onsubmit: (e) => {
      e.preventDefault();
      hacer(`${URLP}/${p.id}`, { method: "PUT", body: { formato: formato.value, ...(url.value.trim() ? { url: url.value.trim() } : {}) } }, "Guardado");
    } }, campo("Cambiar la dirección (la del manifest, con su configuración)", url), campo("Cómo escribe los resultados", formato),
    el("button", { class: "btn btn-sm" }, "Guardar dirección"))];
}

function comunes(p) {
  const nombre = el("input", { type: "text", maxlength: 40, required: true });
  const espera = el("input", { type: "number", min: 2, max: 60, placeholder: "la general" });
  const prioridad = el("input", { type: "number", min: 0, max: 999, required: true });
  [nombre.value, espera.value, prioridad.value] = [p.nombre, p.timeout ?? "", p.prioridad];
  return el("form", { class: "form", onsubmit: (e) => {
    e.preventDefault();
    hacer(`${URLP}/${p.id}`, { method: "PUT", body: { nombre: nombre.value, prioridad: Number(prioridad.value),
      timeout: espera.value === "" ? null : Number(espera.value) } }, "Guardado");
  } }, campo("Nombre", nombre), campo("Espera máxima (segundos)", espera), campo("Prioridad (0 = primero)", prioridad),
  el("button", { class: "btn btn-sm" }, "Guardar"));
}

function ficha(p, d) {
  const local = p.tipo === "local";
  const e = { ...p.estado, contenedor: p.contenedor };
  const sub = p.bloqueo || (!p.activo ? "apagado" : p.contenedor === "parado" ? "en reposo" : e.error || (e.ms != null ? `${e.ms} ms` : "sin comprobar"));
  const det = el("details", { class: "med-prov" },
    el("summary", {}, p.activo ? luz(e) : el("i", { class: "light" }), el("span", { class: "med-prov-n" }, el("b", {}, p.nombre),
      el("span", { class: "muted small" }, sub)), interruptor(p.activo, `Activar ${p.nombre}`, (on) =>
      (local ? hacer(`${URLP}/${p.id}/${on ? "activar" : "desactivar"}`, { method: "POST", body: {} })
        : hacer(`${URLP}/${p.id}`, { method: "PUT", body: { activo: on } })))),
    el("div", { class: "med-prov-b" }, p.contenedor === "no existe" ? null : probar(p),
      local ? ajustesLocal(p) : ajustesUrl(p, d), comunes(p),
      el("button", { class: "btn btn-sm btn-danger", onclick: () => {
        if (confirm(local ? `¿Quitar ${p.nombre}? Se borra su contenedor; el volumen con sus datos se queda en Docker.` : `¿Quitar ${p.nombre}?`)) {
          hacer(`${URLP}/${p.id}`, { method: "DELETE" }, "Quitado");
        }
      } }, "Quitar")));
  det.open = abiertos.has(p.id);
  det.ontoggle = () => (det.open ? abiertos.add(p.id) : abiertos.delete(p.id));
  return det;
}

/* ---------- Añadir ---------- */

function anadir(d) {
  const crear = (body) => hacer(URLP, { method: "POST", body }, "Añadido, apagado: pruébalo y enciéndelo").then((r) => {
    if (r) { abiertos.add(r.id); cargar(); }
  });
  const url = el("input", { type: "url", required: true, autocapitalize: "off", spellcheck: "false", placeholder: "https://…/manifest.json" });
  const fila = (t, body) => el("li", {}, el("div", {}, el("b", {}, t.nombre), el("p", { class: "muted small" }, t.notas)),
    el("button", { class: "btn btn-sm", onclick: () => crear(body) }, "Añadir"));
  return el("details", { class: "med-prov", open: !d.proveedores.length },
    el("summary", {}, el("span", { class: "med-prov-n" }, el("b", {}, "Añadir un proveedor"))),
    el("div", { class: "med-prov-b" },
      d.locales.length ? [el("h3", { class: "section-title" }, "En tu servidor"), el("ul", { class: "med-plantillas" }, d.locales.map((t) => fila(t, { local: t.id })))] : null,
      el("h3", { class: "section-title" }, "Por URL"),
      el("ul", { class: "med-plantillas" }, d.plantillas.map((t) => fila(t, { plantilla: t.id }))),
      el("form", { class: "form", onsubmit: (e) => { e.preventDefault(); crear({ url: url.value.trim() }); } },
        campo("Otro addon de Stremio que dé torrents", url), el("button", { class: "btn btn-sm" }, "Añadir"))));
}

/** Lo que piden sus condiciones de uso: el logo, tal cual, y este aviso (en inglés, literal). */
function tmdb() {
  return el("div", { class: "med-tmdb" },
    el("a", { href: "https://www.themoviedb.org", target: "_blank", rel: "noopener" }, el("img", { src: new URL("tmdb.svg", import.meta.url).href, alt: "TMDB" })),
    el("p", { class: "muted small" }, "This product uses the TMDB API but is not endorsed or certified by TMDB."));
}

async function cargar() {
  const mia = box;
  if (!mia) return;
  try {
    const d = await api(URLP);
    if (mia !== box) return;
    mia.replaceChildren(el("h2", { class: "section-title" }, "Proveedores"),
      ...d.proveedores.map((p) => ficha(p, d)), anadir(d), total(d), tmdb());
  } catch (e) {
    mia.replaceChildren(el("p", { class: "form-error" }, e.message));
  }
}

export function settings() {
  box = el("div", { class: "med-ajustes" }, el("p", { class: "muted small" }, "Cargando los proveedores…"));
  abiertos = new Set();
  cargar();
  return box;
}
