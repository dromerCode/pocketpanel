"""Conexiones: las cuentas de otros programas que usa el panel (qBittorrent, Sonarr, Nginx Proxy Manager…), cada una puesta una
sola vez en Ajustes → Conexiones y al alcance de cualquier parte o módulo: `ctx.cfg.conn("qbittorrent")`.

Lo que no es secreto va en config.yml (`connections:`) y lo secreto en data/secrets.json, en una sección con el nombre de
la conexión; nunca sale por la API. Añadir una es añadir una entrada a CONNECTIONS. Las rutas (solo con el PIN: una clave
de API que pudiera cambiar una dirección se llevaría la contraseña guardada) están al final."""
import re
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from . import auth
from .core import json_body
from .module import field
from .npm import DEFAULT_API, NPMError
from .secrets import load_secrets, save_secrets


class ConnectionFailed(Exception):
    """Por qué no conecta, para enseñárselo al usuario (sin claves)."""


@dataclass(frozen=True)
class Connection:
    icon: str
    title: str
    desc: str
    used_by: str
    fields: list
    check: object             # async (valores, http): no devuelve nada; ConnectionFailed si no conecta
    suggest: object = None    # async (env) -> {campo: {"value", "why"}}, ver app/suggest.py
    needs: tuple = ("url",)   # sin esto está sin conectar
    optional: bool = False    # funciona sin poner nada (ntfy.sh)

    def secret_keys(self) -> set:
        return {f["key"] for f in self.fields if f["type"] == "secret"}

    def defaults(self) -> dict:
        return {f["key"]: f["default"] for f in self.fields if f["type"] != "secret"}


async def _qbittorrent(v: dict, http) -> None:
    from .base.downloads.downloads import DownloadsError, QBit
    try:
        await QBit(v["url"], v.get("user") or "", v.get("pass") or "", http=http).torrents()
    except DownloadsError as e:
        raise ConnectionFailed(str(e)) from None


def _arr(kind: str):
    async def check(v: dict, http) -> None:
        from .base.downloads.downloads import Arr, DownloadsError
        try:
            await Arr(kind, v["url"], v.get("key") or "", http=http).health()
        except DownloadsError as e:
            raise ConnectionFailed(str(e)) from None
    return check


async def _ntfy(v: dict, http) -> None:
    server = v["server"].strip().rstrip("/")
    try:
        r = await http.get(f"{server}/v1/health")
        if r.status_code != 200 or r.json().get("healthy") is not True:
            raise ConnectionFailed(f"{server} respondió {r.status_code}")
        if v.get("token"):
            r = await http.get(f"{server}/v1/account", headers={"Authorization": f"Bearer {v['token']}"})
            if r.status_code != 200:
                raise ConnectionFailed(f"no acepta el token (respondió {r.status_code})")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError) as e:
        raise ConnectionFailed(f"{server} no responde como ntfy ({type(e).__name__})") from None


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


async def _find_npm(env) -> dict:
    c = await env.find("nginx-proxy-manager")
    return {"api": {"value": url, "why": c.where(81)}} if c and (url := c.url(81)) else {}


async def _tmdb(v: dict, http) -> None:
    from .modules.medios.tmdb import Tmdb, TmdbError
    try:
        await Tmdb(http, v["key"]).original("movie", "tt0063350")
    except TmdbError as e:
        raise ConnectionFailed(str(e)) from None


async def _opensubtitles(v: dict, http) -> None:
    from .modules.medios.opensubtitles import OpenSubtitles, SubsError
    try:
        await OpenSubtitles(http, v["key"], v.get("user") or "", v.get("pass") or "").comprobar()
    except SubsError as e:
        raise ConnectionFailed(str(e)) from None


async def _telegram(v: dict, http) -> None:
    from .telegram import Telegram, TelegramError
    t = Telegram(v["token"], v["chat"], http)
    try:
        await t.call("getMe")
    except TelegramError as e:
        raise ConnectionFailed("no acepta el token: ¿está bien copiado?" if e.codigo in (401, 404) else str(e)) from None
    try:
        await t.call("getChat", json={"chat_id": t.chat})
    except TelegramError:
        raise ConnectionFailed("el token va, pero no encuentra ese chat: escríbele algo al bot y revisa el ID") from None


CONNECTIONS = {
    "qbittorrent": Connection(
        "↓", "qBittorrent", "Ver las descargas, pausarlas y añadir otras.", "Descargas e Indexador",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:8080"),
         field("user", "Usuario", "secret"), field("pass", "Contraseña", "secret"),
         field("web", "Dirección para abrirlo en el navegador",
               help="Vacío: la misma, con el nombre por el que entras al panel si está en este servidor")],
        _qbittorrent, _find_qbittorrent),
    "sonarr": Connection(
        "S", "Sonarr", "La cola de series y los próximos estrenos.", "Descargas",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:8989"),
         field("key", "API key", "secret", "Sonarr → Settings → General")],
        _arr("sonarr"), _find_arr("sonarr", 8989), ("url", "key")),
    "radarr": Connection(
        "R", "Radarr", "La cola de películas y los próximos estrenos.", "Descargas",
        [field("url", "Dirección", help="p. ej. http://127.0.0.1:7878"),
         field("key", "API key", "secret", "Radarr → Settings → General")],
        _arr("radarr"), _find_arr("radarr", 7878), ("url", "key")),
    "npm": Connection(
        "⇄", "Nginx Proxy Manager", "Crear y cambiar direcciones públicas con HTTPS.", "Archivos (compartir) y Clientes",
        [field("api", "Dirección", default=DEFAULT_API, help="La de su página de administración"),
         field("email", "Correo"), field("pass", "Contraseña", "secret")],
        None, _find_npm, ("email", "pass")),  # su cuenta la lleva app/npm.py
    "tmdb": Connection(
        "T", "TMDB", "El idioma original de cada título, para elegir entre doblaje y VO + subs.", "Indexador",
        [field("key", "API key", "secret", "Gratis en themoviedb.org → Ajustes → API. Vale la clave o el token de lectura")],
        _tmdb, None, ("key",)),
    "opensubtitles": Connection(
        "CC", "OpenSubtitles", "Subtítulos en español para lo que no los traiga.", "Indexador",
        [field("key", "API key", "secret", "Gratis en opensubtitles.com/consumers"),
         field("user", "Usuario", "secret", "Opcional: con tu cuenta se pueden bajar más al día"),
         field("pass", "Contraseña", "secret")],
        _opensubtitles, None, ("key",)),
    "telegram": Connection(
        "✈", "Telegram", "Tu bot: manda los avisos y contesta a lo que le escribas. Cada módulo tiene su interruptor.", "Bolsa e Indexador",
        [field("token", "Token del bot", "secret", "El que te da @BotFather. Que no lo esté usando otro programa"),
         field("chat", "Tu ID de Telegram", help="Un número; @userinfobot te lo dice. Antes, escríbele algo a tu bot")],
        _telegram, None, ("token", "chat")),
    "ntfy": Connection(
        "✉", "ntfy", "Solo si usas tu propio servidor o temas protegidos: con ntfy.sh no hace falta nada.", "ntfy",
        [field("server", "Servidor", default="https://ntfy.sh"),
         field("token", "Token de acceso", "secret", "Solo si tus temas están protegidos (tk_…)")],
        _ntfy, None, ("server",), optional=True),
}


def parse(raw) -> dict:
    """La sección `connections` de config.yml con sus valores por defecto. ValueError si algo no vale."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("connections: tiene que ser un diccionario")
    for name in raw:
        if name not in CONNECTIONS:
            raise ValueError(f"connections.{name}: conexión desconocida")
    out = {}
    for name, c in CONNECTIONS.items():
        given = {} if raw.get(name) is None else raw[name]
        if not isinstance(given, dict):
            raise ValueError(f"connections.{name}: tiene que ser un diccionario")
        out[name] = c.defaults()
        for k, v in given.items():
            if k not in out[name]:
                raise ValueError(f"connections.{name}.{k}: opción desconocida")
            if not isinstance(v, str):
                raise ValueError(f"connections.{name}.{k}: tiene que ser un texto")
            out[name][k] = v.strip() or out[name][k]
    return out


URLS = ("url", "server", "api", "web")


def _clean(name: str, given) -> dict:
    """Lo que llega del formulario: solo sus campos, en texto; a una dirección sin http:// se le pone."""
    if not isinstance(given, dict):
        raise HTTPException(400, "values no válido")
    keys = {f["key"] for f in CONNECTIONS[name].fields}
    out = {}
    for k, v in given.items():
        if k not in keys or not isinstance(v, str | None) or len(v or "") > 1000:
            raise HTTPException(400, f"{k}: no válido")
        out[k] = (v or "") if k == "pass" else (v or "").strip()
        if k in URLS and out[k] and "://" not in out[k]:
            out[k] = f"http://{out[k]}"
        if k in URLS and out[k] and not re.match(r"https?://[^/\s]+\S*\Z", out[k]):
            raise HTTPException(400, "la dirección tiene que ser como http://127.0.0.1:8080")
    return out


def setup(ctx, save) -> APIRouter:
    """`save(connections={nombre: valores}, before=fn)` valida, escribe config.yml y reinicia (app/main.py)."""
    cfg = ctx.cfg
    r = APIRouter(prefix="/api/connections", dependencies=[Depends(auth.require_session)])

    def known(name: str) -> Connection:
        if name not in CONNECTIONS:
            raise HTTPException(404, "conexión desconocida")
        return CONNECTIONS[name]

    async def current(name: str) -> dict:
        """Lo guardado, con lo secreto: solo para probarla."""
        if name == "npm":
            s = await ctx.npm.get() or {}
            return {"api": s.get("api") or DEFAULT_API, "email": s.get("email") or "", "pass": s.get("password") or ""}
        return cfg.conn(name)

    async def view(name: str) -> dict:
        c, v = CONNECTIONS[name], await current(name)
        return {"name": name, "icon": c.icon, "title": c.title, "desc": c.desc, "used_by": c.used_by, "fields": c.fields,
                "optional": c.optional, "connected": all(v.get(k) for k in c.needs),
                "values": {f["key"]: {"set": bool(v.get(f["key"]))} if f["type"] == "secret" else v[f["key"]]
                           for f in c.fields}}

    async def given(name: str, request: Request) -> dict:
        return _clean(name, (await json_body(request)).get("values") or {})

    @r.get("")
    async def listing():
        return [await view(n) for n in CONNECTIONS]

    @r.get("/{name}/suggest")
    async def suggest(name: str):
        from .suggest import run_suggest
        c = known(name)
        return await run_suggest(name, c.suggest, ctx.ssh, ctx.docker) if c.suggest else {}

    @r.post("/{name}/check")
    async def check(name: str, request: Request):
        """Prueba con lo que hay escrito y, en lo secreto que se deje vacío, con lo guardado."""
        c, v = known(name), await current(name)
        new = await given(name, request)
        v.update({k: x for k, x in new.items() if x or k not in c.secret_keys()})
        if not all(v.get(k) for k in c.needs):
            return {"ok": False, "detail": "faltan datos"}
        try:
            if name == "npm":
                await ctx.npm.make(v["api"]).login(v["email"], v["pass"])
            else:
                async with httpx.AsyncClient(timeout=8) as http:
                    await c.check(v, http)
        except (ConnectionFailed, NPMError) as e:
            return {"ok": False, "detail": str(e)}
        return {"ok": True, "detail": ""}

    @r.put("/{name}")
    async def put(name: str, request: Request):
        c, new = known(name), await given(name, request)
        if name == "npm":  # se comprueba al guardarla y vale al momento, sin reiniciar
            v = {**await current(name), **{k: x for k, x in new.items() if x}}
            try:
                return {"restart": False, "warnings": await ctx.npm.save(v["email"], v["pass"], v["api"])}
            except NPMError as e:
                raise HTTPException(400, str(e))
        secret = {k: new.pop(k) for k in list(new) if k in c.secret_keys()}
        return save(connections={name: new}, before=lambda: save_secrets(cfg.data_dir, name, secret) if secret else None)

    @r.delete("/{name}")
    async def forget(name: str):
        """Desconectar: se olvidan la dirección y las claves."""
        c = known(name)
        if name == "npm":
            save_secrets(cfg.data_dir, "npm", {}, clear=("email", "password", "api"))
            back = await ctx.npm.get()  # un módulo puede tener su propia copia (Clientes, la de sus scripts)
            return {"restart": False, "warnings": ["Clientes guarda su propia copia de la cuenta y el panel la sigue usando"]
                    if back else []}
        return save(connections={name: c.defaults()},
                    before=lambda: save_secrets(cfg.data_dir, name, {}, clear=c.secret_keys()))

    return r


def stored(data_dir: str, name: str) -> dict:
    s = load_secrets(data_dir).get(name)
    return {k: v for k, v in s.items() if k in CONNECTIONS[name].secret_keys()} if isinstance(s, dict) else {}
