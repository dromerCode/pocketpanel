// La tarjeta de Estado.
import { api, el } from "/js/api.js";
import { $ } from "./pantalla.js";

const ANCHO_VIG = 86, HUECO_VIG = 8;  // px de cada carátula y de lo que hay entre ellas
let pagVigila = 0, porPagina = 0, repintaVigila = null, mideVigila = null;

/** Cuántas caben a lo ancho en la tarjeta, que cambia con la pantalla. */
function caben() {
  const w = $("med-vigila")?.clientWidth || 0;
  return Math.max(2, Math.floor((w + HUECO_VIG) / (ANCHO_VIG + HUECO_VIG)));
}

/** Cuándo sale el próximo episodio: «1x12 · sáb 26». */
function proximo(s) {
  if (s.buscando?.length) return [`buscando ${s.buscando[0]}`, "warn"];
  if (!s.proximo) return ["sin fecha", ""];
  const f = new Date(s.proximo.cuando * 1000).toLocaleDateString("es-ES", { weekday: "short", day: "numeric" });
  return [`${s.proximo.episodio} · ${f}`, ""];
}

/** Tarjeta de Estado: un buscador, las series que sigues y siguen en emisión (de tres en tres) y cómo van los proveedores. */
export async function loadCard() {
  try {
    const [d, s] = await Promise.all([api("/api/medios/estado"), api("/api/medios/seguidas")]);
    const series = s.series.filter((x) => x.emision);
    const pinta = () => {
      const primera = pagVigila * (porPagina || 1);
      porPagina = caben();
      const paginas = Math.max(1, Math.ceil(series.length / porPagina));
      pagVigila = Math.min(Math.floor(primera / porPagina), paginas - 1);
      $("med-vigila").style.setProperty("--n", porPagina);
      const trozo = series.slice(pagVigila * porPagina, (pagVigila + 1) * porPagina);
      $("med-vigila").replaceChildren(...(trozo.length ? trozo.map((x) => {
        const [txt, cls] = proximo(x);
        return el("a", { class: "med-vig", href: `#medios/serie/${x.id}`, title: `${x.titulo} · ${txt}` },
          x.poster ? el("img", { src: x.poster, alt: "", loading: "lazy" }) : el("span", { class: "med-vig-sin" }, "▷"),
          el("span", { class: "med-vig-tit" }, x.titulo),
          el("span", { class: `med-vig-sub ${cls}` }, txt));
      }) : [el("span", { class: "muted small" }, s.series.length ? "Ninguna de las que sigues está en emisión" : "No sigues ninguna serie")]));
      const flecha = (txt, paso, etiqueta) => el("button", { class: "btn btn-sm btn-ghost", "aria-label": etiqueta, disabled: pagVigila + paso < 0 || pagVigila + paso >= paginas,
        onclick: () => { pagVigila += paso; pinta(); } }, txt);
      $("med-vig-flechas").replaceChildren(...(paginas > 1 ? [flecha("‹", -1, "Anteriores"), el("span", { class: "muted small" }, `${pagVigila + 1}/${paginas}`), flecha("›", 1, "Siguientes")] : []));
    };
    repintaVigila = pinta;
    pinta();
    if (!mideVigila && window.ResizeObserver && $("med-vigila")) {
      mideVigila = new ResizeObserver(() => { if (repintaVigila && caben() !== porPagina) repintaVigila(); });
      mideVigila.observe($("med-vigila"));
    }
    const caidos = d.proveedores.filter((p) => p.ok === false || p.apartado_s).length;
    $("med-card-sub").replaceChildren(...(d.proveedores.length
      ? [el("span", {}, `${d.proveedores.length} proveedores`), caidos ? el("span", { class: "warn" }, ` · ${caidos} sin contestar`) : el("span", { class: "muted" }, " · todos bien")]
      : ["Elige dónde buscar →"]));
  } catch (e) {
    if (e.message !== "no autenticado") $("med-vigila").replaceChildren(el("span", { class: "muted small" }, e.message));
  }
}
