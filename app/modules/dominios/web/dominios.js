// Dominios: la vista #dominios. Hosts (crear, cambiar, apagar, borrar) y certificados (renovar, borrar los que no usa
// nadie) de Nginx Proxy Manager con la cuenta del panel. Las protecciones de verdad están en el servidor: aquí solo se
// desactiva lo que allí se rechazaría, para no pulsar en balde.
import { api, el, toast } from "/js/api.js";
import { closeSheet, initSheet, openSheet } from "/js/ui.js";
import { switchInput } from "/js/modules.js";

const $ = (id) => document.getElementById(id);
let st = null;
let pane = "hosts";
let otherAccount = false;

const certCls = (d) => (d == null ? "" : d <= 3 ? "cert-bad" : d <= 14 ? "cert-warn" : "");
const daysText = (d) => (d == null ? "sin fecha" : d < 0 ? "caducado" : `${d} d`);
const covers = (c, d) => c.domains.includes(d) || (d.includes(".") && c.domains.includes(`*.${d.split(".").slice(1).join(".")}`));
const isPanel = (h) => h.port === st.panel_port;
const splitDomains = (v) => v.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);

async function run(fn, btn, busyText) {
  const old = btn?.textContent;
  if (btn) { btn.disabled = true; if (busyText) btn.textContent = busyText; }
  try {
    paint(await fn());
    return true;
  } catch (e) {
    if (e.message !== "no autenticado") toast(e.message, true);
    return false;
  } finally {
    if (btn) { btn.disabled = false; if (busyText) btn.textContent = old; }
  }
}

/* ---------- Cuenta ---------- */

function accountBox() {
  const acct = st.account;
  if (acct && !otherAccount) {
    return el("div", { class: "dom-account-line" },
      el("span", { class: "muted" }, `NPM con la cuenta del panel: ${acct.email}`),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => { otherAccount = true; paint(st); } }, "Usar otra cuenta"));
  }
  const apiIn = el("input", { value: acct?.api || "http://127.0.0.1:81", autocomplete: "off", spellcheck: "false" });
  const email = el("input", { type: "email", autocomplete: "username", value: acct?.email || "" });
  const pw = el("input", { type: "password", autocomplete: "current-password" });
  const go = el("button", { class: "btn btn-primary", type: "submit" }, "Conectar");
  const form = el("form", { class: "form dom-account card pad", onsubmit: async (e) => {
    e.preventDefault();
    const ok = await run(() => api("/api/dominios/account", { method: "POST",
      body: { api: apiIn.value.trim(), email: email.value, password: pw.value } }), go, "Comprobando…");
    if (ok) {
      otherAccount = false;
      paint(st);
      for (const w of st.warnings || []) toast(w, true);
    }
  } },
    el("p", { class: "muted small" }, acct ? "Otra cuenta de NPM: sustituye a la de ahora en todo el panel."
      : "Tu cuenta de Nginx Proxy Manager (con la que entras en su web). Se comprueba y se guarda en el panel para todos los módulos."),
    el("label", {}, "Dirección de NPM (el puerto de administración)", apiIn),
    el("label", {}, "Correo de NPM", email),
    el("label", {}, "Contraseña de NPM", pw),
    el("div", { class: "btn-row" }, go,
      acct ? el("button", { class: "btn", type: "button", onclick: () => { otherAccount = false; paint(st); } }, "Cancelar") : null));
  return form;
}

/* ---------- Hosts ---------- */

function hostRow(h) {
  const cert = h.cert_id ? st.certs.find((c) => c.id === h.cert_id) : null;
  const panel = isPanel(h);
  const sw = switchInput(h.enabled);
  sw.input.disabled = panel;
  sw.input.title = panel ? "Lleva al propio panel: no se apaga desde aquí" : h.enabled ? "Activo: toca para apagarlo" : "Apagado: toca para activarlo";
  sw.input.setAttribute("aria-label", `${h.domains[0]} activo`);
  sw.input.addEventListener("change", async () => {
    sw.input.disabled = true;
    const ok = await run(() => api(`/api/dominios/hosts/${h.id}/${sw.input.checked ? "enable" : "disable"}`, { method: "POST" }));
    if (!ok) { sw.input.checked = h.enabled; sw.input.disabled = false; }
  });
  const why = panel ? "Lleva al propio panel: no se cambia desde aquí" : !h.managed ? "Tiene opciones que el panel no toca: cámbialo en NPM" : "Cambiar";
  return el("li", { class: h.enabled ? "" : "off" },
    el("div", { class: "dom-main" },
      el("span", { class: "dom-name" },
        el("a", { href: `${h.cert_id ? "https" : "http"}://${h.domains[0]}`, target: "_blank", rel: "noopener" }, h.domains[0]),
        h.domains.length > 1 ? el("span", { class: "muted small" }, ` +${h.domains.length - 1}`) : null),
      el("span", { class: "dom-sub", title: h.domains.join(", ") }, `→ ${h.forward} · `,
        cert ? el("span", { class: certCls(cert.days) }, `🔒 ${daysText(cert.days)}`) : h.cert_id ? "🔒" : "sin HTTPS",
        h.websockets ? " · websockets" : "")),
    el("div", { class: "dom-acts" },
      sw.node,
      el("button", { class: "icon-btn", type: "button", title: why, "aria-label": `Cambiar ${h.domains[0]}`,
        disabled: panel || !h.managed, onclick: () => hostForm(h) }, "✎"),
      el("button", { class: "icon-btn", type: "button", title: panel ? "Lleva al propio panel: no se borra desde aquí" : "Borrar",
        "aria-label": `Borrar ${h.domains[0]}`, disabled: panel, onclick: (e) => {
          if (confirm(`¿Borrar ${h.domains[0]} de NPM?`)) run(() => api(`/api/dominios/hosts/${h.id}`, { method: "DELETE" }), e.currentTarget);
        } }, "🗑")),
    !h.managed && !panel ? el("span", { class: "dom-note" }, "Tiene opciones que el panel no toca: cámbialo en NPM") : null);
}

function suggestBox() {
  if (!st.suggestions.length) return null;
  return el("div", { class: "dom-suggest" },
    el("h2", { class: "section-title" }, "Contenedores sin dominio"),
    el("div", { class: "chips" }, st.suggestions.map((s) => el("button", { type: "button", title: "Crear dominio",
      onclick: () => hostForm(null, s.forward) }, `${s.container} :${s.port}`, el("span", { class: "muted" }, "— Crear dominio")))));
}

function hostForm(h, forward = "") {
  const domains = el("input", { value: h ? h.domains.join(", ") : "", placeholder: "app.example.com", autocapitalize: "off", spellcheck: "false" });
  const dest = el("input", { value: h ? h.forward : forward, placeholder: "http://jellyfin:8096", list: "dom-targets",
    autocapitalize: "off", spellcheck: "false" });
  const targets = el("datalist", { id: "dom-targets" }, st.suggestions.filter((s) => s.forward)
    .map((s) => el("option", { value: s.forward }, s.container)));
  const cert = el("select", {});
  const fillCerts = () => {
    const first = splitDomains(domains.value)[0]?.toLowerCase() || "";
    const keep = cert.value || (h ? String(h.cert_id) : "new");
    const usable = st.certs.filter((c) => (first && covers(c, first)) || (h && c.id === h.cert_id));
    cert.replaceChildren(
      el("option", { value: "new" }, "Pedir uno nuevo (Let's Encrypt)"),
      ...usable.map((c) => el("option", { value: String(c.id) }, `${c.name} · ${daysText(c.days)}`)),
      el("option", { value: "0" }, "Sin HTTPS"));
    cert.value = [...cert.options].some((o) => o.value === keep) ? keep : "new";
  };
  domains.addEventListener("input", fillCerts);
  fillCerts();
  const ws = switchInput(h?.websockets);
  const save = el("button", { class: "btn btn-primary", type: "submit" }, "Guardar");
  const form = el("form", { class: "form", onsubmit: async (e) => {
    e.preventDefault();
    const c = cert.value === "new" ? "new" : Number(cert.value);
    const body = { domains: splitDomains(domains.value), forward: dest.value.trim(), cert: c, websockets: ws.input.checked };
    const ok = await run(() => api(h ? `/api/dominios/hosts/${h.id}` : "/api/dominios/hosts", { method: h ? "PUT" : "POST", body }),
      save, c === "new" ? "Pidiendo certificado…" : "Guardando…");
    if (ok) { closeSheet(); toast(h ? "Cambiado" : "Dominio creado"); }
  } },
    el("label", {}, "Dominio(s), separados por comas", domains),
    el("label", {}, "Destino (contenedor o IP con su puerto)", dest, targets),
    el("label", {}, "Certificado", cert),
    el("label", { class: "inline" }, el("span", {}, "Websockets", el("div", { class: "help" }, "Para apps con terminal, chat o vídeo en directo")), ws.node),
    el("p", { class: "muted small" }, "Pedir un certificado nuevo tarda un poco: el dominio tiene que apuntar ya a este servidor."),
    save);
  initSheet();
  openSheet(h ? `Cambiar ${h.domains[0]}` : "Nuevo dominio", "En Nginx Proxy Manager", form);
}

/* ---------- Certificados ---------- */

function certRow(c) {
  const users = c.used_by.map((id) => st.hosts.find((h) => h.id === id)?.domains[0] || `#${id}`);
  return el("li", {},
    el("div", { class: "dom-main" },
      el("span", { class: "dom-name" }, c.name),
      el("span", { class: "dom-sub" }, c.domains.join(", ")),
      el("span", { class: "dom-sub" },
        el("span", { class: certCls(c.days) }, c.days == null ? "sin fecha de caducidad" : c.days < 0 ? "caducado" : `caduca en ${c.days} días`),
        users.length ? ` · usado por ${users.join(", ")}` : " · no lo usa nadie")),
    el("div", { class: "dom-acts" },
      el("button", { class: "btn btn-sm", type: "button", title: "Renovar ahora", onclick: (e) =>
        run(() => api(`/api/dominios/certs/${c.id}/renew`, { method: "POST" }), e.currentTarget, "Renovando…") }, "⟳ Renovar"),
      el("button", { class: "icon-btn", type: "button", "aria-label": `Borrar el certificado ${c.name}`,
        title: users.length ? "Lo usa algún dominio: quítaselo antes" : "Borrar", disabled: users.length > 0, onclick: (e) => {
          if (confirm(`¿Borrar el certificado ${c.name} de NPM?`)) run(() => api(`/api/dominios/certs/${c.id}`, { method: "DELETE" }), e.currentTarget);
        } }, "🗑")));
}

/* ---------- Pintar ---------- */

function paint(s) {
  st = s;
  const connected = !!s.account;
  $("dom-account").replaceChildren(accountBox());
  $("dom-tabs").hidden = !connected;
  for (const b of $("dom-tabs").querySelectorAll(".seg-btn")) b.classList.toggle("active", b.dataset.pane === pane);
  $("dom-pane-hosts").hidden = !connected || pane !== "hosts";
  $("dom-pane-certs").hidden = !connected || pane !== "certs";
  if (!connected) return;
  $("dom-suggest").replaceChildren(...[suggestBox()].filter(Boolean));
  $("dom-count").textContent = `${s.hosts.length} ${s.hosts.length === 1 ? "dominio" : "dominios"}`;
  $("dom-hosts").replaceChildren(...(s.hosts.length ? s.hosts.map(hostRow) : [el("li", { class: "muted small" }, "Aún no hay dominios en NPM")]));
  $("dom-certs").replaceChildren(...(s.certs.length ? s.certs.map(certRow) : [el("li", { class: "muted small" }, "No hay certificados en NPM")]));
}

export async function show() {
  try {
    paint(await api("/api/dominios"));
  } catch (e) {
    if (e.message === "no autenticado") return;
    // NPM caído o la cuenta ya no vale: se dice y se puede poner otra (o volver a probar con ⟳)
    const prev = st;
    paint({ account: null, hosts: [], certs: [], suggestions: [], panel_port: 0 });
    st = prev;
    $("dom-account").prepend(el("p", { class: "form-error" }, e.message));
  }
}

export function init() {
  for (const b of $("dom-tabs").querySelectorAll(".seg-btn")) {
    b.onclick = () => { pane = b.dataset.pane; if (st) paint(st); };
  }
  $("dom-refresh").onclick = () => show();
  $("dom-new").onclick = () => hostForm(null);
}
