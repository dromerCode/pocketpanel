// Dónde se busca: los servicios conocidos, cada uno con su interruptor, y los que se añadan por URL. Se guarda solo, sin reiniciar el panel.
import { api, el, toast } from "/js/api.js";
import { idioma, luz } from "./comun.js";

const URLP = "/api/medios/proveedores";
let box = null, boxSubs = null;
const abiertos = new Set();  // las fichas desplegadas, para que no se cierren al repintar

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
    await cargar();
    return r;
  } catch (e) {
    toast(e.message, true);
    await cargar();
    return null;
  }
}

function desplegable(id, cabecera, ...cuerpo) {
  const det = el("details", { class: "med-prov" }, el("summary", {}, cabecera), el("div", { class: "med-prov-b" }, cuerpo.flat(Infinity)));
  det.open = abiertos.has(id);
  det.ontoggle = () => (det.open ? abiertos.add(id) : abiertos.delete(id));
  return det;
}

/* ---------- Un proveedor ---------- */

function campo(label, input) {
  return el("label", {}, label, input);
}

function probar(p) {
  const out = el("p", { class: "small", "aria-live": "polite" });
  const btn = el("button", { class: "btn btn-sm", onclick: async () => {
    btn.disabled = true;
    out.textContent = "Probando…";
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
  const formato = el("select", {}, d.formatos.map((f) => el("option", { value: f }, f)));
  formato.value = p.formato;
  formato.onchange = () => cambia({ formato: formato.value });
  return desplegable(`${p.id}-mas`, el("span", { class: "med-prov-n small" }, "Más ajustes"),
    el("div", { class: "form" }, campo("Espera máxima", espera), campo("Orden al mostrar lo que encuentra", orden),
      p.plantilla ? null : campo("Cómo escribe los resultados", formato)),
    el("p", { class: "muted small" }, `${p.base}${p.config ? " · con configuración guardada" : ""}`),
    direccion("Cambiar la dirección de su manifest", "Guardar dirección", (url) => cambia({ url })),
    el("button", { class: "btn btn-sm btn-danger", onclick: () => {
      if (confirm(`¿Quitar ${p.nombre}?`)) {
        hacer(`${URLP}/${p.id}`, { method: "DELETE" }, "Quitado");
      }
    } }, p.plantilla ? "Olvidar sus ajustes" : "Quitar"));
}

const estado = (p) => p.estado.error || (p.estado.ms != null ? `contesta en ${p.estado.ms} ms` : "sin comprobar");

async function encender(p, on) {
  const r = await hacer(`${URLP}/${p.id}`, { method: "PUT", body: { activo: on } });
  if (!r || !on) return;
  await api(`${URLP}/${p.id}/probar`, { method: "POST", body: {} }).catch(() => {});  // que se vea si contesta
  await cargar(false);
}

function cabecera(p, nombre, notas, cambia) {
  return [p?.activo ? luz(p.estado) : el("i", { class: "light" }),
    el("span", { class: "med-prov-n" }, el("b", {}, nombre), el("span", { class: "muted small" }, p?.activo ? estado(p) : notas)),
    interruptor(!!p?.activo, `Buscar en ${nombre}`, cambia)];
}

/* ---------- Un servicio conocido ---------- */

function servicio(s, d) {
  const p = d.proveedores.find((x) => x.id === s.publico);
  const falta = s.config && !p?.config;  // sin configurar no da nada

  /** Lo enciende, dándolo de alta si hace falta. */
  async function pon(on) {
    if (on && falta) {
      abiertos.add(s.id);
      toast(`${s.nombre} necesita la dirección que te da su web`);
      return cargar();
    }
    const x = p || await hacer(URLP, { method: "POST", body: { plantilla: s.id } });
    return x && encender(x, on);
  }

  return desplegable(s.id, cabecera(p, s.nombre, s.notas, pon),
    p?.activo ? el("p", { class: "muted small" }, s.notas) : null,  // apagado ya sale arriba
    falta ? [el("p", { class: "small" }, "Configúralo en ", el("a", { class: "link", href: s.base, target: "_blank", rel: "noopener" }, "su web ↗"),
      ", copia la dirección de su manifest y pégala aquí."),
    direccion("Dirección de su manifest", "Guardar y activar", async (url) => {
      const r = p ? await hacer(`${URLP}/${p.id}`, { method: "PUT", body: { url } }) : await hacer(URLP, { method: "POST", body: { plantilla: s.id, url } });
      if (r) await encender(r, true);
    })] : null,
    p && !falta ? [probar(p), mas(p, d)] : null,
    !p && !falta ? el("p", { class: "muted small" }, "Enciéndelo para probarlo.") : null);
}

/* ---------- Los demás ---------- */

const otro = (p, d) => desplegable(p.id, cabecera(p, p.nombre, "apagado", (on) => encender(p, on)), probar(p), mas(p, d));

/** Lo que ayuda con los subtítulos: no da torrents. */
function ayudas(d) {
  return d.ayudas.map((a) => el("div", { class: "med-prov med-ayuda" },
    el("span", { class: "med-prov-n" }, el("b", {}, a.nombre), el("span", { class: "muted small" }, a.notas)),
    interruptor(a.activo, a.nombre, (on) => hacer(`/api/medios/ayudas/${a.id}`, { method: "PUT", body: { activo: on } }))));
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
    const conocidos = new Set(d.servicios.map((s) => s.publico));
    const otros = d.proveedores.filter((p) => !conocidos.has(p.id));
    const ninguno = !d.proveedores.some((p) => p.activo);
    if (ninguno) box.closest("details").open = true;  // sin eso no se puede descargar nada
    box.replaceChildren(...(ninguno ? [el("p", { class: "med-ojo small" }, "Enciende al menos uno para poder descargar.")] : []),
      ...d.servicios.map((s) => servicio(s, d)), ...otros.map((p) => otro(p, d)), anadir());
    boxSubs.replaceChildren(...ayudas(d));
  } catch (e) {
    if (e.message !== "no autenticado") box.replaceChildren(el("p", { class: "form-error" }, e.message));
  }
}

export function montar(nodo, subs) {
  box = nodo;
  boxSubs = subs;
}
