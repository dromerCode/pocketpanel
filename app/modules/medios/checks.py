import shlex

import httpx

from ...requirements import PRELUDE, chk

from .cinemeta import Cinemeta, CinemetaError
from .opensubtitles import OpenSubtitles, SubsError
from .tmdb import Tmdb, TmdbError


def script(v: dict) -> tuple[str, dict]:
    if not v.get("subtitulos", True):
        return "", {}
    d = shlex.quote(str(v.get("carpeta_host") or v.get("carpeta_base") or "").strip())
    return (PRELUDE + chk("ffprobe", "warn", "command -v ffprobe || { echo instala ffmpeg; exit 1; }")
            + chk("carpeta", "warn", f"test -d {d} || {{ echo no existe en el servidor; exit 1; }}; "
                                     f"test -w {d} || {{ echo sin permiso para escribir; exit 1; }}"),
            {"ffprobe": "ffprobe instalado (para mirar los subtítulos)",
             "carpeta": "La carpeta de descargas existe en el servidor y se puede escribir"})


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
    if v.get("opensubtitles_key"):
        try:
            await OpenSubtitles(http, v["opensubtitles_key"], v.get("opensubtitles_user") or "",
                                v.get("opensubtitles_pass") or "").comprobar()
            ok, detail = True, ""
        except SubsError as e:
            ok, detail = False, str(e)
        out.append({"label": "OpenSubtitles responde y acepta la clave", "ok": ok, "level": "warn", "detail": detail})
    return out
