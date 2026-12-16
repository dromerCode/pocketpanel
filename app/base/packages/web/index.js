// Paquetes del sistema (apt): un widget en Estado.
import { initPackages, loadPackages } from "./packages.js";

export default {
  styles: ["style.css"],
  cards: [{ slot: "left", html: "card.html", icon: "⇪", desc: "Paquetes del sistema por actualizar", order: 4, title: "Paquetes", init: initPackages, show: () => loadPackages(), slow: () => loadPackages() }],
};
