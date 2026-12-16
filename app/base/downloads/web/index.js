// Descargas: tarjeta en Estado (velocidad, lo que se está bajando, pausar y reanudar) y su ventana con la lista entera.
import { api, panel } from "/js/api.js";
import { eta, init as initDialog, speed, toggle, web } from "./downloads.js";

const $ = (id) => document.getElementById(id);

function text(d) {
  if (d.error) return d.error;
  if (!d.now) return "Nada descargándose";
  return [`${Math.round(d.now.progress * 100)}%`, d.now.paused ? "en pausa" : d.now.eta != null ? `quedan ${eta(d.now.eta)}` : null,
    d.paused && !d.now.paused ? `${d.paused} en pausa` : null].filter(Boolean).join(" · ");
}

async function load() {
  const { qbit, arr } = panel.downloads;
  if (!qbit) {  // sin conectar no se pregunta nada
    $("dl-top").hidden = true;
    $("dl-open").href = arr.length ? "#downloads" : "#modules/conexiones/qbittorrent";
    $("dl-sub").textContent = arr.length ? "Cola y estrenos. qBittorrent, sin conectar" : "Conecta qBittorrent para ver tus descargas →";
    return;
  }
  try {
    const d = await api("/api/downloads/summary");
    $("dl-down").textContent = `↓ ${speed(d.dl)}`;
    $("dl-up").textContent = `↑ ${speed(d.up)}`;
    $("dl-pause").disabled = !d.can_pause;
    $("dl-resume").disabled = !d.can_resume;
    $("dl-now").hidden = $("dl-bar").hidden = !d.now;
    if (d.now) {
      $("dl-name").textContent = $("dl-name").title = d.now.name;
      $("dl-bar").firstElementChild.style.width = `${d.now.progress * 100}%`;
      $("dl-bar").classList.toggle("off", d.now.paused);
      const more = d.active + d.paused - 1;
      $("dl-more").hidden = !more;
      $("dl-more").textContent = `+${more} más`;
    }
    $("dl-sub").textContent = text(d);
    $("dl-sub").classList.toggle("bad", !!d.error);
  } catch (e) {
    if (e.message !== "no autenticado") $("dl-sub").textContent = e.message;
  }
}

export default {
  styles: ["style.css"],
  cards: [{ slot: "left", html: "card.html", icon: "↓", desc: "Lo que se está bajando en qBittorrent, con pausar, reanudar y abrirlo", order: 1, show: load, fast: load }],
  async init() {
    if (web()) {
      $("dl-web").href = web();
      $("dl-web").hidden = false;
    }
    $("dl-pause").onclick = () => toggle("/api/downloads/pause", "Todo en pausa");
    $("dl-resume").onclick = () => toggle("/api/downloads/resume", "Todo reanudado");
    const html = await (await fetch(new URL("dialog.html", import.meta.url))).text();
    initDialog(html, load);
  },
};
