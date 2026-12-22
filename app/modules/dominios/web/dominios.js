// Dominios: la vista #dominios. Una lista de dominios (tocar uno abre su ficha: comprobarlo, cambiarlo, borrarlo) y otra
// de certificados. Las protecciones de verdad están en el servidor: aquí solo se quita lo que allí se rechazaría.
import { api, el, toast } from "/js/api.js";
import { renderChecks, switchInput } from "/js/modules.js";
import { closeSheet, focusSheet, initSheet, openSheet } from "/js/ui.js";
import { certCls, daysText, usable } from "./certs.js";

const $ = (id) => document.getElementById(id);
const PANEL = "Lleva al propio panel: no se cambia desde aquí, para no quedarte fuera.";
const FOREIGN = "Tiene opciones que el panel no toca (acceso, rutas, comodines o configuración propia): cámbialo en NPM.";
let st = null;

const isPanel = (h) => h.protected || h.port === st.panel_port;
const splitDomains = (v) => v.toLowerCase().split(/[\s,]+/).filter(Boolean);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Pide un cambio y pinta lo que quede. `btn` se bloquea mientras (con `busy` de texto, si se da). */
async function run(path, opts, btn, busy) {
  const old = btn?.textContent;
  if (btn) { btn.disabled = true; if (busy) btn.textContent = busy; }
  try {
    paint(await api(`/api/dominios/${path}`, opts));
    return true;
  } catch (e) {
    if (e.message !== "no autenticado") toast(e.message, true);
    return false;
  } finally {
    if (btn) { btn.disabled = false; if (busy) btn.textContent = old; }
  }
}

/* ---------- Lista de dominios ---------- */

function certBadge(h) {
  if (!h.enabled) return el("span", { class: "badge" }, "Apagado");
  if (!h.cert_id) return el("span", { class: "badge warn" }, "Sin HTTPS");
  const days = st.certs.find((c) => c.id === h.cert_id)?.days;
  return el("span", { class: `badge ${certCls(days)}`, title: "Lo que le queda a su certificado" }, `🔒 ${daysText(days)}`);
}

function hostRow(h) {
  const sw = switchInput(h.enabled);
  sw.input.id = `dom-switch-${h.id}`;
  sw.input.disabled = isPanel(h);
  sw.input.title = isPanel(h) ? PANEL : h.enabled ? "Activo: toca para apagarlo" : "Apagado: toca para activarlo";
  sw.input.setAttribute("aria-label", `${h.domains[0]} activo`);
  sw.input.onchange = async () => {
    const focused = document.activeElement === sw.input;
    sw.input.disabled = true;
    const ok = await run(`hosts/${h.id}/${sw.input.checked ? "enable" : "disable"}`, { method: "POST" });
    if (!ok) { sw.input.checked = h.enabled; sw.input.disabled = false; }
    if (focused && document.activeElement === document.body) $(sw.input.id)?.focus();
  };
  return el("li", { class: h.enabled ? "" : "off" },
    el("button", { class: "dom-main", type: "button", title: h.domains.join(", "), onclick: () => hostSheet(h) },
      el("span", { class: "dom-name" }, h.domains[0], h.domains.length > 1 ? el("span", { class: "muted small" }, ` +${h.domains.length - 1}`) : null),
      el("span", { class: "dom-sub" }, `→ ${h.forward}`)),
    certBadge(h), sw.node);
}

function suggestBox() {
  if (!st.suggestions.length) return [];
  return [el("div", { class: "dom-suggest" },
    el("h2", { class: "section-title" }, "Contenedores sin dominio"),
    el("div", { class: "chips" }, st.suggestions.map((s) => el("button", { type: "button", title: `Crear un dominio para ${s.container}`,
      onclick: () => newSheet(s.forward) }, `+ ${s.container}`, el("span", { class: "muted mono" }, `:${s.port}`)))))];
}

/* ---------- Ficha ---------- */

const RESULT = { ok: ["Todo bien", "ok"], warn: ["Funciona, con pegas", "warn"], bad: ["No va", "bad"] };

function domainSheet(...args) {
  const opener = document.activeElement;
  initSheet();
  openSheet(...args);
  $("usheet").classList.add("dom-sheet");
  focusSheet(() => {
    $("usheet").classList.remove("dom-sheet");
    (opener.isConnected && !opener.disabled ? opener : $("dom-new")).focus();
  });
}

function resultCard(r) {
  const list = el("div", {});
  renderChecks(list, r.steps.map((s) => ({ ok: s.state === "ok", level: s.state, label: s.name, detail: s.detail })));
  return el("div", { class: "dom-result" },
    el("div", { class: "dom-result-head" }, el("b", {}, r.domain), el("span", { class: `badge ${RESULT[r.state][1]}` }, RESULT[r.state][0])), list);
}

async function checkAll() {
  const btn = $("dom-check-all");
  const out = el("div", { class: "dom-check", "aria-live": "polite" },
    el("p", { class: "muted small" }, "Comprobando desde el servidor…"));
  domainSheet("Comprobar todos", "DNS, certificado y web de cada dominio activo", out);
  btn.disabled = true;
  try {
    const { results, disabled } = await api("/api/dominios/check");
    const count = (state) => results.filter((r) => r.state === state).length;
    const summary = results.length
      ? `${count("ok")} sin problemas · ${count("warn")} con avisos · ${count("bad")} con fallos`
      : "No hay dominios activos.";
    out.replaceChildren(el("p", {}, summary + (disabled ? ` · Hosts apagados sin comprobar: ${disabled}` : "")),
      ...results.map(resultCard));
  } catch (e) {
    out.replaceChildren(el("p", { class: "form-error" }, e.message));
  } finally {
    btn.disabled = false;
  }
}

function checkBox(h) {
  const out = el("div", { class: "dom-check", "aria-live": "polite" });
  const go = el("button", { class: "btn", type: "button", disabled: !h.enabled, title: h.enabled ? null : "Actívalo para comprobarlo",
    onclick: async () => {
      if (go.hasAttribute("aria-busy")) return;
      go.setAttribute("aria-busy", "true");
      out.replaceChildren(el("p", { class: "muted small" }, "Comprobando desde el servidor…"));
      try {
        const results = await api(`/api/dominios/hosts/${h.id}/check`);
        out.replaceChildren(...results.map(resultCard));
      } catch (e) {
        out.replaceChildren(el("p", { class: "form-error" }, e.message));
      } finally {
        go.removeAttribute("aria-busy");
      }
    } }, "Comprobar");
  const url = `${h.cert_id ? "https" : "http"}://${h.domains[0]}`;
  return [el("div", { class: "btn-row" }, go,
    h.domains[0].includes("*") ? null : el("a", { class: "btn", href: url, target: "_blank", rel: "noopener" }, "Abrir ↗")), out];
}

function hostSheet(h) {
  const panel = isPanel(h);
  const why = panel ? PANEL : h.managed ? null : FOREIGN;
  domainSheet(h.domains[0], `→ ${h.forward}`, ...checkBox(h),
    why ? el("p", { class: "dom-note" }, why) : hostForm(h),
    panel ? null : el("button", { class: "btn", type: "button", onclick: async (e) => {
      if (!confirm(`¿Borrar ${h.domains.join(", ")} de NPM? Dejará de verse desde fuera.`)) return;
      if (await run(`hosts/${h.id}`, { method: "DELETE" }, e.currentTarget)) { closeSheet(); toast("Dominio borrado"); }
    } }, "Borrar dominio"));
}

function newSheet(forward = "") {
  domainSheet("Nuevo dominio", "En Nginx Proxy Manager", hostForm(null, forward));
}

function hostForm(h, forward = "") {
  const text = { type: "text", autocapitalize: "off", autocomplete: "off", spellcheck: "false" };
  const domains = el("input", { ...text, value: h ? h.domains.join(", ") : "", placeholder: "app.example.com" });
  const dest = el("input", { ...text, value: h ? h.forward : forward, placeholder: "http://jellyfin:8096", list: "dom-targets" });
  const targets = el("datalist", { id: "dom-targets" }, st.suggestions.filter((s) => s.forward)
    .map((s) => el("option", { value: s.forward }, s.container)));
  const cert = el("select", {});
  let chosen = h ? String(h.cert_id) : null;  // sin elegir nada, el que ya haya para ese dominio y, si no, uno nuevo
  const fillCerts = () => {
    const list = usable(st.certs, splitDomains(domains.value), h?.cert_id);
    cert.replaceChildren(
      ...list.map((c) => el("option", { value: String(c.id) }, `${c.name} · ${daysText(c.days)}`)),
      el("option", { value: "new" }, "Pedir uno nuevo (Let's Encrypt)"),
      el("option", { value: "0" }, "Sin HTTPS"));
    cert.value = [...cert.options].some((o) => o.value === chosen) ? chosen : cert.options[0].value;
  };
  cert.onchange = () => { chosen = cert.value; };
  domains.oninput = fillCerts;
  fillCerts();
  const ws = switchInput(h?.websockets);
  const save = el("button", { class: "btn btn-primary", type: "submit" }, h ? "Guardar" : "Crear dominio");
  return el("form", { class: "form", onsubmit: async (e) => {
    e.preventDefault();
    const fresh = cert.value === "new";
    const body = { domains: splitDomains(domains.value), forward: dest.value.trim(), cert: fresh ? "new" : Number(cert.value), websockets: ws.input.checked };
    const ok = await run(h ? `hosts/${h.id}` : "hosts", { method: h ? "PUT" : "POST", body }, save, fresh ? "Pidiendo certificado…" : "Guardando…");
    if (ok) { closeSheet(); toast(h ? "Cambiado" : "Dominio creado"); }
  } },
    el("label", {}, "Dominio", domains, el("span", { class: "help" }, "Puedes poner varios, separados por comas")),
    el("label", {}, "A dónde lleva", dest, targets, el("span", { class: "help" }, "Un contenedor o una IP, con su puerto")),
    el("label", {}, "Certificado", cert,
      el("span", { class: "help" }, "Pedir uno nuevo tarda un poco, y el dominio tiene que apuntar ya a este servidor")),
    el("label", { class: "inline" }, el("span", {}, "Websockets", el("div", { class: "help" }, "Para apps con terminal, chat o avisos en directo")), ws.node),
    save);
}

/* ---------- Certificados ---------- */

function certRow(c) {
  const users = [...c.used_by.map((id) => st.hosts.find((h) => h.id === id)?.domains[0] || `#${id}`), ...(c.others || [])];
  const acts = [];
  if (users.length && c.provider === "letsencrypt") {  // los subidos a mano no los puede renovar NPM
    acts.push(el("button", { class: "btn btn-sm", type: "button", "aria-label": `Renovar certificado ${c.name}`, onclick: async (e) => {
      if (await run(`certs/${c.id}/renew`, { method: "POST" }, e.currentTarget, "Renovando…")) toast("Certificado renovado");
    } }, "Renovar"));
  }
  if (!users.length && c.others) {  // sin `others` no se sabe si lo usa una redirección o un stream
    acts.push(el("button", { class: "btn btn-sm", type: "button", "aria-label": `Borrar certificado ${c.name}`, onclick: (e) => {
      if (confirm(`¿Borrar el certificado ${c.name} de NPM?`)) run(`certs/${c.id}`, { method: "DELETE" }, e.currentTarget);
    } }, "Borrar"));
  }
  return el("li", {},
    el("div", { class: "dom-main", title: c.domains.join(", ") },
      el("span", { class: "dom-name" }, c.name),
      el("span", { class: "dom-sub" }, users.length ? `lo usa ${users.join(", ")}`
        : c.others ? "no lo usa nadie" : "NPM no deja ver si lo usa algo más")),
    el("span", { class: `badge ${certCls(c.days)}` }, daysText(c.days)), acts);
}

/* ---------- Pintar ---------- */

function none(title, text, retry = false) {
  return el("div", { class: "dom-none" },
    el("div", { class: "dom-none-ico", "aria-hidden": "true" }, "◎"),
    el("p", {}, el("b", {}, title)), el("p", { class: "muted small" }, text),
    el("div", { class: "btn-row" },
      retry ? el("button", { class: "btn", type: "button", onclick: show }, "Reintentar") : null,
      el("a", { class: "btn btn-primary", href: "#modules/conexiones/npm" }, retry ? "Revisar la conexión" : "Conectar")));
}

function paint(s) {
  st = s;
  $("dom-cols").hidden = $("dom-tabs").hidden = !s.connected;
  $("dom-empty").replaceChildren(...(s.connected ? [] : [none("Falta conectar Nginx Proxy Manager",
    "Con su dirección y tu cuenta, tus dominios salen aquí. Se pone una vez y vale para todo el panel.")]));
  if (!s.connected) return;
  const off = s.hosts.filter((h) => !h.enabled).length;
  $("dom-count").textContent = plural(s.hosts.length, "dominio", "dominios") + (off ? ` · ${plural(off, "apagado", "apagados")}` : "");
  const line = (text) => [el("li", { class: "muted small" }, text)];
  $("dom-hosts").replaceChildren(...(s.hosts.length ? s.hosts.map(hostRow) : line("Aún no hay dominios en NPM: crea el primero con «+ Nuevo».")));
  $("dom-suggest").replaceChildren(...suggestBox());
  $("dom-certs").replaceChildren(...(s.certs.length ? s.certs.map(certRow) : line("No hay certificados en NPM.")));
}

export async function show() {
  if (!st) $("dom-empty").replaceChildren(el("p", { class: "muted small" }, "Cargando…"));
  try {
    paint(await api("/api/dominios"));
  } catch (e) {
    if (e.message === "no autenticado") return;
    st = null;  // NPM caído o la cuenta ya no vale: mejor decirlo que enseñar algo que puede no ser verdad
    $("dom-cols").hidden = $("dom-tabs").hidden = true;
    $("dom-empty").replaceChildren(none("No se puede hablar con Nginx Proxy Manager", e.message, true));
  }
}

export const leave = () => closeSheet();

export function init() {
  for (const b of $("dom-tabs").children) {
    b.onclick = () => {
      $("dom-cols").dataset.pane = b.dataset.pane;
      for (const x of $("dom-tabs").children) {
        x.classList.toggle("active", x === b);
        x.setAttribute("aria-pressed", String(x === b));
      }
    };
  }
  $("dom-check-all").onclick = checkAll;
  $("dom-refresh").onclick = show;
  $("dom-new").onclick = () => newSheet();
}
