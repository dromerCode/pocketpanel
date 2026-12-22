"""Las cuentas de qBittorrent, Sonarr y Radarr (Ajustes → Conexiones). Se importa siempre: lo demás, dentro de cada función."""
import re

from ...module import Connection, ConnectionFailed, field


async def _qbittorrent(v: dict, http) -> None:
    from .downloads import DownloadsError, QBit
    try:
        await QBit(v["url"], v.get("user") or "", v.get("pass") or "", http=http).torrents()
    except DownloadsError as e:
        raise ConnectionFailed(str(e)) from None


def _arr(kind: str):
    async def check(v: dict, http) -> None:
        from .downloads import Arr, DownloadsError
        try:
            await Arr(kind, v["url"], v.get("key") or "", http=http).health()
        except DownloadsError as e:
            raise ConnectionFailed(str(e)) from None
    return check


KEY_RE = re.compile(r"<ApiKey>([0-9A-Za-z]{20,64})</ApiKey>")


async def _find_qbittorrent(env) -> dict:
    c = await env.find("qbittorrent")
    return {"url": {"value": url, "why": c.where(8080)}} if c and (url := c.url(8080)) else {}


def _find_arr(kind: str, port: int):
    async def suggest(env) -> dict:
        c = await env.find(kind)
        if not c or not (url := c.url(port)):
            return {}
        out = {"url": {"value": url, "why": c.where(port)}}
        if (conf := c.mounts.get("/config")) and (m := KEY_RE.search(await env.read(f"{conf}/config.xml"))):
            out["key"] = {"value": m[1], "why": f"de {conf}/config.xml"}
        return out
    return suggest


CONNECTIONS = {
    "qbittorrent": Connection(
        "↓", "qBittorrent", "Ver las descargas, pausarlas y añadir otras.",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:8080"),
         field("user", "Usuario", "secret"), field("pass", "Contraseña", "secret"),
         field("web", "Dirección para abrirlo en el navegador",
               help="Vacío: la misma, con el nombre por el que entras al panel si está en este servidor")],
        _qbittorrent, _find_qbittorrent),
    "sonarr": Connection(
        "S", "Sonarr", "La cola de series y los próximos estrenos.",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:8989"),
         field("key", "API key", "secret", "Sonarr → Settings → General")],
        _arr("sonarr"), _find_arr("sonarr", 8989), ("url", "key")),
    "radarr": Connection(
        "R", "Radarr", "La cola de películas y los próximos estrenos.",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:7878"),
         field("key", "API key", "secret", "Radarr → Settings → General")],
        _arr("radarr"), _find_arr("radarr", 7878), ("url", "key")),
}
