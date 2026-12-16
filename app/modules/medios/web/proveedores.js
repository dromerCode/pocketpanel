// Dónde se busca: los servicios conocidos, cada uno con su interruptor y, si se puede, en su instancia pública o en un
// contenedor de este servidor; y los que se añadan por URL. Se guarda solo, sin reiniciar el panel.
import { api, el, fmtAgo, toast } from "/js/api.js";
import { watchJob } from "/js/ui.js";
import { idioma, luz, mb, resumen, seg } from "./comun.js";

const URLP = "/api/medios/proveedores";
let box = null;
const abiertos = new Set();  // las fichas desplegadas, para que no se cierren al repintar
const elegido = new Map();   // servicio → "publico" | "local", mientras está apagado y se decide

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

function desplegable(id, cabecera, ...cuerpo) {
  const det = el("details", { class: "med-prov" }, el("summary", {}, cabecera), el("div", { class: "med-prov-b" }, cuerpo.flat(Infinity)));
  det.open = abiertos.has(id);
  det.ontoggle = () => (det.open ? abiertos.add(id) : abiertos.delete(id));
  return det;
}

/* ---------- Consumo ---------- */

function semaforo(cabe) {
  const [cls, txt] = cabe == null ? ["", "sin medir"] : cabe ? ["ok", "dentro del presupuesto"] : ["bad", "pasa del presupuesto"];
  return el("span", { class: `badge ${cls}` }, txt);
}

function total(d) {
  const c = d.consumo;
  return desplegable("consumo", [el("span", { class: "med-prov-n" }, el("b", {}, "Consumo"), el("span", { class: "muted small" }, resumen(c))), semaforo(c.cabe)],
    el("p", { class: "muted small" }, `Presupuesto: ${mb(c.presupuesto.reposo_mb)} en reposo y ${mb(c.presupuesto.uso_mb)} en uso (se cambia en ⚙). `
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
  const chips = el("div", { class: "chips" }, p.fuentes.map((f) => {
    const on = p.local.fuentes.includes(f.id);
    return el("button", { type: "button", class: on ? "on" : "", "data-id": f.id, "aria-pressed": String(on), onclick: (e) =>
      e.currentTarget.setAttribute("aria-pressed", String(e.currentTarget.classList.toggle("on"))) }, f.nombre);
  }));
  const guardar = el("button", { class: "btn btn-sm", onclick: () =>
    cambia({ fuentes: [...chips.children].filter((b) => b.classList.contains("on")).map((b) => b.dataset.id) }) }, "Guardar fuentes");
  return [
    el("div", { class: "form" }, campo("Modo", modo)),
    el("p", { class: "muted small" }, `Contenedor: ${p.contenedor} · arranque en frío: ${seg(p.local.arranque_ms)}`),
    el("div", { class: "med-sub" }, el("b", {}, "Dónde busca"), chips, guardar),
    consumo(p)];
}

/** Un desplegable con lo habitual; si lo que hay guardado es otra cosa, también sale. */
function elegir(opciones, valor) {
  const sabido = opciones.some(([v]) => v === valor);
  const s = el("select", {}, [...opciones, ...(sabido ? [] : [[valor, String(valor)]])].map(([v, t]) => el("option", { value: v ?? "" }, t)));
  s.value = valor ?? "";
  return s;
}

/** La dirección de su manifest: con su configuración dentro, así que no se enseña la que hay. */
function direccion(texto, boton, guardar) {
  const url = el("input", { type: "url", required: true, autocapitalize: "off", spellcheck: "false", placeholder: "https://…/manifest.json" });
  return el("form", { class: "form", onsubmit: (e) => { e.preventDefault(); guardar(url.value.trim()); } },
    campo(texto, url), el("button", { class: "btn btn-sm" }, boton));
}

function mas(p, d) {
  const cambia = (body) => hacer(`${URLP}/${p.id}`, { method: "PUT", body }, "Guardado");
  const espera = elegir([[null, "la general"], ...[5, 8, 15, 20, 30, 60].map((n) => [n, `${n} s`])], p.timeout);
  espera.onchange = () => cambia({ timeout: espera.value === "" ? null : Number(espera.value) });
  const orden = elegir([[0, "el primero"], [50, "normal"], [100, "el último"]], p.prioridad);
  orden.onchange = () => cambia({ prioridad: Number(orden.value) });
  const local = p.tipo === "local";
  const formato = el("select", {}, d.formatos.map((f) => el("option", { value: f }, f)));
  formato.value = p.formato;
  formato.onchange = () => cambia({ formato: formato.value });
  return desplegable(`${p.id}-mas`, el("span", { class: "med-prov-n small" }, "Más ajustes"),
    el("div", { class: "form" }, campo("Espera máxima", espera), campo("Orden al mostrar lo que encuentra", orden),
      local || p.plantilla ? null : campo("Cómo escribe los resultados", formato)),
    local ? null : [el("p", { class: "muted small" }, `${p.base}${p.config ? " · con configuración guardada" : ""}`),
      direccion("Cambiar la dirección de su manifest", "Guardar dirección", (url) => cambia({ url }))],
    el("button", { class: "btn btn-sm btn-danger", onclick: () => {
      if (confirm(local ? `¿Quitar ${p.nombre}? Se borra su contenedor; el volumen con sus datos se queda en Docker.` : `¿Quitar ${p.nombre}?`)) {
        hacer(`${URLP}/${p.id}`, { method: "DELETE" }, "Quitado");
      }
    } }, local ? "Borrar su contenedor" : p.plantilla ? "Olvidar sus ajustes" : "Quitar"));
}

const estado = (p) => p.bloqueo || (p.contenedor === "parado" ? "en reposo" : p.estado.error || (p.estado.ms != null ? `contesta en ${p.estado.ms} ms` : "sin comprobar"));

function encender(p, on) {
  return p.tipo === "local" ? hacer(`${URLP}/${p.id}/${on ? "activar" : "desactivar"}`, { method: "POST", body: {} })
    : hacer(`${URLP}/${p.id}`, { method: "PUT", body: { activo: on } }).then(async (r) => {
      if (!r || !on) return r;
      await api(`${URLP}/${p.id}/probar`, { method: "POST", body: {} }).catch(() => {});  // que se vea si contesta
      await cargar(false);
      return r;
    });
}

function cabecera(p, nombre, notas, cambia) {
  return [p?.activo ? luz({ ...p.estado, contenedor: p.contenedor }) : el("i", { class: "light" }),
    el("span", { class: "med-prov-n" }, el("b", {}, nombre), el("span", { class: "muted small" }, p && (p.activo || p.bloqueo) ? estado(p) : notas)),
    interruptor(!!p?.activo, `Buscar en ${nombre}`, cambia)];
}

/* ---------- Un servicio conocido ---------- */

function servicio(s, d) {
  const de = (id) => d.proveedores.find((p) => p.id === id);
  const pub = de(s.publico), loc = de(s.local);
  const donde = loc?.activo ? "local" : pub?.activo ? "publico" : elegido.get(s.id) || (loc ? "local" : "publico");
  const p = donde === "local" ? loc : pub;
  const falta = donde === "publico" && s.config && !p?.config;  // sin configurar no da nada

  /** Lo enciende donde toque, dándolo de alta si hace falta. El servidor apaga el otro. */
  async function pon(sitio, on) {
    let x = sitio === "local" ? loc : pub;
    if (!on) return encender(x, false);
    if (!x) {
      try {
        x = await api(URLP, { method: "POST", body: sitio === "local" ? { local: s.id } : { plantilla: s.id } });
      } catch (e) {
        toast(e.message, true);
        return cargar();
      }
    }
    return encender({ ...x, tipo: sitio === "local" ? "local" : "publico" }, true);
  }
  function cambiaSitio(sitio) {
    if (sitio === donde) return;
    elegido.set(s.id, sitio);
    if (!p?.activo) return cargar();
    if (sitio === "publico" || confirm(`Se creará un contenedor de ${s.nombre} en este servidor (la primera vez se descarga).\n\n¿Seguir?`)) pon(sitio, true);
  }
  const sitio = (id, texto) => el("button", { type: "button", class: `seg-btn ${donde === id ? "active" : ""}`, "aria-pressed": String(donde === id),
    onclick: () => cambiaSitio(id) }, texto);

  return desplegable(s.id, cabecera(p, s.nombre, s.notas, (on) => {
    if (on && falta) {
      abiertos.add(s.id);
      toast(`${s.nombre} necesita la dirección que te da su web`);
      return cargar();
    }
    return pon(donde, on);
  }),
  s.alojable ? el("div", { class: "seg med-sitio", role: "group", "aria-label": "Dónde corre" }, sitio("publico", "Instancia pública"), sitio("local", "En mi servidor")) : null,
  donde === "local" || p?.activo ? el("p", { class: "muted small" }, donde === "local" ? s.alojable.notas : s.notas) : null,  // apagado ya sale arriba
  s.alojable ? null : el("p", { class: "muted small" }, s.alojar),
  falta ? [el("p", { class: "small" }, "Configúralo en ", el("a", { class: "link", href: s.base, target: "_blank", rel: "noopener" }, "su web ↗"),
    ", copia la dirección de su manifest y pégala aquí."),
  direccion("Dirección de su manifest", "Guardar y activar", async (url) => {
    const r = p ? await hacer(`${URLP}/${p.id}`, { method: "PUT", body: { url } }) : await hacer(URLP, { method: "POST", body: { plantilla: s.id, url } });
    if (r) await encender({ ...r, tipo: "publico" }, true);
  })] : null,
  p && p.contenedor !== "no existe" && !falta ? probar(p) : null,
  p?.tipo === "local" && p.contenedor !== "no existe" ? ajustesLocal(p) : null,
  p && !falta ? mas(p, d) : null);
}

/* ---------- Los demás ---------- */

const otro = (p, d) => desplegable(p.id, cabecera(p, p.nombre, "apagado", (on) => encender(p, on)), probar(p), mas(p, d));

/** Lo que ayuda con los subtítulos: no da torrents. */
function ayudas(d) {
  return [el("h2", { class: "section-title" }, "Subtítulos"), ...d.ayudas.map((a) => el("div", { class: "med-prov med-ayuda" },
    el("span", { class: "med-prov-n" }, el("b", {}, a.nombre), el("span", { class: "muted small" }, a.notas)),
    interruptor(a.activo, a.nombre, (on) => hacer(`/api/medios/ayudas/${a.id}`, { method: "PUT", body: { activo: on } }))))];
}

function anadir() {
  return desplegable("anadir", el("span", { class: "med-prov-n" }, el("b", {}, "＋ Otro por su dirección"),
    el("span", { class: "muted small" }, "Cualquier addon de Stremio que dé torrents")),
  direccion("Dirección de su manifest", "Añadir", async (url) => {
    const r = await hacer(URLP, { method: "POST", body: { url } }, "Añadido, apagado: pruébalo y enciéndelo");
    if (r) {
      abiertos.delete("anadir");
      abiertos.add(r.id);
      cargar();
    }
  }));
}

/** Lo que piden sus condiciones de uso: el logo, tal cual, y este aviso (en inglés, literal). */
export function tmdb() {
  return el("div", { class: "med-tmdb" },
    el("a", { href: "https://www.themoviedb.org", target: "_blank", rel: "noopener" }, el("img", { src: new URL("tmdb.svg", import.meta.url).href, alt: "TMDB" })),
    el("p", { class: "muted small" }, "This product uses the TMDB API but is not endorsed or certified by TMDB."));
}

/** `siempre`: aunque se esté escribiendo en un campo (tras guardar algo). */
export async function cargar(siempre = true) {
  if (!siempre && box.contains(document.activeElement) && document.activeElement.matches("input, select")) return;
  try {
    const d = await api(URLP);
    const conocidos = new Set(d.servicios.flatMap((s) => [s.publico, s.local]));
    const otros = d.proveedores.filter((p) => !conocidos.has(p.id));
    const n = d.proveedores.filter((p) => p.activo).length;
    box.replaceChildren(el("p", { class: n ? "muted small" : "med-ojo small" }, n ? (n === 1 ? "1 encendido." : `${n} encendidos: se les pregunta a la vez.`) : "Enciende al menos uno para poder descargar."),
      ...d.servicios.map((s) => servicio(s, d)), ...otros.map((p) => otro(p, d)), anadir(), ...ayudas(d), total(d));
  } catch (e) {
    if (e.message !== "no autenticado") box.replaceChildren(el("p", { class: "form-error" }, e.message));
  }
}

export function montar(nodo) {
  box = nodo;
}
