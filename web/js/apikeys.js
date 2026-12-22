// Claves de API para agentes (app/apikeys.py), en Ajustes generales → API keys: crear (se ve una sola vez), copiar, ver cuándo
// se usó cada una y revocarla. Van al momento, sin reiniciar el panel.
import { api, copyText, el, fmtAgo, toast } from "./api.js";

function switchRow(label, help) {
  const input = el("input", { type: "checkbox", role: "switch" });
  return {
    input,
    node: el("label", { class: "inline" }, el("span", { class: "key-switch-text" }, el("b", {}, label), el("span", { class: "help" }, help)),
      el("span", { class: "switch" }, input, el("span", {}))),
  };
}

function summary(k, titles) {
  const mods = k.all ? "Todo" : k.modules.map((m) => titles[m] || m).join(", ");
  return `${mods} · ${k.write ? "leer y cambiar" : "solo leer"}${k.anywhere ? " · también desde internet" : ""}`;
}

function keyRow(k, titles, redraw) {
  const used = k.last_used ? `usada ${fmtAgo(k.last_used)}${k.last_ip ? ` desde ${k.last_ip}` : ""}` : "sin usar todavía";
  return el("li", {},
    el("div", { class: "key-main" },
      el("b", { class: "ellipsis" }, k.name),
      el("span", { class: "muted small" }, summary(k, titles)),
      el("span", { class: "muted small" }, `ppk_${k.id}_… · ${used}`)),
    k.write ? el("span", { class: "badge warn" }, "cambia") : el("span", { class: "badge" }, "lee"),
    el("button", { class: "btn btn-sm", type: "button", onclick: async () => {
      if (!confirm(`¿Revocar «${k.name}»? El agente que la usa deja de poder entrar al momento.`)) return;
      try {
        await api(`/api/keys/${k.id}`, { method: "DELETE" });
        toast("Clave revocada");
      } catch (e) {
        toast(e.message, true);
      }
      redraw();
    } }, "Revocar"));
}

/** La sección entera, para la hoja de Ajustes generales. */
export function keysSection() {
  const list = el("ul", { class: "key-list" }, el("li", { class: "muted small" }, "Cargando…"));
  const created = el("div", { class: "key-created", hidden: true });
  const chips = el("div", { class: "chips", role: "group", "aria-label": "Qué puede usar" });
  const picked = new Set();
  let titles = {};
  let all = false;  // «Todo»: los módulos de ahora y los que se activen después
  let scopes = [];
  const notes = el("div", { class: "key-notes" });

  async function draw() {
    let d;
    try {
      d = await api("/api/keys");
    } catch (e) {
      list.replaceChildren(el("li", { class: "muted small" }, e.message));
      return;
    }
    scopes = d.scopes;
    titles = { ...d.titles, ...Object.fromEntries(d.scopes.map((s) => [s.name, s.title])) };
    paint();
    list.replaceChildren(...(d.keys.length ? d.keys.map((k) => keyRow(k, titles, draw))
      : [el("li", { class: "muted small" }, "Ninguna todavía")]));
  }

  function paint() {
    const chip = (on, title, text, onclick) => el("button", { type: "button", class: on ? "on" : "", title,
      "aria-pressed": String(on), onclick: () => { onclick(); paint(); drawNotes(); } }, text);
    chips.replaceChildren(
      chip(all, "Todos los módulos, los de ahora y los que actives después", "✱ Todo", () => {
        all = !all;
        picked.clear();
        write.input.checked = all;  // «todo» es también cambiar; se puede apagar para que solo lea
      }),
      ...scopes.map((s) => chip(!all && picked.has(s.name), s.desc, `${s.icon} ${s.title}`, () => {
        all = false;
        if (picked.has(s.name)) picked.delete(s.name); else picked.add(s.name);
      })));
  }

  const name = el("input", { maxlength: 60, placeholder: "p. ej. el agente que lo va a usar", autocomplete: "off" });
  const write = switchRow("Puede cambiar cosas",
    "Sin esto, solo lee. Con esto puede crear y quitar (en Archivos, también subir, mover y borrar en su carpeta).");
  const anywhere = switchRow("También desde internet",
    "Por defecto solo vale desde la red privada: este equipo, la red de casa, Docker o Tailscale.");
  const error = el("p", { class: "form-error", role: "alert" });

  // Lo que cada módulo elegido quiere que sepas (qué carpeta ve Archivos…) y, al dejarle cambiar cosas, sus avisos
  function drawNotes() {
    const mine = scopes.filter((s) => all || picked.has(s.name));
    notes.replaceChildren(
      ...(all ? [el("p", { class: "help" }, "✱ Todo: lee todos los módulos, también los que actives después"
        + (write.input.checked ? ", los usa y puede activar y desactivar módulos. " : ". ")
        + "Nunca los ajustes, las conexiones, las claves, la terminal, las acciones rápidas ni el asistente.")] : []),
      ...mine.filter((s) => s.note).map((s) => el("p", { class: "help" }, `${s.icon} ${s.title}: ${s.note}`)),
      ...(write.input.checked ? mine.filter((s) => s.write_warning)
        .map((s) => el("p", { class: "key-warn", role: "alert" }, `⚠ ${s.title}: ${s.write_warning}`)) : []));
  }
  write.input.addEventListener("change", drawNotes);

  const form = el("form", { class: "form", onsubmit: async (e) => {
    e.preventDefault();
    error.textContent = "";
    try {
      const k = await api("/api/keys", { method: "POST", body: {
        name: name.value, all, modules: [...picked], write: write.input.checked, anywhere: anywhere.input.checked } });
      const example = `curl -H "Authorization: Bearer ${k.key}" ${location.origin}/api/agent`;
      const copy = (text, what) => async () => {
        toast((await copyText(text)) ? `${what} copiado` : "No se ha podido copiar: selecciónalo a mano", false);
      };
      created.replaceChildren(
        el("p", { class: "small" }, el("b", {}, "Cópiala ahora: "), "no se volverá a mostrar. Solo se guarda su huella."),
        el("div", { class: "key-token", tabindex: "0" }, k.key),
        el("button", { class: "btn btn-sm btn-primary", type: "button", onclick: copy(k.key, "Clave") }, "Copiar clave"),
        el("p", { class: "muted small" }, "Para probarla (te dice qué puede hacer):"),
        el("div", { class: "key-token", tabindex: "0" }, example),
        el("button", { class: "btn btn-sm", type: "button", onclick: copy(example, "Ejemplo") }, "Copiar ejemplo"));
      created.hidden = false;
      name.value = "";
      picked.clear();
      all = false;
      write.input.checked = anywhere.input.checked = false;
      drawNotes();
      draw();
    } catch (err) {
      error.textContent = err.message;
    }
  } },
    el("label", {}, "Nombre", name),
    el("div", { class: "key-field" }, el("span", { class: "muted small" }, "Qué puede usar"), chips),
    write.node, notes, anywhere.node, error,
    el("button", { class: "btn", type: "submit" }, "Crear clave"));

  draw();
  return el("div", { class: "keys-section" },
    el("h2", { class: "section-title" }, "Claves de API para agentes"),
    el("p", { class: "muted small" }, "Para que una IA o un script use el panel sin el PIN, con la cabecera ",
      el("span", { class: "mono" }, "Authorization: Bearer <clave>"),
      ". Cada clave solo puede lo que marques. ",
      "Se aplican al momento, sin «Guardar»."),
    form, created, list);
}
