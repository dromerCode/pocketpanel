// Lo que se sabe de un certificado sin preguntar a nadie: si vale para unos dominios y cuánto le queda.

const covers = (c, d) => c.domains.includes(d) || c.domains.includes(`*.${d.split(".").slice(1).join(".")}`);

/** Los que valen para todos esos dominios y no han caducado; el que ya tuviera el host (`current`) sale siempre. */
export function usable(certs, domains, current = 0) {
  return certs.filter((c) => c.id === current
    || (domains.length && !(c.days < 0) && domains.every((d) => covers(c, d))));
}

export const certCls = (days) => (days == null ? "" : days <= 3 ? "bad" : days <= 14 ? "warn" : "ok");
export const daysText = (days) => (days == null ? "sin fecha" : days < 0 ? "caducado" : days === 0 ? "caduca hoy" : `${days} d`);
