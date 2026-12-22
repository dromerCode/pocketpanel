// Servidores: varios pocketpanel en uno. Tarjeta en Estado con los totales y pestaña #servidores con una ficha
// por servidor (recursos, contenedores, abrir su panel) y la hoja ⚙ con las conexiones y las claves de enlace.
import * as view from "./servidores.js";

export default {
  styles: ["style.css"],
  view: { html: "view.html", tab: { icon: "⧉", label: "Equipos", order: 12 } },
  cards: [{ slot: "left", html: "card.html", icon: "⧉", desc: "Tus otros servidores, de un vistazo", order: 2, size: 2, title: "Servidores", show: view.loadCard, slow: view.loadCard }],
  tour: [{ sel: '.tabbar a[data-tab="servidores"]', title: "Servidores",
    text: "Todos tus pocketpanel juntos: recursos sumados, cada servidor con sus contenedores y un botón para abrir su panel." }],
  init: view.init,
  show: view.show,
  hide: view.hide,
  leave: view.leave,
};
