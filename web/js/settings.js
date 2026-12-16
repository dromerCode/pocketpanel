// Ajustes generales: una hoja con tres partes. General (config.yml), Conexiones (las cuentas de otros programas que usa el
// panel, app/connections.py) y API keys (apikeys.js). Se puede abrir en una: #modules/conexiones/qbittorrent.
import { api, el, toast } from "./api.js";
import { keysSection } from "./apikeys.js";
import { applySuggestions, closeSheet, field, restarting, sheet } from "./modules.js";

const TABS = [["general", "General", generalTab], ["conexiones", "Conexiones", connectionsTab], ["claves", "API keys", keysSection]];
export const isTab = (id) => TABS.some(([t]) => t === id);

/** `general`: {fields, values} de /api/modules. `open`: la conexión que sale ya desplegada. */
export function openSettings(general, tab = "general", open = null) {
  const body = el("div", { class: "set-body" });
  const bar = el("div", { class: "seg set-tabs", role: "tablist" });
  const pick = (id) => {
    for (const b of bar.children) {
      b.classList.toggle("active", b.dataset.tab === id);
      b.setAttribute("aria-selected", String(b.dataset.tab === id));
    }
    history.replaceState(null, "", `#modules/${id}`);  // al guardar se recarga la página: que vuelva aquí
    body.replaceChildren(TABS.find(([t]) => t === id)[2](general, open));
    open = null;
  };
  bar.append(...TABS.map(([id, label]) => el("button", { class: "seg-btn", type: "button", role: "tab", "data-tab": id,
    onclick: () => pick(id) }, label)));
  sheet("⚙", "Ajustes generales", "", bar, body);
  document.getElementById("msheet").classList.add("is-settings");  // más grande: que quepa todo a la vista
  pick(tab);
}

/* ---------- General ---------- */

function generalTab(general) {
  const fields = general.fields.map((f) => [f.key, field(f, general.values[f.key])]);
  const error = el("p", { class: "form-error", role: "alert" });
  async function save() {
    error.textContent = "";
    try {
      await api("/api/settings", { method: "PUT", body: { values: Object.fromEntries(fields.map(([k, f]) => [k, f.get()])) } });
      closeSheet();
      restarting();
    } catch (e) {
      error.textContent = e.message;
    }
  }
  return el("div", { class: "set-tab" }, el("div", { class: "form" }, fields.map(([, f]) => f.node)), error,
    el("button", { class: "btn btn-primary", type: "button", onclick: save }, "Guardar y reiniciar"));
}

/* ---------- Conexiones ---------- */

function connectionsTab(_, open) {
  const list = el("div", { class: "conns" }, el("p", { class: "muted small" }, "Cargando…"));
  api("/api/connections").then((cs) => list.replaceChildren(...cs.map((c) => connection(c, c.name === open))))
    .catch((e) => list.replaceChildren(el("p", { class: "form-error" }, e.message)));
  return el("div", { class: "set-tab" },
    el("p", { class: "muted small" }, "Los programas que usa el panel. Se ponen una vez y valen para todo. Lo que dejes sin conectar no se usa."), list);
}

function connection(c, open) {
  const badge = el("span", { class: "badge" });
  const why = el("p", { class: "conn-why small", hidden: true });
  const state = (text, cls, detail = "") => {
    badge.textContent = text;
    badge.className = `badge ${cls}`;
    why.textContent = detail;
    why.hidden = !detail;
  };
  async function check(values) {
    state("Probando…", "");
    try {
      const r = await api(`/api/connections/${c.name}/check`, { method: "POST", body: { values } });
      state(r.ok ? "Conecta" : "No conecta", r.ok ? "ok" : "bad", r.detail);
    } catch (e) {
      state("No conecta", "bad", e.message);
    }
  }
  const body = el("div", { class: "conn-body" });
  let built = false;
  const box = el("details", { class: "conn", ontoggle: () => {
    if (!box.open || built) return;
    built = true;
    body.append(...form(c, check));
  } },
    el("summary", {}, el("span", { class: "mod-icon" }, c.icon),
      el("span", { class: "conn-text" }, el("b", {}, c.title), el("span", { class: "muted small" }, c.desc)), badge),
    body);
  if (c.connected) check({});
  else state("Sin conectar", "");
  box.open = open;
  if (open) setTimeout(() => box.scrollIntoView({ block: "nearest" }), 50);
  body.append(why);
  return box;
}

function form(c, check) {
  const fields = c.fields.map((f) => [f.key, field(f, c.values[f.key])]);
  const values = () => Object.fromEntries(fields.map(([k, f]) => [k, f.get()]));
  const error = el("p", { class: "form-error", role: "alert" });
  const npm = c.name === "npm";  // su cuenta se comprueba al guardarla y vale al momento
  async function send(opts, done) {
    error.textContent = "";
    try {
      const r = await api(`/api/connections/${c.name}`, opts);
      for (const w of r.warnings || []) toast(w, true);
      if (r.restart) {
        closeSheet(true);
        return restarting();
      }
      toast(done);
      document.querySelector('.set-tabs [data-tab="conexiones"]').click();  // se vuelve a pintar
    } catch (e) {
      error.textContent = e.message;
    }
  }
  api(`/api/connections/${c.name}/suggest`).then((s) => applySuggestions(fields, s, c.connected)).catch(() => {});
  const touched = c.optional ? c.fields.some((f) => (f.type === "secret" ? c.values[f.key].set : c.values[f.key] !== f.default)) : c.connected;
  return [
    el("p", { class: "muted small" }, `Lo usa: ${c.used_by}`),
    el("div", { class: "form" }, fields.map(([, f]) => f.node)), error,
    el("div", { class: "btn-row" },
      el("button", { class: "btn btn-sm", type: "button", onclick: () => check(values()) }, "Probar"),
      el("button", { class: "btn btn-sm btn-primary", type: "button",
        onclick: () => send({ method: "PUT", body: { values: values() } }, `${c.title} conectado`) }, npm ? "Guardar" : "Guardar y reiniciar"),
      touched ? el("button", { class: "btn btn-sm", type: "button", onclick: () => {
        if (confirm(`¿Desconectar ${c.title}? Se borran del panel su dirección y sus claves.`)) send({ method: "DELETE" }, `${c.title} desconectado`);
      } }, "Desconectar") : null)];
}
