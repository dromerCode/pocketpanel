// Lo que comparten la pestaña, la tarjeta y los ajustes.
import { el } from "/js/api.js";

const IDIOMAS = { es: "castellano", lat: "latino", en: "inglés", fr: "francés", de: "alemán", it: "italiano", pt: "portugués",
  ja: "japonés", ko: "coreano", zh: "chino", ru: "ruso", uk: "ucraniano", pl: "polaco", hi: "hindi", th: "tailandés",
  nl: "neerlandés", sv: "sueco", no: "noruego", da: "danés", fi: "finés", tr: "turco", he: "hebreo", cs: "checo",
  hu: "húngaro", ro: "rumano", el: "griego", vi: "vietnamita", id: "indonesio", ar: "árabe" };
export const idioma = (k) => IDIOMAS[k] || k;

/** Punto de color de un proveedor: verde si contesta, rojo si no, gris si aún no se sabe. */
export function luz(p) {
  const [cls, txt] = p.apartado_s ? ["bad", "apartado"] : p.ok === false ? ["bad", "no contesta"]
    : p.ok ? ["ok", "contesta"] : ["", "sin comprobar"];
  return el("i", { class: `light ${cls}`, title: txt, role: "img", "aria-label": txt });
}
