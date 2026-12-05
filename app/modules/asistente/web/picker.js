// «¿Con quién hablas?»: proveedor → modelo → esfuerzo. Lo último elegido se recuerda en el navegador.
import { api, el } from "/js/api.js";

const LAST = "asistente.last";
export const LEVELS = { read: "🔒 Solo mirar", edit: "✏️ Editar archivos", all: "⚠️ Todo" };
export const LEVEL_ICON = { read: "🔒", edit: "✏️", all: "⚠️" };
const cache = new Map();  // motor → { models, error }

export async function loadModels(engine, refresh = false) {
  if (!refresh && cache.has(engine)) return cache.get(engine);
  const r = await api(`/api/asistente/engines/${engine}/models${refresh ? "?refresh=1" : ""}`)
    .catch((e) => ({ models: [], error: e.message }));
  cache.set(engine, r);
  return r;
}

export function modelLabel(engine, id) {
  return cache.get(engine)?.models.find((m) => m.id === id)?.label || id || "modelo por defecto";
}

export function engineChip(info) {
  return el("span", { class: "as-chip", style: `--c:${info.color || "#888"}` }, info.icon || "✦", " ", info.label || info.id);
}

const usable = (e) => !!(e.status?.installed && e.status?.logged_in);

export class Picker {
  constructor(box, engines) {
    this.box = box;
    this.engines = engines.filter((e) => e.enabled);
    this.onchange = null;
  }

  // useDefault: empieza por el motor por defecto y no apunta la elección (🩺 Diagnóstico)
  async mount({ useDefault = false } = {}) {
    this.useDefault = useDefault;
    if (!this.engines.length) {
      this.box.replaceChildren(el("p", { class: "muted" }, "No hay ningún motor activo: actívalo en ⚙ Módulos → Asistente IA."));
      return;
    }
    let last = null;
    if (!useDefault) try { last = JSON.parse(localStorage.getItem(LAST) || "null"); } catch { /* da igual */ }
    this.eng = el("select", { "aria-label": "Proveedor" }, this.engines.map((e) => el("option", { value: e.id, disabled: !usable(e) },
      `${e.icon} ${e.label}${usable(e) ? "" : e.status?.installed ? " — inicia sesión en ⚙" : " — no instalado"}`)));
    this.model = el("select", { "aria-label": "Modelo" });
    this.custom = el("input", { type: "text", placeholder: "id del modelo", hidden: true, autocapitalize: "off", spellcheck: "false", "aria-label": "Otro modelo" });
    this.effort = el("select", { "aria-label": "Esfuerzo" });
    this.refresh = el("button", { type: "button", class: "as-refresh", title: "Actualizar la lista de modelos",
      "aria-label": "Actualizar la lista de modelos" }, "↻");
    this.levelLine = el("p", { class: "muted small as-level" });
    this.box.replaceChildren(el("div", { class: "as-picker-title" }, "¿Con quién hablas?"),
      el("div", { class: "as-picker-row" }, this.eng, this.model, this.refresh, this.custom, this.effort), this.levelLine);
    const start = this.engines.find((e) => e.id === last?.engine && usable(e)) || this.engines.find((e) => e.default && usable(e))
      || this.engines.find(usable) || this.engines[0];
    this.eng.value = start.id;
    this.eng.onchange = () => this.fillModels(null);
    this.model.onchange = () => this.fillEfforts(null);
    this.refresh.onclick = () => this.reloadModels();
    this.custom.oninput = () => this.onchange?.();
    this.effort.onchange = () => this.onchange?.();
    await this.fillModels(last?.engine === start.id ? last : null);
  }

  info() {
    return this.engines.find((e) => e.id === this.eng?.value);
  }

  async fillModels(prefer) {
    const e = this.info();
    const r = await loadModels(e.id);
    this.model.replaceChildren(el("option", { value: "" }, "Modelo por defecto"),
      ...r.models.map((m) => el("option", { value: m.id }, m.label)), el("option", { value: "__other" }, "Otro…"));
    const want = prefer ? prefer.model : e.model;
    if (want && !r.models.some((m) => m.id === want)) {
      this.model.value = "__other";
      this.custom.value = want;
    } else {
      this.model.value = want || "";
    }
    this.fillEfforts(prefer ? prefer.effort : e.effort);
  }

  async reloadModels() {
    const v = this.value() || { model: "", effort: "" };
    this.refresh.disabled = true;
    try {
      await loadModels(this.info().id, true);
      await this.fillModels({ model: v.model, effort: v.effort });  // se queda lo que estaba elegido
    } finally {
      this.refresh.disabled = false;
    }
  }

  fillEfforts(want) {
    const e = this.info();
    const cur = want ?? this.effort.value;
    this.custom.hidden = this.model.value !== "__other";
    const m = (cache.get(e.id)?.models || []).find((x) => x.id === this.model.value);
    const efforts = m ? m.efforts : e.efforts;
    this.effort.hidden = !efforts.length;
    this.effort.replaceChildren(el("option", { value: "" }, "Esfuerzo por defecto"), ...efforts.map((x) => el("option", { value: x }, x)));
    this.effort.value = efforts.includes(cur) ? cur : "";
    this.levelLine.replaceChildren(LEVELS[e.level] || e.level, " · ", e.level_help?.[e.level] || "");
    this.onchange?.();
  }

  value() {
    const e = this.info();
    if (!e || !usable(e)) return null;
    const model = this.model.value === "__other" ? this.custom.value.trim() : this.model.value;
    return { engine: e.id, model, effort: this.effort.hidden ? "" : this.effort.value };
  }

  level() {
    return this.info()?.level || "read";
  }

  remember() {
    const v = this.value();
    if (v && !this.useDefault) localStorage.setItem(LAST, JSON.stringify(v));
  }

  shortLabel() {
    const v = this.value();
    if (!v) return "la IA";
    return v.model ? modelLabel(v.engine, v.model) : this.info().label;
  }
}
