// Lo que comparten las partes del Indexador: qué se está viendo y cómo se pinta.
import { api, el } from "/js/api.js";
import { volver } from "./titulos.js";

/** Lo que se está viendo. Lo leen y lo cambian todas las partes. */
export const est = {
  tipo: "todo",
  lengua: "",        // ver solo las de un idioma de los ajustes; vacío: todos ellos
  turno: 0,          // la última búsqueda manda: lo que llegue tarde de otra se ignora
  resultados: [],
  populares: false,  // lo que hay en `resultados`: lo más visto, o lo que se ha buscado
  titulos: [],       // lo último de /descargas: lo que baja, lo bajado y lo que se sigue, por título
  idiomas: [],       // [["es", "Español"], …] de los ajustes; lo dice /descargas
  alRefrescar: null, // lo que hay que repintar del título abierto cuando llega lo anterior
  deDescargas: false, // si se ha llegado a un título desde su tarjeta de Descargas
};

export const $ = (id) => document.getElementById(id);
export const pinta = (...n) => $("med-body").replaceChildren(...n.flat().filter(Boolean));
export const aviso = (t, bad = false) => el("p", { class: bad ? "form-error" : "muted small" }, t);
export const nombre = (t) => (t.anio ? `${t.titulo} (${t.anio})` : t.titulo);
export const num = (s, e) => `${s}x${String(e).padStart(2, "0")}`;
export const temp = (n) => (n ? `Temporada ${n}` : "Especiales");
export const cap = (n) => (n === 1 ? "1 capítulo" : `${n} capítulos`);
export const dia = (s) => new Date(s * 1000).toLocaleDateString("es-ES", { day: "numeric", month: "short" });
export const hora = (s) => new Date(s * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });

/** Un botón cuadrado con un icono; `texto` es lo que hace. */
export const cuadrado = (icono, texto, onclick, disabled = false) =>
  el("button", { class: "btn btn-primary med-cuadrado", "aria-label": texto, title: texto, onclick, disabled }, icono);

/** En el móvil se ve un apartado cada vez. */
export const estrecho = () => getComputedStyle($("med-ver")).display !== "none";

/** En el móvil va una cosa cada vez; en una pantalla ancha se ve todo y esto no hace nada. */
export function ver(que) {
  $("med-cols").dataset.ver = que;
  for (const x of $("med-ver").children) x.classList.toggle("active", x.dataset.ver === que);
  if (estrecho()) for (const d of document.querySelectorAll("#med-cols .med-sec")) if (d.dataset.sec === que || que === "proveedores" && d.dataset.sec === "subtitulos") d.open = true;
}

/** Vuelve a algo que ya se tenía, sin esperar a nada. */
export function ir(nodos) {
  est.turno++;
  est.alRefrescar = null;
  pinta(nodos);
}

/** Hace `fn` y pinta lo que devuelva, salvo que mientras tanto se haya pedido otra cosa. Sin `espera` deja lo que haya hasta entonces. */
export async function paso(espera, fn) {
  const mio = ++est.turno;
  if (espera) pinta(aviso(espera));
  try {
    const nodos = await fn();
    if (mio !== est.turno) return;
    est.alRefrescar = null;
    pinta(nodos);
    const vivos = [nodos].flat().filter((n) => n?.refresca);
    if (vivos.length) est.alRefrescar = () => { for (const n of vivos) n.refresca(); };
    est.alRefrescar?.();
  } catch (e) {
    if (mio === est.turno && e.message !== "no autenticado") pinta(aviso(e.message, true), est.resultados.length ? volver() : null);
  }
}

/** Pregunta qué hay ya de esos títulos y lo pinta donde toque. Llega después: no hace esperar a nada. */
export function loQueTengo(ids, pinta_) {
  const mio = est.turno;
  api(`/api/medios/tengo?ids=${ids.join(",")}`).then((hay) => { if (mio === est.turno) pinta_(hay); }).catch(() => {});
}
export const deId = (id) => est.titulos.find((v) => v.id === id);
export const deHash = (h) => est.titulos.flatMap((v) => v.descargas).find((d) => d.hash === h);
export const trae = (d, s, e) => (d.episodios ? d.episodios.some(([a, b]) => a === s && (e == null || b === e)) : d.pack === "varias" || d.temporada === s);
export const sirve = (o) => !o.raro && o.seeds !== 0 && o.calidad !== "cam";
