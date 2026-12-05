// ⚙ del Asistente IA: una tarjeta por motor (activar, estado, iniciar sesión, permisos, modelo), el motor por
// defecto y el resumen diario. Se guarda sin reiniciar el panel (PUT /api/asistente/config).
import { api, el, toast } from "/js/api.js";
import { LEVELS, loadModels } from "./picker.js";

const CHECK_NAMES = { containers: "Contenedores", disks: "Discos y RAID", backups: "Backups", updates: "Actualizaciones" };

function toggle(checked) {
  const input = el("input", { type: "checkbox", role: "switch" });
  input.checked = !!checked;
  return { node: el("span", { class: "switch" }, input, el("span", {})), input };
}

function text(value, placeholder) {
  const i = el("input", { type: "text", placeholder, autocapitalize: "off", spellcheck: "false" });
  i.value = value || "";
  return i;
}

function engineCard(e) {
  const on = toggle(e.enabled);
  const state = el("div", { class: "as-state muted small" });
  const login = el("div", { class: "as-login", hidden: true });
  const levels = el("div", { class: "as-levels", role: "radiogroup", "aria-label": `Permisos de ${e.label}` },
    Object.entries(LEVELS).map(([k, label]) => {
      const r = el("input", { type: "radio", name: `lvl-${e.id}`, value: k });
      r.checked = e.level === k;
      return el("label", {}, r, el("span", {}, el("b", {}, label), el("span", { class: "help" }, e.level_help?.[k] || "")));
    }));
  const model = text(e.model, "por defecto");
  const list = el("datalist", { id: `as-models-${e.id}` });
  model.setAttribute("list", list.id);
  let effort = null;
  if (e.efforts?.length) {
    effort = el("select", {}, el("option", { value: "" }, "por defecto"), e.efforts.map((x) => el("option", { value: x }, x)));
    effort.value = e.effort || "";
  }
  const key = e.key ? el("input", { type: "password", autocomplete: "new-password",
    placeholder: e.key_set ? "•••••• (guardada; escribe para cambiarla)" : "opcional" }) : null;
  let cleared = false;  // «Quitar clave»: se manda null al guardar
  const unkey = key && e.key_set ? el("button", { type: "button", class: "btn btn-sm", onclick: () => {
    cleared = true;
    key.value = "";
    key.disabled = true;
    key.placeholder = "se quitará al guardar";
    unkey.disabled = true;
  } }, "Quitar clave") : null;
  const fillList = (r) => list.replaceChildren(...r.models.map((m) => el("option", { value: m.id }, m.label)));
  const refresh = el("button", { type: "button", class: "btn btn-sm", title: "Actualizar la lista de modelos",
    "aria-label": "Actualizar la lista de modelos", onclick: async () => {
      refresh.disabled = true;
      fillList(await loadModels(e.id, true));
      refresh.disabled = false;
    } }, "↻");
  const adv = { bin: text(e.bin, "autodetectar"), home: text(e.home, "el de tu usuario"), cwd: text(e.cwd, "igual que el HOME") };

  async function check() {
    state.textContent = "Comprobando en el servidor…";
    try {
      paint(await api(`/api/asistente/engines/${e.id}/status`));
    } catch (x) {
      state.textContent = x.message;
    }
  }

  function paint(s) {
    state.replaceChildren(
      s.installed ? `✅ instalado (${s.version})` : `❌ no está instalado${s.detail ? `: ${s.detail}` : ""}`, " · ",
      s.logged_in ? "✅ sesión iniciada" : "❌ sin sesión",
      ...(!s.logged_in && s.installed ? [" ", el("button", { type: "button", class: "btn btn-sm", onclick: openLogin }, "Iniciar sesión")] : []));
  }

  async function openLogin() {
    login.hidden = false;
    login.replaceChildren(el("p", { class: "muted small" }, "Cargando los pasos…"));
    let g;
    try {
      g = await api(`/api/asistente/engines/${e.id}/login`);
    } catch (x) {
      login.replaceChildren(el("p", { class: "form-error" }, x.message));
      return;
    }
    login.replaceChildren(
      el("ol", {}, g.steps.map((s) => el("li", {}, s))),
      el("div", { class: "row" },
        el("button", { type: "button", class: "btn btn-primary btn-sm", onclick: () => {
          document.getElementById("ms-close")?.click();
          location.hash = g.terminal;
        } }, "Abrir en Terminal"),
        el("button", { type: "button", class: "btn btn-sm", onclick: check }, "Ya está, comprobar")),
      g.key ? el("p", { class: "help" }, g.key_help) : null);
  }

  if (e.enabled) {
    check();
    loadModels(e.id).then(fillList);
  } else {
    state.textContent = "Desactivado";
  }

  const node = el("div", { class: "as-engine", style: `--c:${e.color}` },
    el("div", { class: "switch-row" }, el("b", {}, `${e.icon} ${e.label}`), on.node),
    state, login,
    el("div", {}, el("b", {}, "Permisos"), levels),
    el("div", { class: "form" },
      el("label", {}, "Modelo por defecto", el("span", { class: "as-inline" }, model, e.enabled ? refresh : null), list),
      effort ? el("label", {}, "Esfuerzo por defecto", effort) : null,
      key ? el("label", {}, "Clave de API", el("span", { class: "as-inline" }, key, unkey), el("span", { class: "help" }, e.key_help)) : null),
    el("details", {}, el("summary", {}, "Avanzado"),
      el("div", { class: "form" }, el("label", {}, "Ruta del programa", adv.bin), el("label", {}, "HOME", adv.home),
        el("label", {}, "Carpeta de trabajo", adv.cwd))),
    el("button", { type: "button", class: "btn btn-sm", onclick: check }, "Comprobar"));

  return {
    id: e.id, node,
    key: () => (cleared ? null : key?.value.trim() || ""),
    get: () => ({ enabled: on.input.checked, level: levels.querySelector("input:checked")?.value || "read",
      model: model.value.trim(), effort: effort?.value || "", bin: adv.bin.value.trim(), home: adv.home.value.trim(),
      cwd: adv.cwd.value.trim() }),
  };
}

function reportSection(c) {
  const r = c.report;
  const on = toggle(r.at !== null);
  const at = el("input", { type: "time" });
  at.value = r.at || "09:00";
  const checks = c.checks.map((k) => {
    const i = el("input", { type: "checkbox" });
    i.checked = r.checks.includes(k);
    return [k, i];
  });
  const engine = el("select", {}, c.ready.map((id) => el("option", { value: id }, c.engines[id].label)));
  engine.value = r.engine;
  const model = text(r.model, "por defecto");
  const effort = text(r.effort, "por defecto");
  const notes = el("textarea", { rows: 2, placeholder: "cosas que debe saber al revisar (el disco /mnt/viejo al 95% es normal…)" });
  notes.value = r.notes;
  const node = el("div", { class: "form" },
    el("label", { class: "inline" }, el("span", {}, "Resumen cada día por push"), on.node),
    el("label", {}, "A las", at),
    el("div", {}, el("b", {}, "Qué revisa"),
      el("div", { class: "as-checks" }, checks.map(([k, i]) => el("label", { class: "inline" }, i, CHECK_NAMES[k] || k)))),
    el("label", {}, "Con", engine), el("label", {}, "Modelo", model), el("label", {}, "Esfuerzo", effort),
    el("label", {}, "Notas", notes),
    el("p", { class: "help" }, "Siempre en «Solo mirar», tenga el motor los permisos que tenga."));
  return {
    node,
    get: () => ({ at: on.input.checked ? at.value || "09:00" : null, engine: engine.value, model: model.value.trim(),
      effort: effort.value.trim(), checks: checks.filter(([, i]) => i.checked).map(([k]) => k), notes: notes.value.trim() }),
  };
}

async function fill(box) {
  let c;
  try {
    c = await api("/api/asistente/config");
  } catch (e) {
    box.replaceChildren(el("p", { class: "form-error" }, e.message));
    return;
  }
  const cards = c.ready.map((id) => engineCard(c.engines[id]));
  const def = el("select", {}, c.ready.map((id) => el("option", { value: id }, c.engines[id].label)));
  def.value = c.default_engine;
  const rep = reportSection(c);
  const error = el("p", { class: "form-error", role: "alert" });
  const save = el("button", { type: "button", class: "btn btn-primary" }, "Guardar ajustes del asistente");
  save.onclick = async () => {
    error.textContent = "";
    const body = {
      default_engine: def.value,
      engines: { ...Object.fromEntries(Object.entries(c.engines).filter(([id]) => !c.ready.includes(id))
        .map(([id, e]) => [id, { enabled: e.enabled, bin: e.bin, home: e.home, cwd: e.cwd, level: e.level, model: e.model, effort: e.effort }])),
      ...Object.fromEntries(cards.map((k) => [k.id, k.get()])) },
      report: rep.get(),
      keys: Object.fromEntries(cards.filter((k) => k.key() !== "").map((k) => [k.id, k.key()])),
    };
    save.disabled = true;
    try {
      await api("/api/asistente/config", { method: "PUT", body });
      toast("Ajustes del asistente guardados");
      fill(box);
    } catch (e) {
      error.textContent = e.message;
    } finally {
      save.disabled = false;
    }
  };
  box.replaceChildren(
    el("h2", { class: "section-title" }, "Motores"),
    el("p", { class: "muted small" }, "Activa los que tengas instalados en el servidor. El chat no puede preguntarte antes de hacer algo: los permisos de cada uno se fijan aquí."),
    ...cards.map((k) => k.node),
    el("label", {}, "Motor por defecto", def),
    el("h2", { class: "section-title" }, "Resumen diario"), rep.node,
    error, save,
    el("p", { class: "muted small" }, "Estos ajustes se guardan con su botón, sin reiniciar. «Guardar y reiniciar» de abajo es para activar o apagar el módulo."));
}

export function settings() {
  const box = el("div", { class: "as-settings" }, el("p", { class: "muted small" }, "Cargando el asistente…"));
  fill(box);
  return box;
}
