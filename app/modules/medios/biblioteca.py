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

from ...base.downloads.downloads import DownloadsError
from ...ssh import SSHError
from .subtitulos import MUESTRA, episodio_de
from .titulos import normal, partir

log = logging.getLogger("pocketpanel.medios")
TTL = 300
BORRADO = 3600
NO_ESTA = "PPNOESTA"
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


async def _nada() -> set[str]:
    return set()


class Biblioteca:
    """`a_medias()`: las rutas, dentro de la carpeta, de lo que qBittorrent aún no ha terminado: está en el disco, pero no
    se tiene."""
    def __init__(self, opts: dict, ssh, clock=time.time, a_medias=_nada):
        self.opts, self.ssh, self.clock, self.a_medias = opts, ssh, clock, a_medias
        self._jf, self._ar, self._hasta = Indice(), Indice(), 0.0
        self._borrados: dict[tuple, float] = {}
        self.leida = False  # si se ha podido mirar la carpeta: si no, que no conste algo no quiere decir que falte
        self._turno = asyncio.Lock()

    async def _jellyfin(self, ind: Indice) -> None:
        if db := self.opts["jellyfin_db"].strip():
            uri = shlex.quote(f"file:{db}?mode=ro")
            de_jellyfin(ind, await self.ssh.run(f"sqlite3 -json {uri} {shlex.quote(SQL)} 2>/dev/null", timeout=20))

    async def _archivos(self, ind: Indice) -> None:
        base = shlex.quote(self.opts["carpeta_host"].strip() or self.opts["carpeta_base"])
        exts = " -o ".join(f"-iname '*.{e}'" for e in ("mkv", "mp4", "avi", "m4v", "ts", "webm"))
        out = await self.ssh.run(f"[ -d {base} ] || echo {NO_ESTA}; find {base} -maxdepth 6 -type f -size +20M \\( {exts} \\) -printf '%P\\n' 2>/dev/null | head -n {MAX_ARCHIVOS}",
                                 timeout=30)
        if out.startswith(NO_ESTA):
            raise ValueError("la carpeta no existe")
        try:
            fuera = await self.a_medias()
        except DownloadsError:
            fuera = set()  # mejor creer que se tiene algo que bajarlo otra vez
        de_archivos(ind, [r for r in out.splitlines() if r not in fuera], {normal(self.opts[k]) for k in ("carpeta_peliculas", "carpeta_series")})

    async def indices(self) -> tuple[Indice, Indice]:
        """(lo que dice Jellyfin, lo que hay en la carpeta). Si un sitio falla, lo que se sepa por el otro."""
        async with self._turno:
            if self.clock() >= self._hasta:
                self._hasta = self.clock() + TTL  # antes de mirar: si algo cambia mientras tanto, se vuelve a mirar
                self._jf, self._ar, self.leida = Indice(), Indice(), True
                for f, ind in ((self._jellyfin, self._jf), (self._archivos, self._ar)):
                    try:
                        await f(ind)
                    except (SSHError, DownloadsError, ValueError, KeyError, TypeError) as e:
                        log.info("biblioteca: %s", type(e).__name__)
                        self.leida = self.leida and ind is not self._ar
            return self._jf, self._ar

    def olvidar(self, iid: str | None = None, eps=()) -> None:
        """Ha cambiado lo que hay. Con `iid`, es que se ha borrado: Jellyfin tarda en enterarse, y hasta entonces no se le cree."""
        self._hasta = 0.0
        for e in eps if iid else ():
            self._borrados[iid, e] = self.clock() + BORRADO
        if iid and not eps:
            self._borrados[iid, None] = self.clock() + BORRADO

    async def de(self, t: dict) -> bool | set[tuple[int, int]]:
        """De una película, si está. De una serie, qué episodios: {(temporada, episodio)}."""
        (jf, ar), n = await self.indices(), normal(t["titulo"])
        self._borrados = {k: v for k, v in self._borrados.items() if v > self.clock()}
        if t["tipo"] == "series":
            de_jf = {e for e in jf.series.get(t["id"], set()) | jf.series_n.get(n, set()) if (t["id"], e) not in self._borrados}
            return de_jf | ar.series_n.get(n, set())

        def por_nombre(ind):
            return any(a is None or not t.get("anio") or abs(a - t["anio"]) <= 1 for a in ind.pelis_n.get(n, ()))
        return por_nombre(ar) or (t["id"], None) not in self._borrados and (t["id"] in jf.pelis or por_nombre(jf))
