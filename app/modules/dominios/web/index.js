// Dominios: los proxy hosts y certificados de Nginx Proxy Manager, con la cuenta de NPM del panel.
import * as view from "./dominios.js";

export default {
  styles: ["style.css"],
  view: { html: "view.html", tab: { icon: "🌐", label: "Dominios", order: 30 } },
  tour: [{ sel: '.tabbar a[data-tab="dominios"]', title: "Dominios",
    text: "Crea un dominio para un contenedor con su certificado, cámbialo, apágalo o bórralo, sin abrir NPM." }],
  init: view.init,
  show: view.show,
};
