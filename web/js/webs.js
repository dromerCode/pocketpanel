// El widget Webs de Estado: si responden las webs y cuánto le queda a su certificado. Salen solas las de los hosts
// activos de Nginx Proxy Manager (si el panel tiene la cuenta) y las extra que se añadan con ✎. Sale siempre, también
// vacío (si no, no habría dónde pulsar ✎); oculto no pide nada.
import { api, el, toast } from "./api.js";
import { field } from "./modules.js";
import { closeSheet, initSheet, openSheet } from "./ui.js";
import { layoutReady } from "./widgets.js";

const $ = (id) => document.getElementById(id);
const widget = () => document.querySelector('#st-grid > [data-w="sites"]');
const empty = (npm) => el("li", { class: "muted small" }, "Sin webs: añade alguna con ✎", npm ? "" : " o ",
  npm ? "" : el("a", { class: "link", href: "#modules/conexiones/npm" }, "conecta Nginx Proxy Manager"));
const CODES = { 401: "pide contraseña", 403: "no deja pasar", 404: "no hay nada en esa dirección" };
let settings = null;
let bells = new Map();  // url -> su botón de avisos, para devolverle el foco al repintar

function bell(s) {
  const b = el("button", { class: `site-bell ${s.muted ? "off" : ""}`, type: "button", "aria-pressed": String(!!s.muted),
    "aria-label": `Silenciar ${s.name}`, title: s.muted ? "Silenciada: no avisa. Pulsa para que vuelva a avisar" : "Avisa si falla. Pulsa para silenciarla",
    onclick: () => mute(s) }, s.muted ? "🔕" : "🔔");
  bells.set(s.url, b);
  return b;
}

async function mute(s) {
  try {
    paint(await api("/api/webs/muted", { method: "PUT", body: { url: s.url, muted: !s.muted } }));
    bells.get(s.url)?.focus();
    toast(s.muted ? `${s.name} vuelve a avisar` : `${s.name} ya no avisa`);
  } catch (e) {
    toast(e.message, true);
  }
}

function siteRow(s) {
  const cert = s.cert_days == null ? "" : `🔒 ${s.cert_days} d`;
  const certCls = s.cert_days == null || s.cert_days > settings.cert_warn_days ? "" : s.cert_days <= 3 ? "cert-bad" : "cert-warn";
  return el("li", { title: s.source === "npm" ? "De Nginx Proxy Manager" : "Web extra" },
    el("i", { class: `dot ${s.ok === false ? "off" : ""}`, style: s.ok == null ? "background:var(--muted)" : null }),
    el("a", { class: "site-name", href: s.url, target: "_blank", rel: "noopener" }, s.name,
      el("span", { class: "site-src" }, s.source === "npm" ? "NPM" : "extra")),
    el("span", { class: "site-meta" }, s.ms != null ? `${s.ms} ms ` : "", el("span", { class: certCls }, cert)),
    bell(s),
    s.ok === false ? el("span", { class: "site-err" }, s.error, CODES[s.status] ? `: ${CODES[s.status]}` : "")
      : s.status >= 400 ? el("span", { class: "site-note" }, `Responde con ${s.status}: ${CODES[s.status] || "error"}`) : null);
}

function paint(r) {
  settings = r.settings;
  bells = new Map();
  $("webs-list").replaceChildren(...(r.sites.length ? r.sites.map(siteRow) : [empty(r.npm)]));
}

export async function loadWebs(fresh = false) {
  await layoutReady;
  const w = widget();
  if (!w || w.hidden) return;
  try {
    paint(await api(fresh ? "/api/webs/check" : "/api/webs", fresh ? { method: "POST" } : {}));
  } catch (e) {
    if (e.message !== "no autenticado") $("webs-list").replaceChildren(el("li", { class: "muted small" }, e.message));
  }
}

function openSettings() {
  const s = settings || { extra: [], interval: 5, cert_warn_days: 14, strict_http: false };
  const f = {
    extra: field({ type: "list", label: "Webs extra (una por línea)" }, s.extra),
    interval: field({ type: "int", label: "Comprobar cada (minutos)" }, s.interval),
    cert_warn_days: field({ type: "int", label: "Avisar si al certificado le quedan (días)" }, s.cert_warn_days),
    strict_http: field({ type: "bool", label: "Contar 401, 403 y 404 como caída",
      help: "Apagado, una web que pide contraseña o no tiene portada cuenta como que responde" }, s.strict_http),
  };
  const save = async () => {
    try {
      paint(await api("/api/webs/settings", { method: "PUT",
        body: { extra: f.extra.get(), interval: Number(f.interval.get()), cert_warn_days: Number(f.cert_warn_days.get()),
          strict_http: f.strict_http.get() } }));
      toast("Guardado");
      closeSheet();
      loadWebs(true);
    } catch (e) {
      toast(e.message, true);
    }
  };
  initSheet();
  openSheet("Webs", "Las de Nginx Proxy Manager salen solas; aquí van las demás",
    el("div", { class: "form" }, Object.values(f).map((x) => x.node)),
    el("p", { class: "muted small" }, "Avisa si una web deja de responder dos veces seguidas y cuando a su certificado le quedan pocos días. Con 🔔 silencias una: se sigue viendo cómo está, pero no avisa de nada."),
    el("button", { class: "btn btn-primary", onclick: save }, "Guardar"));
}

export function initWebs() {
  $("webs-check").onclick = () => {
    $("webs-list").replaceChildren(el("li", { class: "muted small" }, "Comprobando…"));
    loadWebs(true);
  };
  $("webs-edit").onclick = async () => {
    if (!settings) await loadWebs();
    openSettings();
  };
  widget()?.addEventListener("wshow", () => loadWebs());
}
