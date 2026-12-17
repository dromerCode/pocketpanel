"""Cómo se llama cada episodio al terminar («Mi Serie S01E02.mkv»). El cambio lo hace qBittorrent, que así lo sigue compartiendo."""
import posixpath
import re

from .descargas import limpio
from .parsers import episodios_de

PLANTILLA = "{serie} S{temporada}E{episodio}"
TEXTO = re.compile(r"\.(srt|ass|ssa|sub|idx|sup|vtt)\Z", re.I)


def nombre(plantilla: str, serie: str, temporada: int, episodio: int) -> str:
    n = plantilla.replace("{temporada}", f"{temporada:02d}").replace("{episodio}", f"{episodio:02d}")
    return limpio(n.replace("{serie}", limpio(serie)))


def plan(x: dict, archivos: list[dict], mapa: dict[str, tuple[int, int]], plantilla: str) -> dict[str, str]:
    """{ruta de ahora: la que le toca}, dentro de la carpeta del torrent. `mapa`: qué episodio es cada vídeo. Los subtítulos que
    se llamen como su vídeo van con él. No se toca lo que traiga dos episodios en un archivo, ni dos archivos del mismo."""
    hay, out = [a["nombre"] for a in archivos if a["bajado"]], {}
    eps = [tuple(e) for e in mapa.values()]
    for viejo, ep in mapa.items():
        dice = episodios_de(posixpath.basename((x.get("antes") or {}).get(viejo, viejo)))
        if viejo not in hay or eps.count(tuple(ep)) > 1 or dice and dice[2] > dice[1]:
            continue
        carpeta, base = posixpath.split(viejo)
        tallo, ext = posixpath.splitext(base)
        destino, nuevo = f"Season {ep[0]:02d}" if x["pack"] == "varias" else "", nombre(plantilla, x["titulo"], *ep)
        out[viejo] = posixpath.join(destino, nuevo + ext.lower())
        for n in hay:
            if TEXTO.search(n) and tallo in n and tallo != nuevo:
                suya, suelto = posixpath.split(n)
                out[n] = posixpath.join(destino, suelto.replace(tallo, nuevo)) if suya == carpeta else n.replace(tallo, nuevo)
    return {a: b for a, b in out.items() if a != b}
