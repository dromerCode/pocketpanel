// Asistente IA: chat con la IA del servidor (Claude Code, agy…). marked y DOMPurify (en vendor/, servidos por el
// propio panel: el móvil no siempre llega a una CDN) solo se descargan al abrir esta pestaña.
import * as asistente from "./asistente.js";
import { settings } from "./settings.js";

export default {
  styles: ["style.css"],
  scripts: ["vendor/marked.min.js", "vendor/purify.min.js"],
  view: { html: "view.html", tab: { icon: "✦", label: "Asistente", order: 30 } },
  tour: [{ sel: '.tabbar a[data-tab="asistente"]', title: "Asistente IA",
    text: "Pregúntale a tu servidor qué le pasa, con la IA que tengas (Claude, Gemini…). El botón 🩺 hace un diagnóstico completo." }],
  init: asistente.init,
  show: asistente.show,
  settings,
};
