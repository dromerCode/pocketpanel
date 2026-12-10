// OpenCode → «¿Tienes IA local con Ollama?»: mira si Ollama contesta en el servidor, lista sus modelos y los añade a
// la config de OpenCode (con copia). Si no lo encuentra, el tutorial para instalarlo.
import { api, el, toast } from "/js/api.js";
import { loadModels } from "./picker.js";

const pre = (t) => el("pre", { class: "as-pre" }, t);

function manual(r) {
  return el("details", { class: "as-more" }, el("summary", {}, "Hacerlo a mano"),
    el("p", { class: "help" }, `Añade esto a ${r.config} (dentro de las llaves de fuera; si ya tienes "provider", solo lo de "ollama"):`),
    pre(r.snippet));
}

function tutorial(r) {
  return el("div", {},
    el("p", { class: "as-status warn" }, `Ollama no contesta en ${r.url}`),
    el("ol", { class: "as-steps" },
      el("li", { class: "as-step" }, "En la Terminal del servidor, instálalo:", pre("curl -fsSL https://ollama.com/install.sh | sh")),
      el("li", { class: "as-step" }, "Baja un modelo pequeño (que quepa en la memoria de tu tarjeta gráfica):", pre("ollama pull qwen3:4b-instruct")),
      el("li", { class: "as-step" }, "Vuelve aquí y pulsa «Buscar otra vez».")),
    el("p", { class: "help" }, "Si Ollama va en Docker o en otra máquina, cambia la dirección de arriba (y que se vea desde el servidor)."));
}

export function ollamaBlock(e, onadded = () => loadModels(e.id, true)) {
  const box = el("div", { class: "as-ollama-body" });
  const url = el("input", { type: "text", placeholder: "http://127.0.0.1:11434", autocapitalize: "off", spellcheck: "false",
    "aria-label": "Dirección de Ollama" });
  const again = el("button", { type: "button", class: "btn btn-sm" }, "Buscar otra vez");
  const node = el("details", { class: "as-more as-ollama" }, el("summary", {}, "¿Tienes IA local con Ollama?"),
    el("div", { class: "form" }, el("label", {}, "Dirección de Ollama", el("span", { class: "as-inline" }, url, again)), box));

  async function look() {
    box.replaceChildren(el("span", { class: "muted small" }, "Buscando Ollama en el servidor…"));
    let r;
    try {
      r = await api(`/api/asistente/engines/opencode/ollama${url.value.trim() ? `?url=${encodeURIComponent(url.value.trim())}` : ""}`);
    } catch (x) {
      box.replaceChildren(el("p", { class: "form-error" }, x.message));
      return;
    }
    if (!r.found) return box.replaceChildren(tutorial(r));
    if (!r.models.length) {
      return box.replaceChildren(el("p", { class: "as-status warn" }, "Ollama está, pero no tiene modelos."),
        el("p", { class: "help" }, "Baja uno en la Terminal:"), pre("ollama pull qwen3:4b-instruct"));
    }
    const checks = r.models.map((m) => {
      const done = r.added.includes(m);
      const c = el("input", { type: "checkbox", value: m, disabled: done });
      c.checked = !done;
      return el("label", { class: "as-check" }, c, ` ${m}${done ? " ✓ ya está en OpenCode" : ""}`);
    });
    const add = el("button", { type: "button", class: "btn btn-primary", hidden: r.models.every((m) => r.added.includes(m)) },
      "Añadir a OpenCode");
    const err = el("div", {});
    const man = manual(r);
    add.onclick = async () => {
      const models = checks.map((l) => l.querySelector("input")).filter((c) => c.checked && !c.disabled).map((c) => c.value);
      if (!models.length) return toast("Elige algún modelo", true);
      add.disabled = true;
      err.replaceChildren();
      try {
        const res = await api("/api/asistente/engines/opencode/ollama", { method: "POST", body: { url: r.url, models } });
        toast(res.added.length ? `Añadido a OpenCode: ${res.added.join(", ")}` : "Ya estaban todos");
        await onadded();
        return look();
      } catch (x) {
        err.replaceChildren(el("p", { class: "form-error" }, x.message));
        man.open = true;
      }
      add.disabled = false;
    };
    box.replaceChildren(el("p", { class: "as-status ok" }, `Ollama contesta en ${r.url}`), ...checks, add, err,
      el("p", { class: "help" }, `Se guarda en ${r.config} (la primera vez deja una copia del original en .bak-pocketpanel). Luego elige el modelo «ollama/…» aquí arriba o al empezar una conversación.`),
      el("p", { class: "help" }, "Ojo: OpenCode manda unos 10.000 tokens de instrucciones en cada mensaje. Arranca Ollama con "
        + "OLLAMA_CONTEXT_LENGTH=16384 (con el valor por defecto los recorta y tarda minutos) y usa un modelo sin "
        + "razonamiento («instruct») que quepa entero en la GPU: si una parte va a la CPU, cada respuesta tarda minutos."),
      man);
  }

  again.onclick = look;
  url.onkeydown = (ev) => { if (ev.key === "Enter") look(); };
  node.addEventListener("toggle", () => { if (node.open && !box.childElementCount) look(); });
  return node;
}
