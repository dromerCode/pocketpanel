// Indexador: su pestaña (#medios) para buscar, descargar y elegir proveedores, y una tarjeta con buscador en Estado.
import { el } from "/js/api.js";
import { closeSheet } from "/js/modules.js";
import * as view from "./medios.js";
import { loadCard } from "./tarjeta.js";

export default {
  styles: ["style.css"],
  view: { html: "view.html", tab: { icon: "▷", label: "Indexador", order: 35 } },
  cards: [{ slot: "right", html: "card.html", icon: "▷", desc: "Busca una película o una serie y descárgala", order: 8, show: loadCard, slow: loadCard }],
  tour: [{ sel: '.tabbar a[data-tab="medios"]', title: "Indexador",
    text: "Busca una película o una serie y mándala a qBittorrent. Dónde se busca lo eliges ahí mismo, en Proveedores." }],
  init: view.init,
  show: view.show,
  hide: view.hide,
  settings: () => el("a", { class: "btn btn-sm", href: "#medios/proveedores", onclick: () => closeSheet() }, "Elegir proveedores →"),
};
