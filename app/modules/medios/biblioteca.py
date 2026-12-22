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
from collections import Counter
from dataclasses import dataclass, field

from ...base.downloads.downloads import DownloadsError
from ...ssh import SSHError
from .subtitulos import MUESTRA, episodio_de
from .titulos import normal, partir

log = logging.getLogger("pocketpanel.medios")
TTL = 300
NO_ESTA = "PPNOESTA"
MAX_ARCHIVOS = 30000
TEMPORADA = re.compile(r"^(?:season|temporada|s|t)[ ._-]*(\d{1,2})\b", re.I)
CON_ANIO = re.compile(r"\S \(((?:19|20)\d\d)\)\Z")
GENERICAS = {"series", "peliculas", "pelis", "movies", "tv", "tv shows", "shows", "anime", "peliculas anime", "downloads", "descargas"}
SQL = """select 'P' t, p.ProviderValue i, b.Name n, b.OriginalTitle o, b.ProductionYear a, null s, null e, b.Path r
from BaseItems b left join BaseItemProviders p on p.ItemId=b.Id and p.ProviderId='Imdb'
where b.Type like '%.Movies.Movie' and not b.IsVirtualItem
union all select 'E', p.ProviderValue, s.Name, s.OriginalTitle, s.ProductionYear, e.ParentIndexNumber, e.IndexNumber, e.Path
from BaseItems e join BaseItems s on s.Id=e.SeriesId left join BaseItemProviders p on p.ItemId=s.Id and p.ProviderId='Imdb'
where e.Type like '%.TV.Episode' and not e.IsVirtualItem and e.IndexNumber is not null;"""


@dataclass
class Indice:
    pelis: set = field(default_factory=set)       # ids de IMDb
    pelis_n: dict = field(default_factory=dict)   # título normalizado → años (None: no lo dice)
    series: dict = field(default_factory=dict)    # id de IMDb → {(temporada, episodio)}
    series_n: dict = field(default_factory=dict)  # título normalizado → {(id de IMDb, año), None si no se sabe: {(temporada, episodio)}}

    def peli(self, nombre: str, anio: int | None) -> None:
        if nombre:
            self.pelis_n.setdefault(nombre, set()).add(anio)

    def episodio(self, nombre: str, ep: tuple[int, int], iid: str | None = None, anio: int | None = None) -> None:
        if nombre:
            self.series_n.setdefault(nombre, {}).setdefault((iid, anio), set()).add(ep)


def sin_fantasmas(filas: list[dict], todas: set[str], enteras: set[str]) -> list[dict]:
    """Jellyfin tarda en enterarse de que un archivo se ha borrado, y apunta también los que están a medio bajar. Lo suyo
    que caiga en la carpeta de descargas solo vale si el archivo está, y entero. Él la ve en otra ruta («/media/Series/…»):
    cuál, se sabe por los archivos que coinciden."""
    raices: Counter = Counter()
    for x in filas:
        partes = (x.get("r") or "").split("/")
        if i := next((i for i in range(1, len(partes)) if "/".join(partes[i:]) in todas), None):
            raices["/".join(partes[:i]) + "/"] += 1
    for raiz, n in raices.items():
        suyas = [x for x in filas if (x.get("r") or "").startswith(raiz)]
        if n * 2 >= len(suyas):  # si casi nada coincide, es casualidad
            fuera = {id(x) for x in suyas if x["r"][len(raiz):] not in enteras}
            filas = [x for x in filas if id(x) not in fuera]
    return filas


def de_jellyfin(ind: Indice, filas: list[dict]) -> None:
    for x in filas:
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
                ind.episodio(n, ep, x["i"], x["a"])


def de_archivos(ind: Indice, rutas: list[str], genericas: set[str] = frozenset()) -> None:
    for ruta in rutas:
        *carpetas, nombre = ruta.split("/")
        if MUESTRA.search(nombre):
            continue
        temporada = next((int(m[1]) for c in reversed(carpetas) if (m := TEMPORADA.match(c))), None)
        ep = episodio_de(nombre, temporada or 1)
        # «Título (2023)/…»: hay series distintas que se llaman igual. «Título S06 (2023)» no dice eso: es el de la temporada
        anios = {normal(c[:m.start() + 1]): int(m[1]) for c in carpetas if (m := CON_ANIO.search(c))}
        # El título puede estar en el archivo o en cualquiera de sus carpetas
        for n, anio in map(partir, [nombre, *(c for c in carpetas if not TEMPORADA.match(c))]):
            if n in GENERICAS or n in genericas:
                continue
            ind.episodio(n, ep, None, anios.get(n)) if ep else ind.peli(n, anio)


async def _nada() -> set[str]:
    return set()


class Biblioteca:
    """`a_medias()`: las rutas, dentro de la carpeta, de lo que qBittorrent aún no ha terminado: está en el disco, pero no
    se tiene."""
    def __init__(self, opts: dict, ssh, clock=time.time, a_medias=_nada):
        self.opts, self.ssh, self.clock, self.a_medias = opts, ssh, clock, a_medias
        self._jf, self._ar, self._hasta = Indice(), Indice(), 0.0
        self._todas: set[str] = set()
        self._enteras: set[str] = set()
        self.leida = False  # si se ha podido mirar la carpeta: si no, que no conste algo no quiere decir que falte
        self._turno = asyncio.Lock()

    async def _jellyfin(self, ind: Indice) -> None:
        if db := self.opts["jellyfin_db"].strip():
            uri = shlex.quote(f"file:{db}?mode=ro")
            filas = json.loads(await self.ssh.run(f"sqlite3 -json {uri} {shlex.quote(SQL)} 2>/dev/null", timeout=20) or "[]")
            de_jellyfin(ind, sin_fantasmas(filas, self._todas, self._enteras) if self.leida else filas)

    async def _archivos(self, ind: Indice) -> None:
        base = shlex.quote(self.opts["carpeta_host"].strip() or self.opts["carpeta_base"])
        exts = " -o ".join(f"-iname '*.{e}'" for e in ("mkv", "mp4", "avi", "m4v", "ts", "webm"))
        out = await self.ssh.run(f"[ -d {base} ] || echo {NO_ESTA}; find {base} -maxdepth 8 -type f -size +20M \\( {exts} \\) -printf '%P\\n' 2>/dev/null | head -n {MAX_ARCHIVOS}",
                                 timeout=30)
        if out.startswith(NO_ESTA):
            raise ValueError("la carpeta no existe")
        try:
            fuera = await self.a_medias()
        except DownloadsError:
            fuera = set()  # mejor creer que se tiene algo que bajarlo otra vez
        self._todas = set(out.splitlines())
        self._enteras = self._todas - fuera
        de_archivos(ind, sorted(self._enteras), {normal(self.opts[k]) for k in ("carpeta_peliculas", "carpeta_series", "carpeta_anime", "carpeta_anime_pelis")})

    async def indices(self) -> tuple[Indice, Indice]:
        """(lo que dice Jellyfin, lo que hay en la carpeta). Si un sitio falla, lo que se sepa por el otro."""
        async with self._turno:
            if self.clock() >= self._hasta:
                self._hasta = self.clock() + TTL  # antes de mirar: si algo cambia mientras tanto, se vuelve a mirar
                self._jf, self._ar, self.leida = Indice(), Indice(), True
                for f, ind in ((self._archivos, self._ar), (self._jellyfin, self._jf)):
                    try:
                        await f(ind)
                    except (SSHError, DownloadsError, ValueError, KeyError, TypeError) as e:
                        log.info("biblioteca: %s", type(e).__name__)
                        self.leida = self.leida and ind is not self._ar
            return self._jf, self._ar

    def olvidar(self) -> None:
        """Ha cambiado lo que hay: la próxima vez se vuelve a mirar."""
        self._hasta = 0.0

    @staticmethod
    def _otra(t: dict, iid: str | None, anio: int | None) -> bool:
        """Una serie que se llama como `t`, ¿es otra? Por el año: Jellyfin a veces se equivoca de identificador."""
        return iid != t["id"] and bool(anio and t.get("anio")) and abs(anio - t["anio"]) > 1

    async def hay_otra(self, t: dict) -> bool:
        """¿Se tiene otra serie distinta con el mismo nombre, y de esta nada?"""
        jf, _ = await self.indices()
        return t["id"] not in jf.series and any(iid and self._otra(t, iid, a) for iid, a in jf.series_n.get(normal(t["titulo"]), ()))

    async def de(self, t: dict, aparte: bool = False) -> bool | set[tuple[int, int]]:
        """De una película, si está. De una serie, qué episodios: {(temporada, episodio)}. `aparte`: otra se llama igual y es
        la dueña de la carpeta sin año."""
        (jf, ar), n = await self.indices(), normal(t["titulo"])
        if t["tipo"] == "series":
            return set().union(jf.series.get(t["id"], ()), *(eps for (iid, a), eps in jf.series_n.get(n, {}).items() if not self._otra(t, iid, a)),
                               *(eps for (_, a), eps in ar.series_n.get(n, {}).items() if not self._otra(t, None, a) and (a or not aparte)))

        def por_nombre(ind):
            return any(a is None or not t.get("anio") or abs(a - t["anio"]) <= 1 for a in ind.pelis_n.get(n, ()))
        return t["id"] in jf.pelis or por_nombre(jf) or por_nombre(ar)
