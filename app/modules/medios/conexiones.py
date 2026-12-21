"""Las cuentas de TMDB y OpenSubtitles (Ajustes → Conexiones). Se importa siempre: lo demás, dentro de cada función."""
from ...module import Connection, ConnectionFailed, field


async def _tmdb(v: dict, http) -> None:
    from .tmdb import Tmdb, TmdbError
    try:
        await Tmdb(http, v["key"]).original("movie", "tt0063350")
    except TmdbError as e:
        raise ConnectionFailed(str(e)) from None


async def _opensubtitles(v: dict, http) -> None:
    from .opensubtitles import OpenSubtitles, SubsError
    try:
        await OpenSubtitles(http, v["key"], v.get("user") or "", v.get("pass") or "").comprobar()
    except SubsError as e:
        raise ConnectionFailed(str(e)) from None


CONNECTIONS = {
    "tmdb": Connection(
        "T", "TMDB", "El idioma original de cada título, para elegir entre doblaje y VO + subs.",
        [field("key", "API key", "secret", "Gratis en themoviedb.org → Ajustes → API. Vale la clave o el token de lectura")],
        _tmdb, None, ("key",)),
    "opensubtitles": Connection(
        "CC", "OpenSubtitles", "Subtítulos en español para lo que no los traiga.",
        [field("key", "API key", "secret", "Gratis en opensubtitles.com/consumers"),
         field("user", "Usuario", "secret", "Opcional: con tu cuenta se pueden bajar más al día"),
         field("pass", "Contraseña", "secret")],
        _opensubtitles, None, ("key",)),
}
