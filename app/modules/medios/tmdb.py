"""TMDB: en qué idioma se rodó un título y si es anime. Solo se le pregunta eso (/find con el identificador de IMDb)."""
import time

import httpx

BASE = "https://api.themoviedb.org/3"
ANIMACION = 16        # el mismo género en películas y en series
TTL = 7 * 86400       # el idioma original no cambia
IGUALES = {"cn": "zh", "nb": "no"}  # TMDB distingue el cantonés con un código propio


class TmdbError(Exception):
    """Nunca lleva la URL: con una clave v3, la clave va en ella."""


class Tmdb:
    def __init__(self, http: httpx.AsyncClient, clave: str, clock=time.time):
        self.http, self.clave, self.clock = http, (clave or "").strip(), clock
        self._cache: dict[str, tuple[float, dict | None]] = {}

    async def original(self, tipo: str, iid: str) -> dict | None:
        """{"idioma": "ja", "anime": True}, o None si TMDB no conoce el título."""
        hit = self._cache.get(iid)
        if hit and self.clock() - hit[0] < TTL:
            return hit[1]
        params, headers = {"external_source": "imdb_id"}, {}
        if len(self.clave) > 40:  # el «token de acceso de lectura»; la «clave de API» son 32 caracteres
            headers["Authorization"] = f"Bearer {self.clave}"
        else:
            params["api_key"] = self.clave
        try:
            r = await self.http.get(f"{BASE}/find/{iid}", params=params, headers=headers, timeout=5)
            d = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as e:
            raise TmdbError(f"TMDB no responde ({type(e).__name__})") from None
        except ValueError:
            raise TmdbError("TMDB ha contestado algo que no se entiende") from None
        if r.status_code == 401:
            raise TmdbError("TMDB no acepta la clave")
        if not isinstance(d, dict):
            raise TmdbError(f"TMDB: HTTP {r.status_code}")
        # Una miniserie puede estar en un sitio en IMDb y en otro en TMDB: primero donde toca, luego el otro
        listas = ("movie_results", "tv_results") if tipo == "movie" else ("tv_results", "movie_results")
        x = next((x for k in listas for x in d.get(k) or [] if isinstance(x, dict) and x.get("original_language")), None)
        info = None
        if x:
            lang = str(x["original_language"]).lower()
            lang = IGUALES.get(lang, lang)
            info = {"idioma": lang, "anime": lang == "ja" and ANIMACION in (x.get("genre_ids") or [])}
        if len(self._cache) > 500:
            self._cache.clear()
        self._cache[iid] = (self.clock(), info)
        return info
