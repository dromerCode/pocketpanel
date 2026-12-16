"""Qué hay ya en el servidor, para no descargarlo dos veces. Se mira en dos sitios, por SSH y sin cambiar nada:

- La base de datos de Jellyfin, si se dice dónde está: ya tiene cada cosa con su identificador de IMDb, se llame como se
  llame el archivo. (Esquema de Jellyfin 10.11: BaseItems y BaseItemProviders.)
- Los nombres de los archivos de la carpeta de descargas, que valen para lo recién bajado y sin Jellyfin."""
import asyncio
import json
import logging
import re
import shlex
import time
from dataclasses import dataclass, field

from ...ssh import SSHError
from .subtitulos import MUESTRA, episodio_de
from .titulos import normal, partir

log = logging.getLogger("pocketpanel.medios")
TTL = 300
MAX_ARCHIVOS = 30000
TEMPORADA = re.compile(r"^(?:season|temporada|s|t)[ ._-]*(\d{1,2})\b", re.I)
GENERICAS = {"series", "peliculas", "pelis", "movies", "tv", "tv shows", "shows", "anime", "peliculas anime", "downloads", "descargas"}
SQL = """select 'P' t, p.ProviderValue i, b.Name n, b.OriginalTitle o, b.ProductionYear a, null s, null e
from BaseItems b left join BaseItemProviders p on p.ItemId=b.Id and p.ProviderId='Imdb'
where b.Type like '%.Movies.Movie' and not b.IsVirtualItem
union all select 'E', p.ProviderValue, s.Name, s.OriginalTitle, s.ProductionYear, e.ParentIndexNumber, e.IndexNumber
from BaseItems e join BaseItems s on s.Id=e.SeriesId left join BaseItemProviders p on p.ItemId=s.Id and p.ProviderId='Imdb'
where e.Type like '%.TV.Episode' and not e.IsVirtualItem and e.IndexNumber is not null;"""


@dataclass
class Indice:
    pelis: set = field(default_factory=set)       # ids de IMDb
    pelis_n: dict = field(default_factory=dict)   # título normalizado → años (None: no lo dice)
    series: dict = field(default_factory=dict)    # id de IMDb → {(temporada, episodio)}
    series_n: dict = field(default_factory=dict)  # título normalizado → {(temporada, episodio)}

    def peli(self, nombre: str, anio: int | None) -> None:
        if nombre:
            self.pelis_n.setdefault(nombre, set()).add(anio)

    def episodio(self, nombre: str, ep: tuple[int, int]) -> None:
        if nombre:
            self.series_n.setdefault(nombre, set()).add(ep)


def de_jellyfin(ind: Indice, out: str) -> None:
    for x in json.loads(out or "[]"):
        nombres = {normal(n) for n in (x["n"], x["o"]) if n}
        if x["t"] == "P":
            if x["i"]:
                ind.pelis.add(x["i"])
            for n in nombres:
                ind.peli(n, x["a"])
        else:
            ep = (1 if x["s"] is None else x["s"], x["e"])  # en el anime suele faltar la temporada
            if x["i"]:
                ind.series.setdefault(x["i"], set()).add(ep)
            for n in nombres:
                ind.episodio(n, ep)


def de_archivos(ind: Indice, rutas: list[str], genericas: set[str] = frozenset()) -> None:
    for ruta in rutas:
        *carpetas, nombre = ruta.split("/")
        if MUESTRA.search(nombre):
            continue
        temporada = next((int(m[1]) for c in reversed(carpetas) if (m := TEMPORADA.match(c))), None)
        ep = episodio_de(nombre, temporada or 1)
        # El título puede estar en el archivo o en cualquiera de sus carpetas
        for n, anio in map(partir, [nombre, *(c for c in carpetas if not TEMPORADA.match(c))]):
            if n in GENERICAS or n in genericas:
                continue
            ind.episodio(n, ep) if ep else ind.peli(n, anio)


class Biblioteca:
    def __init__(self, opts: dict, ssh, clock=time.time):
        self.opts, self.ssh, self.clock = opts, ssh, clock
        self._ind, self._hasta = Indice(), 0.0
        self._turno = asyncio.Lock()

    async def _jellyfin(self, ind: Indice) -> None:
        if db := self.opts["jellyfin_db"].strip():
            uri = shlex.quote(f"file:{db}?mode=ro")
            de_jellyfin(ind, await self.ssh.run(f"sqlite3 -json {uri} {shlex.quote(SQL)} 2>/dev/null", timeout=20))

    async def _archivos(self, ind: Indice) -> None:
        base = shlex.quote(self.opts["carpeta_host"].strip() or self.opts["carpeta_base"])
        exts = " -o ".join(f"-iname '*.{e}'" for e in ("mkv", "mp4", "avi", "m4v", "ts", "webm"))
        out = await self.ssh.run(f"find {base} -maxdepth 6 -type f -size +20M \\( {exts} \\) -printf '%P\\n' 2>/dev/null | head -n {MAX_ARCHIVOS}",
                                 timeout=30)
        de_archivos(ind, out.splitlines(), {normal(self.opts[k]) for k in ("carpeta_peliculas", "carpeta_series")})

    async def indice(self) -> Indice:
        """Si un sitio falla, lo que se sepa por el otro."""
        async with self._turno:
            if self.clock() >= self._hasta:
                ind = Indice()
                for f in (self._jellyfin, self._archivos):
                    try:
                        await f(ind)
                    except (SSHError, ValueError, KeyError, TypeError) as e:
                        log.info("biblioteca: %s", type(e).__name__)
                self._ind, self._hasta = ind, self.clock() + TTL
            return self._ind

    async def de(self, t: dict) -> bool | set[tuple[int, int]]:
        """De una película, si está. De una serie, qué episodios: {(temporada, episodio)}."""
        ind, n = await self.indice(), normal(t["titulo"])
        if t["tipo"] == "series":
            return ind.series.get(t["id"], set()) | ind.series_n.get(n, set())
        anios = ind.pelis_n.get(n, ())
        return t["id"] in ind.pelis or any(a is None or not t.get("anio") or abs(a - t["anio"]) <= 1 for a in anios)
