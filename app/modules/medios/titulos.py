"""Reconocer un título por el nombre de un archivo o de un torrent: para no ofrecer el de otra serie y para saber qué hay
ya en el servidor."""
import posixpath
import re
import unicodedata
from collections import Counter

VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|webm|mov|wmv)\Z", re.I)
ANIO = re.compile(r"\b(19[2-9]\d|20[0-4]\d)\b")
DELANTE = re.compile(r"^\s*(?:(?:\[[^\]]*\]|【[^】]*】)\s*)+|^\s*(?:19|20)\d\d\s+-\s+")  # «[Grupo] …», «1995 - …»
# Donde acaba el título: el año, la temporada, el episodio, la calidad o lo que vaya entre corchetes
CORTE = re.compile(r"[\[(【]|\b(19[2-9]|20[0-4])\d\b|\bs\d{1,2}(\b|[ -]*e\d)|\b\d{1,2}x\d{1,3}\b|\b(temporadas?|seasons?|complete|completa|cap)\b"
                   r"|\s-\s\d{2,4}\b|\bep?\s?\d{2,3}\b|\bm?(480|720|1080|2160)[pi]?\b|\b(4k|uhd|bdrip|brrip|bluray|blu-ray|bdremux|dvdrip|web-?dl"
                   r"|web-?rip|hdtv|microhd|hdrip|remux)\b", re.I)
COMUNES = set("the of and to in on for with la el los las de del un una en le les des du der die das no wa ga wo ni "
              "movie film serie series tv ova".split())
FRECUENTE = 3  # un nombre que sale en tantos torrents es otra forma de llamarlo («Origen»), no un error


def normal(s: str) -> str:
    """Sin tildes, mayúsculas ni signos: «Top Gun: Ídolos del aire» → «top gun idolos del aire»."""
    s = "".join(c for c in unicodedata.normalize("NFKD", re.sub("['’´`]", "", s).replace("&", " and ")) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", s.lower().replace("_", " ")))


def partir(nombre: str) -> tuple[str, int | None]:
    """(título normalizado, año) de un nombre de archivo o de torrent."""
    n = re.sub(r"[._]", " ", VIDEO.sub("", nombre))
    sin = DELANTE.sub("", n) or n
    m = CORTE.search(sin, 1)
    anio = ANIO.search(n, 1) or ANIO.match(n)
    return normal(sin[:m.start()] if m else sin), int(anio[1]) if anio else None


def _palabras(*nombres: str) -> set[str]:
    return {p for n in nombres for p in normal(n).split() if len(p) > 1 and p not in COMUNES and re.match(r"[a-z0-9]+\Z", p)}


def marcar_raros(opciones: list[dict], nombres: list[str]) -> None:
    """`raro`: el nombre del torrent no se parece en nada al título ni a cómo lo llaman los demás. Los proveedores a veces
    cuelgan un torrent de la serie que no es. Lo doblado al español no se toca: suele ir con el título traducido."""
    def suyas(o):
        return _palabras(partir(o["nombre"])[0], partir(posixpath.basename(o["archivo"]))[0])
    mias = [suyas(o) for o in opciones]
    veces = Counter(p for ps in mias for p in ps)
    buenas = _palabras(*nombres)
    if not buenas:
        return
    for o, ps in zip(opciones, mias):
        o["raro"] = bool(ps and not ps & buenas and not {"es", "lat"} & set(o["audio"])
                         and max(veces[p] for p in ps) < FRECUENTE)
