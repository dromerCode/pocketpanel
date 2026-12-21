"""Cinemeta, el catálogo público de Stremio: buscar títulos y saber qué temporadas y episodios tiene una serie."""
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

BASE = "https://v3-cinemeta.strem.io"
IMDB_RE = re.compile(r"^tt\d{7,10}\Z")
TIPOS = ("movie", "series")
MAX = 5
MAX_POPULARES = 18
TTL = 3600


class CinemetaError(Exception):
    pass


def anio(v) -> int | None:
    """«2010–2011» → 2010."""
    m = re.search(r"\b(1[89]|20)\d\d\b", str(v or ""))
    return int(m[0]) if m else None


def _futuro(fecha, ahora: datetime) -> bool:
    try:
        return datetime.fromisoformat(str(fecha).replace("Z", "+00:00")) > ahora
    except ValueError:
        return False  # sin fecha no se puede decir que no se haya emitido


class Cinemeta:
    def __init__(self, http: httpx.AsyncClient, clock=time.time):
        self.http, self.clock = http, clock
        self._cache: dict[str, tuple[float, dict]] = {}
        self.vistos: dict[str, dict] = {}  # los títulos que se han enseñado, para saber de qué se habla con solo su id

    async def _get(self, path: str) -> dict:
        hit = self._cache.get(path)
        if hit and self.clock() - hit[0] < TTL:
            return hit[1]
        try:
            r = await self.http.get(f"{BASE}{path}", timeout=10, follow_redirects=True)
            d = r.json() if r.status_code == 200 else None
        except httpx.HTTPError as e:
            raise CinemetaError(f"Cinemeta no responde ({type(e).__name__})") from e
        except ValueError as e:
            raise CinemetaError("Cinemeta ha contestado algo que no se entiende") from e
        if not isinstance(d, dict):
            raise CinemetaError(f"Cinemeta: HTTP {r.status_code}")
        if len(self._cache) > 200:
            self._cache.clear()
        self._cache[path] = (self.clock(), d)
        return d

    async def buscar(self, tipo: str, q: str) -> list[dict]:
        d = await self._get(f"/catalog/{tipo}/top/search={quote(q, safe='')}.json")
        return self._titulos(d, tipo)[:MAX]

    async def populares(self, tipo: str) -> list[dict]:
        return self._titulos(await self._get(f"/catalog/{tipo}/top.json"), tipo)[:MAX_POPULARES]

    def _titulos(self, d: dict, tipo: str) -> list[dict]:
        out = []
        for m in d.get("metas") or []:
            iid = m.get("imdb_id") or m.get("id") or ""
            if IMDB_RE.match(iid) and m.get("name"):
                out.append({"id": iid, "tipo": tipo, "titulo": m["name"], "anio": anio(m.get("releaseInfo")),
                            "poster": m.get("poster")})
        if len(self.vistos) > 2000:
            self.vistos.clear()
        self.vistos.update((t["id"], t) for t in out)
        return out

    async def titulo(self, tipo: str, iid: str) -> dict:
        m = (await self._get(f"/meta/{tipo}/{iid}.json")).get("meta")
        if not isinstance(m, dict) or not m.get("name"):
            raise CinemetaError("Cinemeta no conoce ese título")
        out = {"id": iid, "tipo": tipo, "titulo": m["name"], "anio": anio(m.get("year") or m.get("releaseInfo")),
               "poster": m.get("poster"), "generos": m.get("genres") or m.get("genre") or [], "pais": m.get("country"),
               "estado": m.get("status") if m.get("status") in ("Continuing", "Ended") else None}  # el de una serie
        if tipo == "series":
            ahora = datetime.fromtimestamp(self.clock(), timezone.utc)
            temps: dict[int, dict[int, dict]] = {}
            for v in m.get("videos") or []:
                s, e = v.get("season"), v.get("episode") or v.get("number")
                if isinstance(s, int) and isinstance(e, int) and s >= 0 and e > 0:
                    fecha = v.get("released") or v.get("firstAired")
                    temps.setdefault(s, {})[e] = {"episodio": e, "titulo": v.get("name") or v.get("title") or "",
                                                  "fecha": fecha, "emitido": not _futuro(fecha, ahora)}
            # La 0 son los especiales: al final
            out["temporadas"] = [{"temporada": s, "episodios": [temps[s][e] for e in sorted(temps[s])]}
                                 for s in sorted(temps, key=lambda s: (s == 0, s))]
        self.vistos[iid] = out
        return out
