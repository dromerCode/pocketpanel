import httpx

from .cinemeta import Cinemeta, CinemetaError
from .tmdb import Tmdb, TmdbError


async def http_checks(v: dict, http: httpx.AsyncClient) -> list[dict]:
    try:
        ok, detail = bool(await Cinemeta(http).buscar("movie", "nosferatu")), ""
    except CinemetaError as e:
        ok, detail = False, str(e)
    base = str(v.get("carpeta_base") or "")
    out = [{"label": "Cinemeta (el catálogo de títulos) responde", "ok": ok, "level": "error", "detail": detail},
           {"label": "La carpeta de descargas es una ruta absoluta", "ok": base.startswith("/"), "level": "error",
            "detail": "" if base.startswith("/") else "la que ve qBittorrent, p. ej. /downloads"}]
    if v.get("tmdb_key"):
        try:
            await Tmdb(http, v["tmdb_key"]).original("movie", "tt0063350")
            ok, detail = True, ""
        except TmdbError as e:
            ok, detail = False, str(e)
        out.append({"label": "TMDB responde y la clave es correcta", "ok": ok, "level": "warn", "detail": detail})
    return out
