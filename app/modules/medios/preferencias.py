"""Qué se prefiere de lo que hay: la calidad, cuánto puede ocupar, cómo está codificado y qué no se quiere ver. Lo dicen los
ajustes y, si una serie que se sigue tiene lo suyo, manda lo de la serie. Al elegir solo, lo que pega se descarta; en la lista
sale igual, pero detrás y diciendo por qué."""
import re

GB = 1024 ** 3
NIVEL = {"480p": 1, "720p": 2, "1080p": 3, "2160p": 4}
CALIDADES = {720: "720p", 1080: "1080p", 2160: "2160p"}  # las que se pueden pedir
ORDEN = {720: ("720p", "1080p", "480p", "2160p"), 1080: ("1080p", "720p", "2160p", "480p"), 2160: ("2160p", "1080p", "720p", "480p")}
HDR = re.compile(r"\b(hdr(10)?\+?|dovi|dolby ?vision|dv|hlg)(?!\w)", re.I)
CODEC = {"x265": re.compile(r"\b([xh] ?265|hevc)\b", re.I), "x264": re.compile(r"\b([xh] ?264|avc)\b", re.I)}


def palabras(texto: str) -> list[str]:
    return [p for x in texto.split(",") if (p := " ".join(re.sub(r"[._]", " ", x).lower().split()))]


class Gustos:
    def __init__(self, opts: dict, propias: dict | None = None):
        """`propias`: las de una serie, {"calidad": 720 | 1080 | 2160 | None, "gb": por capítulo | None}."""
        suya, maxima = propias or {}, opts["calidad_max"]
        pide = suya.get("calidad") or min(opts["calidad_pref"], maxima or 2160)
        self.calidad = pide if pide in ORDEN else 1080
        self.meta = NIVEL[CALIDADES[self.calidad]]                                    # hasta dónde se mejora solo
        self.tope = max(NIVEL[CALIDADES.get(maxima, "2160p")], self.meta)            # más que esto no se elige solo
        self.gb = {"series": suya.get("gb") or opts["gb_capitulo"], "movie": opts["gb_pelicula"]}
        self.codec, self.hdr = opts["codec"], opts["hdr"]
        self.vetadas = palabras(opts["vetadas"])

    def orden(self, o: dict) -> tuple:
        """Para ordenar: delante, lo que más se parece a lo que se prefiere."""
        nombre, orden = re.sub(r"[._]", " ", o["nombre"]), ORDEN[self.calidad]
        hdr = bool(HDR.search(nombre))
        otro = next((k for k, rx in CODEC.items() if rx.search(nombre)), None)
        return (self.hdr == "mejor sin HDR" and hdr, orden.index(o["calidad"]) if o["calidad"] in orden else 9 if o["calidad"] == "cam" else 4,
                self.hdr == "mejor con HDR" and not hdr, 0 if self.codec in ("da igual", otro) else 1 if otro is None else 2)

    def pega(self, o: dict, tipo: str, eps: int = 0) -> str:
        """Por qué no se elegiría solo, o "". `eps`: cuántos episodios tiene la temporada, por si es un pack entero."""
        nombre = " ".join(re.sub(r"[._]", " ", o["nombre"]).lower().split())
        if p := next((p for p in self.vetadas if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", nombre)), None):
            return f"lleva «{p}»"
        n = 1
        if o["pack"] and o["tamano_de"] == "torrent":
            n = o["tramo"][1] - o["tramo"][0] + 1 if o["tramo"] else eps if o["pack"] == "temporada" and tipo == "series" else 0
        if self.gb[tipo] and n > 0 and (o["tamano"] or 0) / n > self.gb[tipo] * GB:
            return f"pasa de {self.gb[tipo]} GB" + (" por capítulo" if tipo == "series" else "")
        return ""


def leer(x) -> dict:
    """Las de una serie, como llegan del panel. ValueError."""
    if not isinstance(x, dict) or x.keys() - {"calidad", "gb"}:
        raise ValueError("preferencias no válidas")
    c, gb = x.get("calidad") or None, x.get("gb") or None
    if c is not None and (type(c) is not int or c not in ORDEN) or gb is not None and (type(gb) is not int or not 1 <= gb <= 200):
        raise ValueError("preferencias no válidas")
    return {k: v for k, v in (("calidad", c), ("gb", gb)) if v}
