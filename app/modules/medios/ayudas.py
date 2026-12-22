"""Dos servicios públicos, sin clave, que ayudan con los subtítulos. Vienen apagados; se encienden en Proveedores.

- OpenSubtitles (el addon de Stremio, opensubtitles-v3.strem.io): qué subtítulos hay de un título, y bajarlos.
- nekoBT (nekobt.to): qué audio y qué subtítulos lleva de verdad cada torrent de anime, para saberlo antes de bajarlo."""
import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .opensubtitles import MAX_BYTES, SubsError, a_texto, elegir

UA = "pocketpanel-medios"
TTL = 3600
AYUDAS = [
    {"id": "opensubtitles", "nombre": "OpenSubtitles",
     "notas": "Dice si hay subtítulos en español y los añade al terminar la descarga. Sin clave ni cuenta."},
    {"id": "nekobt", "nombre": "nekoBT (anime)",
     "notas": "Confirma qué subtítulos trae cada torrent de anime antes de bajarlo."},
]


class Ayudas:
    """Cuáles están encendidas: data/medios/ayudas.json."""
    def __init__(self, data_dir: str):
        self.path = Path(data_dir) / "medios" / "ayudas.json"
        try:
            d = json.loads(self.path.read_text())
            self.on = {a["id"] for a in AYUDAS if d.get(a["id"]) is True}
        except (OSError, ValueError, AttributeError):
            self.on = set()

    def poner(self, aid: str, activa: bool) -> None:
        (self.on.add if activa else self.on.discard)(aid)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({a["id"]: a["id"] in self.on for a in AYUDAS}))
        os.replace(tmp, self.path)


class SubsStremio:
    BASE = "https://opensubtitles-v3.strem.io"
    LENGUAS = {"spa": "es", "spn": "sp", "spl": "ea"}  # sin decir de dónde, de España, de América

    def __init__(self, http: httpx.AsyncClient, clock=time.time):
        self.http, self.clock = http, clock
        self._cache: dict[str, tuple[float, list]] = {}
        self._urls: dict[int, str] = {}

    async def _lista(self, iid: str, temporada: int | None, episodio: int | None) -> list[dict]:
        ruta = f"movie/{iid}" if episodio is None else f"series/{iid}:{temporada}:{episodio}"
        hit = self._cache.get(ruta)
        if hit and self.clock() < hit[0]:
            return hit[1]
        try:
            r = await self.http.get(f"{self.BASE}/subtitles/{ruta}.json", headers={"User-Agent": UA}, timeout=15, follow_redirects=True)
            d = r.json() if r.status_code == 200 else None
        except httpx.HTTPError as e:
            raise SubsError(f"OpenSubtitles no responde ({type(e).__name__})", self.clock() + 3600) from None
        except ValueError:
            d = None
        if not isinstance(d, dict) or not isinstance(d.get("subtitles"), list):
            raise SubsError(f"OpenSubtitles: HTTP {r.status_code}", self.clock() + 3600)
        out = []
        for s in d["subtitles"]:
            if not isinstance(s, dict) or s.get("lang") not in self.LENGUAS or not str(s.get("id")).isdigit():
                continue
            u = urlsplit(str(s.get("url")))
            if u.scheme != "https" or not (u.hostname or "").endswith(".strem.io"):
                continue
            self._urls[int(s["id"])] = s["url"]
            out.append({"attributes": {"language": self.LENGUAS[s["lang"]], "files": [{"file_id": int(s["id"])}],
                                       "release": s.get("movieReleaseName") or s.get("subtitleFileName")}})
        if len(self._cache) > 500:
            self._cache.clear()
        self._cache[ruta] = (self.clock() + TTL, out)
        return out

    async def buscar(self, iid, temporada, episodio, release, hash_=None) -> dict | None:
        return elegir(await self._lista(iid, temporada, episodio), release)

    async def bajar(self, file_id: int) -> str:
        try:
            r = await self.http.get(self._urls[file_id], headers={"User-Agent": UA}, timeout=30)
        except (KeyError, httpx.HTTPError) as e:
            raise SubsError(f"no se han podido bajar los subtítulos ({type(e).__name__})") from None
        t = a_texto(r.content) if r.status_code == 200 and len(r.content) <= MAX_BYTES else ""
        if "-->" not in t:
            raise SubsError("lo que ha dado OpenSubtitles no son subtítulos")
        return t


class Subtitulos:
    """Donde se buscan subtítulos: OpenSubtitles con la clave del usuario, que los elige mejor, y si no, sin ella."""
    def __init__(self, oss, stremio: SubsStremio, ayudas: Ayudas):
        self.oss, self.stremio, self.ayudas = oss, stremio, ayudas

    @property
    def clave(self) -> bool:
        """¿Hay dónde buscar?"""
        return bool(self.oss.clave) or "opensubtitles" in self.ayudas.on

    async def buscar(self, *a) -> dict | None:
        fallo = None
        for f in [f for f, on in ((self.oss, self.oss.clave), (self.stremio, "opensubtitles" in self.ayudas.on)) if on]:
            try:
                if s := await f.buscar(*a):
                    return {**s, "file_id": (f, s["file_id"])}
            except SubsError as e:
                fallo = fallo or e
        if fallo:
            raise fallo
        return None

    async def bajar(self, file_id: tuple) -> str:
        return await file_id[0].bajar(file_id[1])

    async def cuantos(self, iid: str, temporada: int | None, episodios: list) -> int:
        """En cuántos de esos episodios hay subtítulos en español ([None]: la película)."""
        turno = asyncio.Semaphore(4)

        async def uno(e):
            async with turno:
                return bool(await self.buscar(iid, temporada, e, ""))
        return sum(await asyncio.gather(*(uno(e) for e in episodios)))


def _codigos(v) -> list[str]:
    """«ja,es-419,pt-br» → ["ja", "lat", "pt"]."""
    ks = [k.strip().lower() for k in str(v or "").split(",")]
    return list(dict.fromkeys("lat" if k == "es-419" else k.split("-")[0] for k in ks if k))


class NekoBT:
    URL = "https://nekobt.to/api/v1/torrents/search"
    PAGINAS = 3  # de 100

    def __init__(self, http: httpx.AsyncClient, clock=time.time):
        self.http, self.clock = http, clock
        self._cache: dict[str, tuple[float, dict]] = {}

    async def de(self, titulo: str) -> dict[str, dict]:
        """{hash: {"audio": [...], "subs": [...]}} de lo que tiene de ese título. Si falla, {}: no es imprescindible."""
        hit = self._cache.get(titulo)
        if hit and self.clock() < hit[0]:
            return hit[1]
        out: dict[str, dict] = {}
        ttl = TTL
        try:
            for i in range(self.PAGINAS):
                r = await self.http.get(self.URL, params={"query": titulo, "limit": 100, "offset": i * 100},
                                        headers={"User-Agent": UA}, timeout=6)
                d = r.json()["data"]
                for x in d["results"]:
                    subs = _codigos(f"{x.get('sub_lang') or ''},{x.get('fsub_lang') or ''}")
                    out[str(x["infohash"]).lower()] = {"audio": _codigos(x.get("audio_lang")),
                                                       "subs": list(dict.fromkeys("es" if k == "lat" else k for k in subs))}
                if not d.get("more"):
                    break
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            ttl = 300
        if len(self._cache) > 200:
            self._cache.clear()
        self._cache[titulo] = (self.clock() + ttl, out)
        return out

    @staticmethod
    def aplicar(opciones: list[dict], sabido: dict[str, dict]) -> None:
        """Lo que consta manda sobre lo que se adivina por el nombre."""
        for o in opciones:
            if not (x := sabido.get(o["hash"])):
                continue
            if x["audio"]:
                o["idiomas"], o["consta"] = list(x["audio"]), True
            if x["subs"]:
                o["subs"], o["subs_por"] = list(x["subs"]), "nekoBT"
