// ⚙ del Asistente IA: una tarjeta por motor (encender, estado, iniciar sesión, permisos, modelo), el motor por
// defecto y el resumen diario. Cada cambio se guarda solo y solo manda lo tocado (PUT parcial a /api/asistente/config).
import { api, copyText, el, toast } from "/js/api.js";
import { loadModels } from "./picker.js";
import { ollamaBlock } from "./ollama.js";

const LEVEL_SHORT = { read: "🔒 Mirar", edit: "✏️ Editar", all: "⚠️ Todo" };
const CHECK_NAMES = { containers: "Contenedores", disks: "Discos y RAID", backups: "Backups", updates: "Actualizaciones" };

async function save(body) {
  try {
    const c = await api("/api/asistente/config", { method: "PUT", body });
    toast("Guardado");
    return c;
  } catch (e) {
    toast(e.message, true);
    throw e;
  }
}

function toggle(checked, label) {
  const input = el("input", { type: "checkbox", role: "switch", "aria-label": label });
  input.checked = !!checked;
  return { node: el("span", { class: "switch" }, input, el("span", {})), input };
}

function text(value, placeholder) {
  const i = el("input", { type: "text", placeholder, autocapitalize: "off", spellcheck: "false" });
  i.value = value || "";
  return i;
}

// Botones de una sola elección (permisos)
function seg(options, value, onpick) {
  const box = el("div", { class: "seg as-seg", role: "radiogroup" });
  const paint = (v) => box.querySelectorAll("button").forEach((b) => {
    b.classList.toggle("active", b.dataset.v === v);
    b.setAttribute("aria-checked", String(b.dataset.v === v));
  });
  for (const [v, label] of options) {
    box.append(el("button", { type: "button", class: "seg-btn", role: "radio", "data-v": v, onclick: () => {
      paint(v);
      onpick(v);
    } }, label));
  }
  paint(value);
  return box;
}

function engineCard(e, ctx) {
  const node = el("div", { class: "as-engine", style: `--c:${e.color}` });
  const on = toggle(e.enabled, `Activar ${e.label}`);
  on.input.onchange = async () => {
    on.input.disabled = true;
    try {
      await ctx.update({ engines: { [e.id]: { enabled: on.input.checked } } });
    } catch {
      on.input.checked = !on.input.checked;
    } finally {
      on.input.disabled = false;
    }
  };
  const head = el("div", { class: "as-engine-head" }, el("b", {}, `${e.icon} ${e.label}`), on.node);
  if (!e.enabled) {
    node.classList.add("off");
    node.append(head);
    return node;
  }

  const state = el("div", { class: "as-state" }, el("span", { class: "muted small" }, "Comprobando en el servidor…"));
  const opts = (fields) => ctx.update({ engines: { [e.id]: fields } }, false);

  // --- estado e inicio de sesión ---
  async function check() {
    state.replaceChildren(el("span", { class: "muted small" }, "Comprobando en el servidor…"));
    let s;
    try {
      s = await api(`/api/asistente/engines/${e.id}/status`);
    } catch (x) {
      state.replaceChildren(el("p", { class: "form-error" }, x.message));
      return;
    }
    if (!s.installed) {
      state.replaceChildren(
        el("div", { class: "as-status bad" }, "No está instalado en el servidor"),
        ...[e.install_hint, s.detail].filter(Boolean).map((t) => el("p", { class: "help" }, t)),  // sin null: lo pintaría
        el("button", { type: "button", class: "btn btn-sm", onclick: check }, "Comprobar otra vez"));
    } else if (s.logged_in) {
      state.replaceChildren(el("div", { class: "as-status ok" }, "Listo", el("span", { class: "muted small" }, ` · ${s.version}`)),
        ...(e.login_optional ? [el("p", { class: "as-alt small" },
          el("a", { href: `#terminal/login/${e.id}`, onclick: () => document.getElementById("ms-close")?.click() },
            "Conectar una cuenta de un proveedor (Terminal)"),
          el("span", { class: "muted" }, " · opcional: los modelos gratis y los locales van sin cuenta"))] : []));
    } else {
      loginStart();
    }
  }

  function loginStart() {
    const go = el("button", { type: "button", class: "btn btn-primary as-big" },
      e.login_site ? `Iniciar sesión con ${e.login_site}` : "Iniciar sesión");
    go.onclick = () => loginFlow();
    state.replaceChildren(el("div", { class: "as-status warn" }, "Falta iniciar sesión"), go, altLinks());
  }

  function altLinks(cancel) {
    return el("p", { class: "as-alt small" },
      cancel ? el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); cancel(); } }, "Cancelar") : null,
      cancel ? " · " : null,
      el("a", { href: `#terminal/login/${e.id}`, onclick: () => document.getElementById("ms-close")?.click() }, "Hacerlo en la Terminal"),
      e.key ? " · " : null,
      e.key ? el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); more.open = true; keyInput.focus(); } }, "Usar una clave de API") : null);
  }

  async function loginFlow() {
    state.replaceChildren(el("div", { class: "as-status" }, el("span", { class: "spinner" }), " Preparando el inicio de sesión…"));
    let r;
    try {
      r = await api(`/api/asistente/engines/${e.id}/login`, { method: "POST" });
    } catch (x) {
      state.replaceChildren(el("p", { class: "form-error as-pre" }, x.message), altLinks());
      state.prepend(el("button", { type: "button", class: "btn btn-sm", onclick: loginFlow }, "Probar otra vez"));
      return;
    }
    let stopped = false;
    const cancel = () => {
      stopped = true;
      api(`/api/asistente/engines/${e.id}/login`, { method: "DELETE" }).catch(() => {});
      loginStart();
    };
    if (r.code) return deviceFlow(r, cancel, () => stopped);
    const code = el("input", { type: "text", placeholder: "Pega aquí el código", autocapitalize: "off", autocomplete: "off",
      spellcheck: "false", "aria-label": "Código de inicio de sesión" });
    const send = el("button", { type: "button", class: "btn btn-primary" }, "Entrar");
    const err = el("p", { class: "form-error", role: "alert" });
    const step2 = el("li", { class: "as-step" }, el("b", {}, "Pega aquí el código que te da"),
      el("div", { class: "as-inline" }, code, send), err);
    send.onclick = async () => {
      err.textContent = "";
      send.disabled = code.disabled = true;
      send.textContent = "Comprobando…";
      try {
        const res = await api(`/api/asistente/engines/${e.id}/login/code`, { method: "POST", body: { code: code.value } });
        if (res.ok) {
          toast(`Sesión iniciada en ${e.label}`);
          ctx.changed();
          return check();
        }
        err.textContent = res.msg || "No ha funcionado.";
        if (!res.retry) {  // el programa se ha cerrado: hay que pedir otro enlace
          step2.querySelector(".as-inline").replaceChildren(
            el("button", { type: "button", class: "btn btn-primary as-big", onclick: loginFlow }, "Volver a empezar"));
          return;
        }
      } catch (x) {
        err.textContent = x.message;
        if (/caducado/.test(x.message)) return loginStart();
      }
      send.disabled = code.disabled = false;
      send.textContent = "Entrar";
    };
    code.onkeydown = (ev) => { if (ev.key === "Enter") send.click(); };
    state.replaceChildren(
      el("ol", { class: "as-steps" },
        el("li", { class: "as-step" }, el("b", {}, `Entra con tu cuenta de ${r.site || e.label}`),
          el("a", { class: "btn btn-primary as-big", href: r.url, target: "_blank", rel: "noopener",
            onclick: () => setTimeout(() => code.focus(), 300) }, `Abrir ${r.site || "la página"} ↗`)),
        step2),
      altLinks(cancel));
  }

  // Código de dispositivo (Codex): se escribe en la página y el panel espera a que haya sesión
  function deviceFlow(r, cancel, stopped) {
    const err = el("p", { class: "form-error", role: "alert" });
    const wait = el("li", { class: "as-step" }, el("b", {}, "Esperando a que termines en la página…"),
      el("span", { class: "muted small" }, el("span", { class: "spinner" }), " se comprueba solo"), err);
    state.replaceChildren(
      el("ol", { class: "as-steps" },
        el("li", { class: "as-step" }, el("b", {}, `Entra con tu cuenta de ${r.site || e.label}`),
          el("a", { class: "btn btn-primary as-big", href: r.url, target: "_blank", rel: "noopener" }, `Abrir ${r.site || "la página"} ↗`)),
        el("li", { class: "as-step" }, el("b", {}, "Escribe allí este código"),
          el("div", { class: "as-inline" }, el("code", { class: "as-device-code" }, r.code),
            el("button", { type: "button", class: "btn btn-sm", onclick: async () => {
              const ok = await copyText(r.code);
              toast(ok ? "Código copiado" : "No se ha podido copiar: cópialo a mano", !ok);
            } }, "Copiar"))),
        wait),
      altLinks(cancel));
    (async () => {
      while (!stopped() && state.contains(wait)) {
        let res;
        try {
          res = await api(`/api/asistente/engines/${e.id}/login/wait`, { method: "POST" });
        } catch (x) {
          if (/caducado/.test(x.message)) return loginStart();
          err.textContent = x.message;
          await new Promise((ok) => setTimeout(ok, 3000));
          continue;
        }
        if (stopped()) return;
        if (res.ok) {
          toast(`Sesión iniciada en ${e.label}`);
          ctx.changed();
          return check();
        }
        if (!res.retry) {  // el programa se ha cerrado (código caducado…): hay que empezar otra vez
          wait.replaceChildren(el("b", {}, "No se ha podido iniciar sesión"), el("p", { class: "form-error as-pre" }, res.msg),
            el("button", { type: "button", class: "btn btn-primary as-big", onclick: loginFlow }, "Volver a empezar"));
          return;
        }
      }
    })();
  }

  // --- permisos y modelo ---
  const help = el("p", { class: "help" }, e.level_help?.[e.level] || "");
  const levels = seg(Object.entries(LEVEL_SHORT), e.level, (v) => {
    help.textContent = e.level_help?.[v] || "";
    opts({ level: v }).catch(() => {});
  });

  const model = el("select", { "aria-label": `Modelo de ${e.label}` }, el("option", { value: "" }, "El que venga por defecto"));
  if (e.model) model.append(el("option", { value: e.model }, e.model));
  model.value = e.model || "";
  model.onchange = () => opts({ model: model.value }).catch(() => {});
  const fillModel = (refresh = false) => loadModels(e.id, refresh).then((r) => {
    const cur = model.value;
    model.replaceChildren(el("option", { value: "" }, "El que venga por defecto"),
      ...r.models.map((m) => el("option", { value: m.id }, m.label)));
    if (cur && !r.models.some((m) => m.id === cur)) model.append(el("option", { value: cur }, cur));
    model.value = cur;
  }).catch(() => {});
  fillModel();
  let effort = null;
  if (e.efforts?.length) {
    effort = el("select", { "aria-label": `Esfuerzo de ${e.label}` }, el("option", { value: "" }, "por defecto"),
      e.efforts.map((x) => el("option", { value: x }, x)));
    effort.value = e.effort || "";
    effort.onchange = () => opts({ effort: effort.value }).catch(() => {});
  }

  // --- más opciones ---
  const keyInput = el("input", { type: "password", autocomplete: "new-password",
    placeholder: e.key_set ? "•••••• guardada (escribe otra para cambiarla)" : "opcional" });
  const keyRow = e.key ? el("label", {}, "Clave de API",
    el("span", { class: "as-inline" }, keyInput,
      el("button", { type: "button", class: "btn btn-sm", onclick: async () => {
        if (!keyInput.value.trim()) return keyInput.focus();
        await ctx.update({ keys: { [e.id]: keyInput.value.trim() } }).catch(() => {});
      } }, "Guardar"),
      e.key_set ? el("button", { type: "button", class: "btn btn-sm", onclick: () => ctx.update({ keys: { [e.id]: null } }).catch(() => {}) }, "Quitar") : null),
    el("span", { class: "help" }, e.key_help)) : null;
  const same = e.id === "claude" ? "el de tu usuario" : "el mismo que Claude";
  const adv = { bin: text(e.bin, "lo busca solo"), home: text(e.home, same), cwd: text(e.cwd, e.id === "claude" ? "igual que el HOME" : "la misma que Claude") };
  for (const [k, i] of Object.entries(adv)) {
    i.onchange = () => ctx.update({ engines: { [e.id]: { [k]: i.value.trim() } } }).catch(() => {});
  }
  const more = el("details", { class: "as-more" }, el("summary", {}, "Más opciones"),
    el("div", { class: "form" }, keyRow,
      el("label", {}, "HOME en el servidor", adv.home), el("label", {}, "Carpeta de trabajo", adv.cwd),
      el("label", {}, "Ruta del programa", adv.bin)));

  node.append(head, e.note ? el("p", { class: "muted small as-note" }, e.note) : null, state,
    el("div", { class: "as-field" }, el("b", {}, "Qué puede hacer"), levels, help),
    el("div", { class: "as-field" }, el("b", {}, "Modelo"), el("div", { class: "as-inline" }, model, effort)),
    more);
  if (e.id === "opencode") node.append(ollamaBlock(e, () => fillModel(true)));
  check();
  return node;
}

function reportSection(c, ctx) {
  const r = c.report;
  const node = el("div", { class: "as-engine as-report" });
  const on = toggle(r.at !== null, "Resumen diario");
  const head = el("div", { class: "as-engine-head" }, el("span", {}, el("b", {}, "Resumen diario por push"),
    el("span", { class: "help" }, "Revisa el servidor cada día, siempre en «Solo mirar».")), on.node);
  on.input.onchange = () => ctx.update({ report: { at: on.input.checked ? "09:00" : null } }).catch(() => (on.input.checked = !on.input.checked));
  node.append(head);
  if (r.at === null) {
    node.classList.add("off");
    return node;
  }
  const set = (fields) => ctx.update({ report: fields }, false).catch(() => {});
  const at = el("input", { type: "time", "aria-label": "Hora del resumen" });
  at.value = r.at;
  at.onchange = () => at.value && set({ at: at.value });
  const checks = el("div", { class: "chips" }, c.checks.map((k) => {
    const b = el("button", { type: "button", class: r.checks.includes(k) ? "on" : "" }, CHECK_NAMES[k] || k);
    b.onclick = () => {
      b.classList.toggle("on");
      set({ checks: [...checks.querySelectorAll("button")].map((x, i) => x.classList.contains("on") && c.checks[i]).filter(Boolean) });
    };
    return b;
  }));
  const usable = c.ready.filter((id) => c.engines[id].enabled);
  const engine = el("select", { "aria-label": "Motor del resumen" }, usable.map((id) => el("option", { value: id }, c.engines[id].label)));
  engine.value = usable.includes(r.engine) ? r.engine : usable[0] || "";
  engine.onchange = () => set({ engine: engine.value, model: "", effort: "" });
  const model = text(r.model, "el del motor");
  model.onchange = () => set({ model: model.value.trim() });
  const effort = text(r.effort, "el del motor");
  effort.onchange = () => set({ effort: effort.value.trim() });
  const notes = el("textarea", { rows: 3, placeholder: "cosas que debe saber al revisar (el disco /mnt/viejo al 95% es normal…)" });
  notes.value = r.notes;
  notes.onchange = () => set({ notes: notes.value.trim() });
  node.append(
    el("div", { class: "as-inline as-row" }, el("label", { class: "inline" }, "A las", at), el("label", { class: "inline" }, "con", engine)),
    el("div", { class: "as-field" }, el("b", {}, "Qué revisa"), checks),
    el("label", {}, "Notas para la revisión", notes),
    el("details", { class: "as-more" }, el("summary", {}, "Más opciones"),
      el("div", { class: "form" }, el("label", {}, "Modelo", model), el("label", {}, "Esfuerzo", effort))));
  return node;
}

async function fill(box) {
  let c;
  try {
    c = await api("/api/asistente/config");
  } catch (e) {
    box.replaceChildren(el("p", { class: "form-error" }, e.message));
    return;
  }
  const ctx = {
    // Guarda y, si hace falta (encender/apagar, rutas, clave), vuelve a pintar con lo que dice el servidor
    async update(body, redraw = true) {
      c = await save(body);
      if (redraw) paint();
      return c;
    },
    changed() {},
  };
  function paint() {
    const enabled = c.ready.filter((id) => c.engines[id].enabled);
    const def = el("select", { "aria-label": "Motor por defecto" }, enabled.map((id) => el("option", { value: id }, c.engines[id].label)));
    def.value = c.default_engine;
    def.onchange = () => ctx.update({ default_engine: def.value }, false).catch(() => {});
    box.replaceChildren(
      el("p", { class: "muted small" }, "Enciende los motores que quieras usar. Los cambios se guardan solos."),
      ...c.ready.map((id) => engineCard(c.engines[id], ctx)),
      ...(enabled.length > 1 ? [el("label", { class: "inline as-row" }, "Para conversaciones nuevas usa", def)] : []),
      reportSection(c, ctx));
  }
  paint();
}

export function settings() {
  const box = el("div", { class: "as-settings" }, el("p", { class: "muted small" }, "Cargando el asistente…"));
  fill(box);
  return box;
}
