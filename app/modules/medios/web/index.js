// Medios: su pestaña (#medios) para buscar y descargar, una tarjeta en Estado y los proveedores en su ⚙.
import * as view from "./medios.js";
import { settings } from "./ajustes.js";

export default {
  styles: ["style.css"],
  view: { html: "view.html", tab: { icon: "▷", label: "Medios", order: 35 } },
  cards: [{ slot: "right", html: "card.html", icon: "▷", desc: "Busca una película o una serie y descárgala", order: 8, show: view.loadCard, slow: view.loadCard }],
  tour: [{ sel: '.tabbar a[data-tab="medios"]', title: "Medios",
    text: "Busca una película o una serie y mándala a qBittorrent. Los proveedores se añaden en ⚙ → Medios." }],
  init: view.init,
  show: view.show,
  hide: view.hide,
  settings,
};
