// Asistente IA: chat con la IA del servidor (Claude Code, agy…). Varias conversaciones a la vez: los eventos del
// WS llevan `chat` y solo se pinta la abierta. marked y DOMPurify (en vendor/) llegan al abrir la pestaña.
import { api, el, fmtAgo, panel, toast, wsUrl } from "/js/api.js";
import { engineChip, LEVEL_ICON, loadModels, modelLabel, Picker } from "./picker.js";

const $ = (id) => document.getElementById(id);
let ws = null;
let chats = [];             // lista sin mensajes (GET /api/asistente/chats)
let engines = [];           // GET /api/asistente/engines
let lastReport = null;
let running = new Set();    // conversaciones con un turno en marcha
let inChat = false;
let chat = null;            // conversación abierta (null = nueva, aún sin id)
let meta = null;            // su motor, modelo, esfuerzo y nivel
let nonce = null;           // primer mensaje de una nueva mandado: esperando su id
let filter = "";
let syncing = false;        // esperando el "state" tras attach
let seen = { turn: null, n: -1 };
let curText = null;
let tools = {};
let working = null;
let files = [];
let picker = null;
const ATTACH_RE = /\n*\[Archivos adjuntos:\n([\s\S]*?)\]\s*$/;
const info = (id) => engines.find((e) => e.id === id) || { id, label: id, icon: "✦", color: "#888" };

/* ---------- WebSocket ---------- */

function connectWs() {
  ws = new WebSocket(wsUrl("/ws/asistente"));
  ws.onopen = () => {
    wsSend({ visible: !document.hidden });
    if (inChat && chat) openChat(chat);
    else attach(null);
  };
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = (e) => {
    if (e.code === 4401) return location.reload();
    setTimeout(connectWs, 2000);
  };
}

function wsSend(obj) {
  if (ws?.readyState !== WebSocket.OPEN) { toast("Sin conexión con el servidor, reintentando…", true); return false; }
  ws.send(JSON.stringify(obj));
  return true;
}

function attach(id) {
  syncing = true;
  seen = { turn: null, n: -1 };
  wsSend({ attach: id });
}

function handle(ev) {
  if (ev.t === "state") {
    running = new Set(ev.running);
    syncing = false;
    updateRunningUi();
    renderChats();
    return;
  }
  if (ev.t === "chat") {
    if (ev.nonce && ev.nonce === nonce) {
      chat = ev.chat;
      meta = ev.meta;
      nonce = null;
      showBadge();
    }
    loadChats();
    return;
  }
  if (ev.t === "error" && ev.nonce && ev.nonce === nonce) {  // no llegó a crearse
    nonce = null;
    if (inChat) render(ev);
    updateRunningUi();
    if (!chat) showPicker(true);
    return;
  }
  if (ev.t === "user" && !running.has(ev.chat)) {
    running.add(ev.chat);
    renderChats();  // solo cuando cambia quién está en marcha: así no se cierra el menú ⋯ abierto
  }
  if (ev.t === "idle") {
    running.delete(ev.chat);
    updateRunningUi();
    renderChats();
    loadChats();  // en pantalla ancha la lista está siempre a la vista
    return;
  }
  if (!inChat || syncing || ev.chat !== chat) { updateRunningUi(); return; }
  if (ev.n != null) {
    if (ev.turn === seen.turn && ev.n <= seen.n) return;
    seen = { turn: ev.turn, n: ev.n };
  }
  render(ev);
  updateRunningUi();
}

/* ---------- Pintado de mensajes ---------- */

function nearBottom() {
  const m = $("as-msgs");
  return m.scrollHeight - m.scrollTop - m.clientHeight < 120;
}

function scrollDown(force) {
  const m = $("as-msgs");
  if (force || nearBottom()) m.scrollTop = m.scrollHeight;
}

function markdown(target, raw) {
  target.innerHTML = DOMPurify.sanitize(marked.parse(raw));
}

let mdQueued = false;
function flushText() {
  mdQueued = false;
  if (!curText) return;
  const stick = nearBottom();
  markdown(curText.el, curText.raw);
  if (stick) scrollDown(true);
}

// Cierra la burbuja de texto en curso pintando lo que quede pendiente
function closeText() {
  if (curText) markdown(curText.el, curText.raw);
  curText = null;
}

function toolArg(input) {
  if (!input || typeof input !== "object") return "";
  const v = input.command ?? input.file_path ?? input.pattern ?? input.url ?? input.description ?? input.prompt
    ?? Object.values(input).find((x) => typeof x === "string") ?? "";
  return String(v).split("\n")[0].slice(0, 120);
}

function append(node) {
  const stick = nearBottom();
  $("as-msgs").insertBefore(node, working?.isConnected ? working : null);
  if (stick) scrollDown(true);
}

function render(ev) {
  switch (ev.t) {
    case "user": {
      closeText();
      const m = ev.d.match(ATTACH_RE);
      const text = m ? ev.d.slice(0, m.index) : ev.d;
      const paths = m ? m[1].split("\n").map((l) => l.replace(/^- /, "").trim()).filter(Boolean) : [];
      append(el("div", { class: "msg msg-user" }, text,
        paths.length ? el("div", { class: "msg-files" }, paths.map((p) => el("span", { class: "chip" }, "📎 ",
          el("span", {}, p.split("/").pop().replace(/^\d{8}-\d{6}-/, ""))))) : null));
      break;
    }
    case "text":
      if (!curText) {
        curText = { el: el("div", { class: "msg msg-ai" }), raw: "" };
        append(curText.el);
      }
      curText.raw += ev.d;
      if (ev.replay === undefined && ev.n === undefined) flushText();  // historial: de golpe
      else if (!mdQueued) { mdQueued = true; requestAnimationFrame(flushText); }
      break;
    case "tool": {
      closeText();
      const state = el("span", { class: "tool-state muted" }, "…");
      const body = el("div", { class: "tool-body" }, el("pre", {}, JSON.stringify(ev.input, null, 2)));
      const node = el("details", { class: "tool" },
        el("summary", {}, el("span", { class: "tool-name" }, ev.name), el("span", { class: "tool-arg" }, toolArg(ev.input)), state),
        body);
      tools[ev.id] = { state, body };
      append(node);
      break;
    }
    case "tool_result": {
      const t = tools[ev.id];
      if (!t) break;
      t.state.textContent = ev.error ? "✗" : "✓";
      t.state.className = `tool-state ${ev.error ? "err" : "muted"}`;
      t.body.append(el("pre", {}, ev.output || "(sin salida)"));
      break;
    }
    case "done":
      closeText();
      if (ev.error) append(el("div", { class: "notice" }, `${info(meta?.engine).label}: ${ev.error}`));
      break;
    case "stopped":
      closeText();
      append(el("div", { class: "working" }, "■ Parado"));
      break;
    case "error":
      closeText();
      append(el("div", { class: "notice" }, ev.msg));
      break;
  }
}

function updateRunningUi() {
  const busyHere = inChat && ((chat && running.has(chat)) || !!nonce);
  $("as-send").hidden = busyHere;
  $("as-stop").hidden = !busyHere;
  if (busyHere && !working?.isConnected) {
    working = el("div", { class: "working" }, el("i"), el("i"), el("i"), `${info(meta?.engine).label} está trabajando`);
    $("as-msgs").append(working);
    scrollDown();
  } else if (!busyHere && working) {
    working.remove();
    working = null;
  }
}

/* ---------- Lista ---------- */

async function loadChats() {
  try {
    [chats, lastReport] = await Promise.all([api("/api/asistente/chats"), api("/api/report").catch(() => null)]);
    renderChats();
  } catch (e) {
    if (e.message !== "no autenticado") toast(`Asistente: ${e.message}`, true);
  }
}

async function loadEngines() {
  try {
    engines = await api("/api/asistente/engines");
  } catch (e) {
    if (e.message !== "no autenticado") toast(`Asistente: ${e.message}`, true);
  }
  renderFilters();
  // Los nombres bonitos de los modelos (si no, se vería el id): en segundo plano, con la caché compartida
  Promise.all(engines.filter((e) => e.enabled && e.status?.installed && e.status?.logged_in).map((e) => loadModels(e.id)))
    .then(() => { renderChats(); showBadge(); });
}

function renderFilters() {
  const on = engines.filter((e) => e.enabled);
  const box = $("as-filters");
  box.hidden = on.length < 2;
  if (box.hidden) { filter = ""; return; }
  const chip = (id, label) => el("button", { type: "button", class: filter === id ? "on" : "", onclick: () => { filter = id; renderFilters(); renderChats(); } }, label);
  box.replaceChildren(chip("", "Todas"), ...on.map((e) => chip(e.id, `${e.icon} ${e.label}`)));
}

function reportCard() {
  const r = lastReport;
  if (!r?.summary || !r.chat) return null;
  const when = new Date(r.finished * 1000).toLocaleString("es-ES", { weekday: "short", hour: "2-digit", minute: "2-digit" });
  return el("li", {}, el("button", { class: "cl-item cl-report", onclick: () => openChat(r.chat) },
    el("div", { class: "cl-item-sub" }, `Último resumen · ${when}`),
    el("div", { class: "cl-report-text" }, r.summary)));
}

function sub(c) {
  return [engineChip(info(c.engine)), [modelLabel(c.engine, c.model), c.effort, fmtAgo(c.updated)].filter(Boolean).join(" · ")];
}

function renderChats() {
  const list = chats.filter((c) => !filter || c.engine === filter);
  if (!list.length) {
    $("as-chats").replaceChildren(reportCard() || "", el("li", { class: "empty" }, "Aún no hay conversaciones"));
    return;
  }
  $("as-chats").replaceChildren(reportCard() || "", ...list.map((c) => {
    const menu = el("div", { class: "cl-menu", hidden: true },
      el("button", { type: "button", class: "btn btn-sm", onclick: () => rename(c) }, "Renombrar"),
      el("button", { type: "button", class: "btn btn-sm btn-danger", onclick: () => remove(c) }, "Borrar"));
    return el("li", {},
      el("div", { class: "cl-row" },
        el("button", { class: `cl-item ${inChat && c.id === chat ? "active" : ""}`, onclick: () => openChat(c.id) },
          el("div", { class: "cl-item-title" }, running.has(c.id) ? el("i", { class: "dot" }) : null, el("span", {}, c.title)),
          el("div", { class: "cl-item-sub" }, ...sub(c))),
        el("button", { type: "button", class: "icon-btn cl-more", "aria-label": `Opciones de ${c.title}`, onclick: () => { menu.hidden = !menu.hidden; } }, "⋯")),
      menu);
  }));
}

async function rename(c) {
  const t = prompt("Nuevo título", c.title);
  if (!t?.trim()) return;
  try {
    await api(`/api/asistente/chats/${c.id}`, { method: "PATCH", body: { title: t } });
    if (c.id === chat) $("as-title").textContent = t.trim();
    loadChats();
  } catch (e) {
    toast(e.message, true);
  }
}

async function remove(c) {
  if (!confirm(`¿Borrar «${c.title}»? Se borra también del CLI (${info(c.engine).label}).`)) return;
  try {
    const r = await api(`/api/asistente/chats/${c.id}`, { method: "DELETE" });
    if (r.warning) toast(r.warning, true);
    if (c.id === chat) backToList();
    else loadChats();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------- Pantallas ---------- */

function showBadge() {
  const b = $("as-badge");
  b.hidden = !meta;
  if (!meta) return;
  b.replaceChildren(engineChip(info(meta.engine)), [modelLabel(meta.engine, meta.model), meta.effort].filter(Boolean).join(" · "),
    el("span", { title: "Permisos" }, LEVEL_ICON[meta.level] || ""));
  $("as-input").placeholder = `Escribe a ${meta.model ? modelLabel(meta.engine, meta.model) : info(meta.engine).label}…`;
}

function showPicker(on) {
  $("as-picker").hidden = !on;
}

function showScreen(inside) {
  inChat = inside;
  $("as-list-screen").hidden = inside;
  $("as-chat-screen").hidden = !inside;
}

function resetChat(title) {
  renderChats();
  $("as-msgs").replaceChildren();
  $("as-title").textContent = title;
  curText = null;
  tools = {};
  working = null;
}

async function openChat(id) {
  showScreen(true);
  showPicker(false);
  chat = id;
  nonce = null;
  syncing = true;
  resetChat("Conversación");
  try {
    const data = await api(`/api/asistente/chats/${id}`);
    meta = data;
    $("as-title").textContent = data.title;
    showBadge();
    for (const m of data.messages) render(m);
    closeText();
    scrollDown(true);
  } catch (e) {
    toast(`No se pudo cargar: ${e.message}`, true);
  }
  attach(id);
}

async function newChat({ useDefault = false } = {}) {
  showScreen(true);
  chat = null;
  meta = null;
  nonce = null;
  syncing = false;
  resetChat("Nueva conversación");
  showBadge();
  showPicker(true);
  if (!engines.length) await loadEngines();
  picker = new Picker($("as-picker"), engines);
  picker.onchange = () => { $("as-input").placeholder = `Escribe a ${picker.shortLabel()}…`; };
  await picker.mount({ useDefault });
  updateRunningUi();
  $("as-input").focus();
}

function backToList() {
  showScreen(false);
  chat = null;
  meta = null;
  nonce = null;
  loadChats();
}

function renderFiles() {
  const box = $("as-files");
  box.hidden = !files.length;
  box.replaceChildren(...files.map((f, i) => el("span", { class: "chip" }, "📎 ", el("span", {}, f.name),
    el("button", { type: "button", "aria-label": `Quitar ${f.name}`, onclick: () => { files.splice(i, 1); renderFiles(); } }, "✕"))));
}

async function uploadFiles() {
  const paths = [];
  for (const f of files) {
    if (f.size > 25 * 1024 * 1024) throw new Error(`${f.name}: máximo 25 MB`);
    const fd = new FormData();
    fd.append("file", f);
    const res = await fetch("/api/asistente/upload", { method: "POST", body: fd, credentials: "same-origin" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `error ${res.status}`);
    paths.push(data.path);
  }
  return paths;
}

async function sendMessage() {
  const input = $("as-input");
  let text = input.value.trim();
  if (!text && !files.length) return;
  if (chat && running.has(chat)) return toast("Sigue trabajando en esta conversación: espera o párala", true);
  if (!chat && nonce) return;
  const v = chat ? null : picker?.value();
  if (!chat && !v) return toast("Elige con quién hablar (ese motor necesita iniciar sesión en ⚙)", true);
  if (files.length) {
    $("as-send").disabled = true;
    try {
      const paths = await uploadFiles();
      text = `${text || "Mira estos archivos."}\n\n[Archivos adjuntos:\n${paths.map((p) => `- ${p}`).join("\n")}]`;
    } catch (e) {
      toast(`No se pudo subir: ${e.message}`, true);
      return;
    } finally {
      $("as-send").disabled = false;
    }
  }
  if (chat) {
    if (!wsSend({ send: text, chat })) return;
  } else {
    nonce = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    if (!wsSend({ send: text, new: v, nonce })) { nonce = null; return; }
    picker.remember();
    meta = { engine: v.engine, model: v.model, effort: v.effort, level: picker.level() };
    showPicker(false);
    showBadge();
    $("as-title").textContent = (input.value.trim() || "Archivos").split("\n")[0].slice(0, 60);
  }
  files = [];
  renderFiles();
  input.value = "";
  autosize();
  updateRunningUi();
}

function autosize() {
  const t = $("as-input");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 160)}px`;
}

export function init() {
  // Aquí y no al importar: DOMPurify llega por un <script> que se carga junto al módulo (index.js)
  DOMPurify.addHook("afterSanitizeAttributes", (n) => {
    if (n.tagName === "A") { n.setAttribute("target", "_blank"); n.setAttribute("rel", "noopener"); }
  });
  $("as-new").onclick = newChat;
  $("as-diag").onclick = async () => {
    await newChat({ useDefault: true });  // el diagnóstico va con el motor por defecto, no con el último usado
    if (!picker?.value()) return;
    $("as-input").value = panel.asistente.diagnosis;
    sendMessage();
  };
  $("as-report").onclick = async () => {
    try {
      await api("/api/report", { method: "POST" });
      toast("Revisando el servidor; te aviso cuando acabe (tarda un par de minutos)");
    } catch (e) {
      toast(e.message, true);
    }
  };
  $("as-back").onclick = backToList;
  $("as-form").addEventListener("submit", (e) => { e.preventDefault(); sendMessage(); });
  $("as-input").addEventListener("input", autosize);
  $("as-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendMessage(); }
  });
  $("as-stop").onclick = () => { if (chat) wsSend({ stop: chat }); };
  $("as-file").addEventListener("change", (e) => {
    files.push(...e.target.files);
    e.target.value = "";
    renderFiles();
  });
  document.addEventListener("visibilitychange", () => {
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ visible: !document.hidden }));
  });
  $("as-term").onclick = () => {
    if (!chat) return toast("Manda algún mensaje primero", true);
    if (running.has(chat) && !confirm("Sigue trabajando en esta conversación. ¿Abrirla igualmente en la terminal?")) return;
    location.hash = `#terminal/resume/${chat}`;
  };
  loadEngines();
  connectWs();
}

export function show(args = []) {
  if (args[0]) {  // desde una notificación: #asistente/<id>
    history.replaceState(null, "", "#asistente");
    if (args[0] !== chat || !inChat) openChat(args[0]);
    return;
  }
  loadEngines();
  if (!inChat) loadChats();
}
