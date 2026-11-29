// Servidores: la vista #servidores, la tarjeta de Estado y las hojas de conexiones y claves.
// Todo lo que llega de otro servidor se pinta como texto (el() usa append, nunca innerHTML).
import { api, copyText, el, fmtAgo, fmtBytes, fmtUptime, toast } from "/js/api.js";
import { closeSheet, openSheet } from "/js/ui.js";
import { level } from "/js/status.js";

const $ = (id) => document.getElementById(id);
let timer = null;
let last = null;
const openCts = new Set();    // fichas con los contenedores desplegados (sobreviven al refresco de cada 5 s)
const openDisks = new Set();  // fichas con la lista de discos desplegada
const busy = new Set();       // "servidor/contenedor" con una acción en marcha

const pct = (u, t) => (t ? Math.round((u / t) * 100) : null);
const hhmm = (ts) => new Date(ts * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : null);
const STATE = { exited: "parado", created: "creado", paused: "en pausa", restarting: "reiniciando", dead: "muerto", removing: "borrándose" };
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/* ---------- Piezas ---------- */

function meter(label, value, sub, p) {
  return el("div", { class: "srv-meter" },
    el("div", { class: "srv-meter-top" },
      el("span", { class: "srv-meter-label" }, label),
      el("span", { class: "srv-meter-value mono" }, value)),
    el("div", { class: `bar ${p == null ? "" : level(p)}` }, el("i", { style: `width:${p ?? 0}%` })),
    el("span", { class: "srv-meter-sub mono" }, sub || " "));
}

function localDisks(s) {
  const ds = (s.disks || []).filter((d) => d.local);
  return { used: ds.reduce((a, d) => a + d.used, 0), size: ds.reduce((a, d) => a + d.size, 0), n: ds.length };
}

function meters(s) {
  const d = localDisks(s);
  const mp = s.mem ? pct(s.mem.used, s.mem.total) : null;
  return el("div", { class: "srv-meters" },
    meter("CPU", s.cpu == null ? "–" : `${Math.round(s.cpu)} %`, s.load ? `carga ${s.load[0].toFixed(2)}` : null,
      s.cpu == null ? null : Math.round(s.cpu)),
    meter("RAM", mp == null ? "–" : `${mp} %`, s.mem ? `${fmtBytes(s.mem.used)} / ${fmtBytes(s.mem.total)}` : null, mp),
    meter("Disco", d.size ? `${pct(d.used, d.size)} %` : "–",
      d.size ? `${fmtBytes(d.used)} / ${fmtBytes(d.size)}` : null, d.size ? pct(d.used, d.size) : null));
}

function dot(srv) {
  const cls = srv.kind === "version" ? "warn" : srv.ok === false ? "off" : srv.ok == null ? "idle" : "";
  const title = srv.kind === "version" ? "versión distinta" : srv.ok === false ? "sin respuesta"
    : srv.ok == null ? "aún sin datos" : "en marcha";
  return el("i", { class: `dot ${cls}`, title, "aria-label": title });
}

function tempBadge(t) {
  if (t == null) return null;
  const cls = t >= 85 ? "bad" : t >= 75 ? "warn" : "";
  return el("span", { class: `badge ${cls}`, title: "Temperatura de la CPU" }, `${Math.round(t)}°`);
}

/* ---------- Total ---------- */

function renderTotal(t, servers) {
  const down = servers.filter((s) => s.ok === false);
  const stopped = t.containers.total - t.containers.up;
  const mp = pct(t.mem.used, t.mem.total), dp = pct(t.disk.used, t.disk.total);
  $("srv-total").replaceChildren(
    el("div", { class: "srv-total-head" },
      el("div", {},
        el("span", { class: "srv-total-big mono" }, `${t.up}/${t.total}`),
        el("span", { class: "srv-total-label" }, t.total === 1 ? " servidor en marcha" : " en marcha")),
      el("span", { class: `badge ${stopped ? "bad" : "ok"}` },
        `${plural(t.containers.total, "contenedor", "contenedores")}${stopped ? ` · ${stopped} parado${stopped === 1 ? "" : "s"}` : ""}`)),
    el("div", { class: "srv-meters srv-meters-total" },
      meter("CPU", t.cpu == null ? "–" : `${Math.round(t.cpu)} %`, "media ponderada por núcleos", t.cpu == null ? null : Math.round(t.cpu)),
      meter("RAM", mp == null ? "–" : `${mp} %`, t.mem.total ? `${fmtBytes(t.mem.used)} / ${fmtBytes(t.mem.total)}` : null, mp),
      meter("Disco", dp == null ? "–" : `${dp} %`, t.disk.total ? `${fmtBytes(t.disk.used)} / ${fmtBytes(t.disk.total)}` : null, dp)),
    down.length ? el("p", { class: "srv-total-down" }, `Sin respuesta: ${down.map((s) => s.name).join(", ")} (no cuentan en el total)`) : null);
}

/* ---------- Ficha de cada servidor ---------- */

function containerRow(srv, c, canTouch) {
  const key = `${srv.id}/${c.name}`;
  const up = c.state === "running";
  const btn = (verb, icon, label) => el("button", {
    class: "icon-btn", type: "button", title: label, "aria-label": `${label} ${c.title || c.name}`,
    disabled: busy.has(key), onclick: () => act(srv, c, verb),
  }, busy.has(key) ? "…" : icon);
  return el("li", { class: `srv-ct ${up ? "" : "is-down"}` },
    el("i", { class: `dot ${up ? "" : "off"}` }),
    el("span", { class: "srv-ct-name", title: c.status || c.state }, c.title || c.name),
    up && c.cpu != null ? el("span", { class: "srv-ct-num" }, `${c.cpu.toFixed(1)} %`) : null,
    up && c.mem != null ? el("span", { class: "srv-ct-num" }, fmtBytes(c.mem)) : null,
    !up ? el("span", { class: "srv-ct-num" }, STATE[c.state] || c.state) : null,
    canTouch ? (up ? [btn("restart", "⟳", "Reiniciar"), btn("stop", "■", "Parar")] : btn("start", "▶", "Arrancar")) : null);
}

function containers(srv) {
  const cs = [...(srv.summary.containers || [])].sort((a, b) =>
    (a.state === "running") - (b.state === "running") || (a.title || a.name).localeCompare(b.title || b.name));
  if (!cs.length) return el("p", { class: "muted small srv-none" }, "Sin contenedores");
  const stopped = cs.filter((c) => c.state !== "running").length;
  const canTouch = srv.can_touch !== false && srv.kind !== "version";
  const d = el("details", { class: "srv-section", open: openCts.has(srv.id) },
    el("summary", {},
      el("span", {}, plural(cs.length, "contenedor", "contenedores")),
      stopped ? el("span", { class: "srv-bad" }, `· ${stopped} parado${stopped === 1 ? "" : "s"}`)
        : el("span", { class: "muted" }, "· todos en marcha"),
      !canTouch ? el("span", { class: "srv-ro" }, "solo lectura") : null),
    el("ul", { class: "srv-cts" }, cs.map((c) => containerRow(srv, c, canTouch))));
  d.addEventListener("toggle", () => (d.open ? openCts.add(srv.id) : openCts.delete(srv.id)));
  return d;
}

function disks(srv) {
  const ds = srv.summary.disks || [];
  if (ds.length < 2) return null;
  const d = el("details", { class: "srv-section", open: openDisks.has(srv.id) },
    el("summary", {}, el("span", {}, plural(ds.length, "disco", "discos")),
      ds.some((k) => !k.local) ? el("span", { class: "muted" }, "· los de red no suman") : null),
    el("ul", { class: "srv-disks" }, ds.map((k) => el("li", {},
      el("div", { class: "srv-disk-row" },
        el("span", { class: "srv-disk-name", title: k.mount }, k.mount.replace(/\/+$/, "").split("/").pop() || "/"),
        !k.local ? el("span", { class: "srv-tag" }, "red") : null,
        el("span", { class: "srv-ct-num" }, `${fmtBytes(k.avail)} libres · ${k.pct} %`)),
      el("div", { class: `bar ${level(k.pct)}` }, el("i", { style: `width:${k.pct}%` }))))));
  d.addEventListener("toggle", () => (d.open ? openDisks.add(srv.id) : openDisks.delete(srv.id)));
  return d;
}

function problem(srv) {
  if (srv.ok !== false && srv.kind !== "version") return null;
  if (srv.kind === "version") return el("p", { class: "srv-warn" }, "Versión distinta: actualiza este panel para poder tocar nada.");
  const keyIssue = srv.kind === "auth";
  const why = srv.error ? srv.error.charAt(0).toUpperCase() + srv.error.slice(1) : "No responde";
  return el("div", { class: "srv-problem" },
    el("span", {}, why, srv.seen && !keyIssue ? el("span", { class: "srv-since" }, ` · último dato a las ${hhmm(srv.seen)}`) : null),
    keyIssue && !srv.local ? el("button", { class: "btn btn-sm", type: "button", onclick: () => remoteSheet(srv.id) }, "Cambiar la clave") : null);
}

function card(srv) {
  const s = srv.summary;
  const open = safeUrl(srv.open_url);
  const head = el("header", { class: "srv-head" },
    dot(srv),
    el("h3", { title: srv.name }, srv.name),
    srv.local ? el("span", { class: "srv-tag" }, "Este servidor") : null,
    el("span", { class: "srv-up mono" }, s?.uptime != null ? fmtUptime(s.uptime) : ""),
    open ? el("a", { class: "icon-btn", href: open, target: "_blank", rel: "noopener", title: "Abrir su panel",
      "aria-label": `Abrir el panel de ${srv.name}` }, "↗") : null,
    !srv.local ? el("button", { class: "icon-btn", type: "button", title: "Editar", "aria-label": `Editar ${srv.name}`,
      onclick: () => remoteSheet(srv.id) }, "✎") : null);
  if (!s) {
    return el("article", { class: `srv ${srv.ok === false ? "srv-down" : ""}` }, head,
      problem(srv) || el("p", { class: "muted small" }, "Preguntando…"));
  }
  const facts = [s.cores ? plural(s.cores, "núcleo", "núcleos") : null, s.load ? `carga ${s.load.map((x) => x.toFixed(2)).join(" ")}` : null].filter(Boolean);
  return el("article", { class: `srv ${srv.ok === false ? "srv-down" : ""} ${srv.kind === "version" ? "srv-old" : ""}` },
    head,
    problem(srv),
    el("div", { class: "srv-body" },
      el("div", { class: "srv-facts" }, el("span", { class: "muted small mono" }, facts.join(" · ")), tempBadge(s.temp)),
      meters(s),
      disks(srv),
      containers(srv)));
}

function empty() {
  return el("div", { class: "srv-empty" },
    el("div", { class: "srv-empty-ico", "aria-hidden": "true" }, "⧉"),
    el("p", {}, el("b", {}, "Solo está este servidor")),
    el("p", { class: "muted small" }, "Activa este módulo en tus otros pocketpanel, crea allí una clave de enlace (⚙ → «Dejar que otro panel vea este») y pégala aquí."),
    el("button", { class: "btn btn-primary", type: "button", onclick: () => remoteSheet(null) }, "Conectar un servidor"));
}

function render(v) {
  last = v;
  renderTotal(v.totals, v.servers);
  const remote = v.servers.filter((s) => !s.local);
  $("srv-list").replaceChildren(...v.servers.map(card),
    remote.length ? el("button", { class: "btn srv-add", type: "button", onclick: () => remoteSheet(null) }, "+ Conectar un servidor") : empty());
  $("srv-ago").textContent = "";
}

async function refresh(fresh = true) {
  try {
    render(await api(`/api/servidores${fresh ? "?fresh=1" : ""}`));
  } catch (e) {
    if (e.message !== "no autenticado") $("srv-ago").textContent = e.message;
  }
}

async function act(srv, c, verb) {
  const name = c.title || c.name;
  const what = { stop: "Parar", restart: "Reiniciar" }[verb];
  if (what && !confirm(`¿${what} ${name} en ${srv.name}?`)) return;
  const key = `${srv.id}/${c.name}`;
  busy.add(key);
  if (last) render(last);
  try {
    await api(`/api/servidores/${encodeURIComponent(srv.id)}/containers/${encodeURIComponent(c.name)}/${verb}`, { method: "POST" });
    toast(`${name} ${{ start: "arrancado", stop: "parado", restart: "reiniciado" }[verb]} en ${srv.name}`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    busy.delete(key);
    refresh();
  }
}

/* ---------- Hoja: conectar o editar un servidor ---------- */

function input(attrs) { return el("input", { autocomplete: "off", spellcheck: "false", ...attrs }); }

async function remoteSheet(id) {
  const all = id ? await api("/api/servidores/remotes") : [];
  const cur = id ? all.find((r) => r.id === id) : null;
  if (id && !cur) return toast("Ese servidor ya no existe", true);
  const f = {
    name: input({ value: cur?.name || "", maxlength: 40, placeholder: "nas, portátil…" }),
    url: input({ value: cur?.url || "", type: "url", inputmode: "url", placeholder: "http://10.0.0.20:9300" }),
    key: input({ type: "password", autocomplete: "new-password", placeholder: cur ? "déjala vacía para no cambiarla" : "pp_…" }),
    open: input({ value: cur?.open_url || "", type: "url", inputmode: "url", placeholder: "https://nas.tu-red.ts.net" }),
    insecure: el("input", { type: "checkbox", role: "switch" }),
  };
  f.insecure.checked = !!cur?.insecure;
  const insecureRow = el("label", { class: "inline" },
    el("span", {}, "No comprobar el certificado", el("div", { class: "help" }, "Solo si usas HTTPS con un certificado tuyo (autofirmado).")),
    el("span", { class: "switch" }, f.insecure, el("span", {})));
  const syncInsecure = () => (insecureRow.hidden = !/^https:/i.test(f.url.value.trim()));
  f.url.addEventListener("input", syncInsecure);
  syncInsecure();
  const status = el("p", { class: "srv-test", role: "status" });
  const force = el("button", { class: "btn", type: "button", hidden: true }, "Guardar igualmente");
  const body = () => ({ name: f.name.value, url: f.url.value, key: f.key.value, open_url: f.open.value,
    insecure: f.insecure.checked, id: cur?.id });

  const say = (ok, text) => { status.className = `srv-test ${ok ? "ok" : "bad"}`; status.textContent = text; };
  async function probe() {
    say(true, "Probando…");
    status.className = "srv-test";
    const r = await api("/api/servidores/remotes/test", { method: "POST", body: body() });
    say(r.ok, r.ok ? `✓ Conecta con ${r.name || "el panel"}` : `✕ ${r.error}`);
    return r;
  }
  // «Guardar igualmente» solo tiene sentido si el otro panel no contesta (apagado, clave por cambiar…), no si
  // falta algo en el formulario: eso fallaría igual al guardar
  async function save(forced = false) {
    force.hidden = true;
    try {
      if (!forced) {
        const r = await probe();
        if (!r.ok) { force.hidden = r.kind === "error"; return; }
      }
      if (cur) {
        const { id: _, ...b } = body();
        await api(`/api/servidores/remotes/${cur.id}`, { method: "PUT", body: b });
      } else {
        await api("/api/servidores/remotes", { method: "POST", body: { ...body(), force: true } });
      }
      closeSheet();
      toast(cur ? "Servidor guardado" : "Servidor conectado");
      refresh();
    } catch (e) {
      say(false, `✕ ${e.message}`);
    }
  }
  force.onclick = () => save(true);

  const form = el("form", { class: "form srv-form", onsubmit: (e) => { e.preventDefault(); save(); } },
    el("label", {}, "Nombre", f.name),
    el("label", {}, "Dirección de su panel", f.url,
      el("span", { class: "help" }, "La que el principal alcanza por la red: IP de la red local y puerto (PANEL_PORT).")),
    el("label", {}, "Clave de enlace", f.key,
      el("span", { class: "help" }, "Se crea en el otro panel: ⧉ Servidores → ⚙ → «Dejar que otro panel vea este».")),
    el("details", { class: "srv-more", open: !!cur?.open_url },
      el("summary", {}, "Abrir su panel con otra dirección"),
      el("label", {}, "Dirección para el botón ↗", f.open,
        el("span", { class: "help" }, "Si desde el móvil lo abres por HTTPS o Tailscale. Vacía = la de arriba."))),
    insecureRow,
    status,
    el("div", { class: "sheet-actions" },
      el("button", { class: "btn", type: "button", onclick: () => probe().catch((e) => say(false, `✕ ${e.message}`)) }, "Probar"),
      el("button", { class: "btn btn-primary", type: "submit" }, cur ? "Guardar" : "Conectar"),
      force));

  const extra = cur ? el("div", { class: "srv-edit-extra" },
    el("div", { class: "btn-row" },
      el("button", { class: "btn btn-sm", type: "button", onclick: () => move(cur.id, -1) }, "↑ Subir"),
      el("button", { class: "btn btn-sm", type: "button", onclick: () => move(cur.id, 1) }, "↓ Bajar")),
    el("button", { class: "btn btn-danger btn-sm", type: "button", onclick: async () => {
      if (!confirm(`¿Quitar ${cur.name}? Su panel no se toca; solo deja de salir aquí.`)) return;
      await api(`/api/servidores/remotes/${cur.id}`, { method: "DELETE" });
      closeSheet();
      toast(`${cur.name} quitado`);
      refresh();
    } }, "Quitar")) : null;

  openSheet(cur ? cur.name : "Conectar un servidor", cur ? cur.url : "Otro pocketpanel con el módulo Servidores", form, extra);
  (cur ? f.key : f.name).focus();
}

async function move(id, delta) {
  try {
    await api(`/api/servidores/remotes/${id}/move`, { method: "POST", body: { delta } });
    toast(delta < 0 ? "Subido" : "Bajado");
    refresh();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------- Hoja ⚙: conexiones y claves ---------- */

function keyRow(k, redraw) {
  return el("li", {},
    el("div", { class: "srv-key-main" },
      el("b", { class: "ellipsis" }, k.name),
      el("span", { class: "muted small" }, k.last_used ? `usada ${fmtAgo(k.last_used)}` : "sin usar")),
    el("span", { class: `badge ${k.perm === "tocar" ? "warn" : ""}` }, k.perm === "tocar" ? "ver y tocar" : "solo ver"),
    el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
      if (!confirm(`¿Revocar «${k.name}»? El panel que la usa dejará de ver este servidor al momento.`)) return;
      await api(`/api/servidores/keys/${k.id}`, { method: "DELETE" });
      toast("Clave revocada");
      redraw();
    } }, "Revocar"));
}

async function settingsSheet() {
  const [remotes, keys] = await Promise.all([api("/api/servidores/remotes"), api("/api/servidores/keys")]);
  const keyList = el("ul", { class: "srv-keys" });
  const created = el("div", { class: "srv-created", hidden: true });
  const drawKeys = async () => {
    const ks = await api("/api/servidores/keys");
    keyList.replaceChildren(...(ks.length ? ks.map((k) => keyRow(k, drawKeys)) : [el("li", { class: "muted small" }, "Ninguna todavía")]));
  };
  keyList.replaceChildren(...(keys.length ? keys.map((k) => keyRow(k, drawKeys)) : [el("li", { class: "muted small" }, "Ninguna todavía")]));

  let perm = "ver";
  const seg = el("div", { class: "seg", role: "radiogroup", "aria-label": "Permiso" },
    ...[["ver", "Solo ver"], ["tocar", "Ver y tocar"]].map(([v, label]) => el("button", {
      class: `seg-btn ${v === perm ? "active" : ""}`, type: "button", role: "radio", "aria-checked": String(v === perm),
      onclick: (e) => {
        perm = v;
        for (const b of seg.children) { b.classList.toggle("active", b === e.currentTarget); b.setAttribute("aria-checked", String(b === e.currentTarget)); }
      },
    }, label)));
  const kname = input({ maxlength: 40, placeholder: "p. ej. panel principal" });
  const newKey = el("form", { class: "form", onsubmit: async (e) => {
    e.preventDefault();
    try {
      const k = await api("/api/servidores/keys", { method: "POST", body: { name: kname.value, perm } });
      const copy = el("button", { class: "btn btn-sm btn-primary", type: "button", onclick: async () => {
        toast((await copyText(k.token)) ? "Clave copiada" : "No se ha podido copiar: selecciónala a mano", false);
      } }, "Copiar");
      created.replaceChildren(
        el("p", { class: "small" }, el("b", {}, "Cópiala ahora: "), "no se volverá a mostrar."),
        el("div", { class: "srv-token", tabindex: "0" }, k.token), copy);
      created.hidden = false;
      kname.value = "";
      drawKeys();
    } catch (err) {
      toast(err.message, true);
    }
  } },
    el("label", {}, "Para qué panel es", kname),
    el("div", { class: "srv-perm" }, seg,
      el("span", { class: "help" }, "Con «Solo ver» el otro panel ve recursos y contenedores, pero no puede pararlos.")),
    el("button", { class: "btn btn-primary", type: "submit" }, "Crear clave"));

  openSheet("Conexiones y claves", "Qué servidores ve este panel y quién puede ver este",
    el("h2", { class: "section-title" }, "Servidores conectados"),
    el("ul", { class: "srv-conn" }, ...(remotes.length ? remotes.map((r) => el("li", {},
      el("div", { class: "srv-key-main" }, el("b", { class: "ellipsis" }, r.name), el("span", { class: "muted small mono ellipsis" }, r.url)),
      el("button", { class: "icon-btn", type: "button", "aria-label": `Editar ${r.name}`, onclick: () => remoteSheet(r.id) }, "✎")))
      : [el("li", { class: "muted small" }, "Ninguno todavía")])),
    el("button", { class: "btn", type: "button", onclick: () => remoteSheet(null) }, "+ Conectar un servidor"),
    el("h2", { class: "section-title" }, "Dejar que otro panel vea este"),
    el("p", { class: "muted small" }, "Crea una clave y pégala en el panel principal. Este panel tiene que escuchar en la red ",
      el("span", { class: "mono" }, "(PANEL_BIND en .env)"), ": compruébalo en ⚙ Ajustes → Servidores → Comprobar requisitos."),
    newKey, created, keyList);
}

/* ---------- Ciclo de la vista y tarjeta de Estado ---------- */

export function init() {
  $("srv-refresh").onclick = () => { $("srv-ago").textContent = "…"; refresh(); };
  $("srv-settings").onclick = () => settingsSheet().catch((e) => toast(e.message, true));
}

export function show() {
  if (last) render(last);
  refresh();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) refresh(); }, 5000);
}

export function hide() { clearInterval(timer); timer = null; }
export const leave = hide;

export async function loadCard() {
  let v;
  try {
    v = await api("/api/servidores");
  } catch (e) {
    if (e.message !== "no autenticado") $("srvc-list").replaceChildren(el("span", { class: "muted small" }, e.message));
    return;
  }
  const t = v.totals;
  const up = $("srvc-up");
  up.textContent = `${t.up}/${t.total} en marcha`;
  up.className = `badge ${t.up < t.total ? "bad" : "ok"}`;
  const mp = pct(t.mem.used, t.mem.total), dp = pct(t.disk.used, t.disk.total);
  $("srvc-meters").replaceChildren(
    meter("CPU", t.cpu == null ? "–" : `${Math.round(t.cpu)} %`, null, t.cpu == null ? null : Math.round(t.cpu)),
    meter("RAM", mp == null ? "–" : `${mp} %`, t.mem.total ? `${fmtBytes(t.mem.used)} / ${fmtBytes(t.mem.total)}` : null, mp),
    meter("Disco", dp == null ? "–" : `${dp} %`, t.disk.total ? `${fmtBytes(t.disk.used)} / ${fmtBytes(t.disk.total)}` : null, dp));
  $("srvc-list").replaceChildren(...v.servers.map((s) => el("span", { class: s.ok === false ? "down" : "" },
    dot(s), el("span", { class: "ellipsis" }, s.name),
    s.ok === false && s.seen ? el("span", { class: "small" }, `(${fmtAgo(s.seen)})`) : null)));
}
