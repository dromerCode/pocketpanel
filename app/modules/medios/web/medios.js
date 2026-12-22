// La pestaña del Indexador: el buscador, los apartados y cada cuánto se refresca.
import { openModuleSettings } from "/js/modules.js";
import { descargas, prisa } from "./descargas.js";
import { $, est, ver } from "./pantalla.js";
import { abrir, buscar, verPopulares } from "./titulos.js";
import { cargar as cargarProveedores, montar, tmdb } from "./proveedores.js";

let timer = null;
let tecleo = null;

/** Los apartados del lateral se pliegan, y se recuerda cuáles. En el móvil, el que se elige arriba va abierto. */
function apartados() {
  const abiertos = new Set((localStorage.getItem("medios-apartados") ?? "descargas").split(","));
  for (const d of document.querySelectorAll("#med-cols .med-sec")) {
    d.open = abiertos.has(d.dataset.sec);
    d.querySelector("summary").onclick = () => setTimeout(() => {  // solo cuando lo pliega la persona
      if (d.open) abiertos.add(d.dataset.sec);
      else abiertos.delete(d.dataset.sec);
      localStorage.setItem("medios-apartados", [...abiertos].filter(Boolean).join(","));
    });
  }
}

/** La página principal: sin búsqueda y con lo más visto. */
function inicio() {
  clearTimeout(tecleo);
  $("med-q").value = "";
  est.tipo = "todo";
  for (const x of $("med-tipo").children) x.classList.toggle("active", x.dataset.tipo === est.tipo);
  ver("buscar");
  verPopulares();
  document.querySelector("#view-medios .scroll").scrollTop = 0;
}

function pedir(q) {
  $("med-q").value = q;
  ver("buscar");
  buscar(q);
}

export function init() {
  montar($("med-provs"), $("med-subs"));
  apartados();
  $("med-inicio").onclick = inicio;
  // En el móvil no cabe el título: hace lo mismo volver a tocar la pestaña estando ya en ella
  document.querySelector('.tabbar a[data-tab="medios"]')?.addEventListener("click", () => { if (!$("view-medios").hidden) inicio(); });
  $("med-cols").after(tmdb());
  $("med-ver").onclick = (e) => { const b = e.target.closest("[data-ver]"); if (b) ver(b.dataset.ver); };
  $("med-q").oninput = () => {  // se busca mientras se escribe
    clearTimeout(tecleo);
    const q = $("med-q").value.trim();
    if (!q) verPopulares();
    else if (q.length > 1) tecleo = setTimeout(() => buscar(q), 300);
  };
  $("med-card-form").onsubmit = (e) => {
    e.preventDefault();
    const i = e.target.querySelector("input");
    if (i.value.trim()) location.hash = `#medios/buscar/${encodeURIComponent(i.value.trim())}`;
    i.value = "";
  };
  $("med-form").onsubmit = (e) => {
    e.preventDefault();
    const q = $("med-q").value.trim();
    clearTimeout(tecleo);
    $("med-q").blur();  // en el móvil, fuera el teclado
    if (q) buscar(q);
  };
  $("med-tipo").onclick = (e) => {
    const b = e.target.closest("[data-tipo]");
    if (!b) return;
    est.tipo = b.dataset.tipo;
    for (const x of $("med-tipo").children) x.classList.toggle("active", x === b);
    if ($("med-q").value.trim()) $("med-form").requestSubmit();
    else verPopulares();
  };
  $("med-ajustes").onclick = () => openModuleSettings("medios");
}

export function show(args = []) {
  if (args[0]) history.replaceState(null, "", "#medios");  // que «atrás» no repita la búsqueda
  if (args[0] === "serie" && /^tt\d+$/.test(args[1] || "")) {
    ver("buscar");
    abrir({ tipo: "series", id: args[1] });
  } else if (args[0] === "buscar" && args[1]) pedir(decodeURIComponent(args[1]));
  else if (!est.turno) verPopulares();
  if (args[0] === "proveedores") {
    ver("proveedores");
    $("med-provs").closest("details").open = true;
    $("med-provs").scrollIntoView({ block: "nearest" });
  }
  cargarProveedores();
  descargas();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) descargas(); }, 5000);
}

export function hide() {
  clearInterval(timer);
  clearTimeout(prisa);
  clearTimeout(tecleo);
  timer = null;
}
