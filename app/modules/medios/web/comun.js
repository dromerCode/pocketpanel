// Lo que comparten la pestaña, la tarjeta y los ajustes.
import { el } from "/js/api.js";

const IDIOMAS = { es: "castellano", lat: "latino", en: "inglés", fr: "francés", de: "alemán", it: "italiano", pt: "portugués",
  ja: "japonés", ko: "coreano", zh: "chino", ru: "ruso", uk: "ucraniano", pl: "polaco", hi: "hindi", th: "tailandés",
  nl: "neerlandés", sv: "sueco", no: "noruego", da: "danés", fi: "finés", tr: "turco", he: "hebreo", cs: "checo",
  hu: "húngaro", ro: "rumano", el: "griego", vi: "vietnamita", id: "indonesio", ar: "árabe" };
export const idioma = (k) => IDIOMAS[k] || k;

export const mb = (v) => (v == null ? "sin medir" : `${Number(v).toLocaleString("es-ES", { maximumFractionDigits: 1 })} MB`);
export const seg = (ms) => (ms == null ? "sin medir" : `${(ms / 1000).toLocaleString("es-ES", { maximumFractionDigits: 1 })} s`);

/** Punto de color de un proveedor: verde si contesta, rojo si no, gris si aún no se sabe o está parado a propósito. */
export function luz(p) {
  const parado = p.contenedor === "parado";
  const [cls, txt] = p.apartado_s ? ["bad", "apartado"] : p.ok === false ? ["bad", "no contesta"]
    : parado ? ["", "en reposo"] : p.ok ? ["ok", "contesta"] : ["", "sin comprobar"];
  return el("i", { class: `light ${cls}`, title: txt, role: "img", "aria-label": txt });
}

/** «Reposo 0 MB · en uso 284 MB», con lo que falta por medir dicho claramente. */
export function resumen(c) {
  if (!c.locales) return `0 MB extra en tu servidor · dentro del panel: ${mb(c.panel_mb)}`;
  const falta = [...c.faltan, ...(c.panel_mb == null ? ["el panel"] : [])];
  return `Reposo: ${mb(c.reposo_mb)} · en uso: ${mb(c.uso_mb)}${falta.length ? ` (sin medir: ${falta.join(", ")})` : ""}`;
}
