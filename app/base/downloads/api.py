import asyncio
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException

from ... import auth
from .downloads import Arr, DownloadsError, DownloadsWatcher, QBit

HASH_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")


async def _safe(coro):
    try:
        return await coro, None
    except DownloadsError as e:
        return None, str(e)


def web_de(q: dict) -> str | None:
    """Su página, para abrirla desde el navegador. «127.0.0.1» es el servidor: ahí va el nombre con el que se entra al panel
    ({host}, lo pone la interfaz)."""
    if not q["url"]:
        return None
    try:
        u = urlsplit(q.get("web") or q["url"])
        host, port = u.hostname, u.port
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not host:
        return None
    if host in ("127.0.0.1", "localhost", "::1", "host.docker.internal"):
        host = "{host}"
    elif ":" in host:
        host = f"[{host}]"
    return f"{u.scheme}://{host}{f':{port}' if port else ''}{u.path or '/'}"


def setup(ctx) -> APIRouter:
    cfg, q = ctx.cfg, ctx.cfg.conn("qbittorrent")
    qbit = QBit(q["url"], q.get("user", ""), q.get("pass", "")) if q["url"] else None
    arrs = [Arr(k, c["url"], c.get("key", "")) for k in ("sonarr", "radarr") if (c := cfg.conn(k))["url"]]
    ctx.downloads_qbit = qbit
    watch = (qbit if cfg.notify_downloads else None, arrs if cfg.notify_arr else [])
    if any(watch):  # sin nada que vigilar no se pregunta a nadie
        ctx.hooks.append(DownloadsWatcher(*watch))
    ctx.info["downloads"] = {"qbit": bool(qbit), "arr": [a.kind for a in arrs], "web": web_de(q)}
    r = APIRouter(dependencies=[Depends(auth.require_auth)])

    @r.get("/api/downloads")
    async def downloads():
        out = {"qbit": None, "arr": []}
        if qbit:
            (ts, e1), (tr, e2) = await asyncio.gather(_safe(qbit.torrents()), _safe(qbit.transfer()))
            out["qbit"] = {"ok": not (e1 or e2), "error": e1 or e2, "torrents": ts or [], "transfer": tr}
        for a in arrs:
            (q, e1), (up, e2) = await asyncio.gather(_safe(a.queue()), _safe(a.upcoming()))
            out["arr"].append({"kind": a.kind, "ok": not (e1 or e2), "error": e1 or e2, "queue": q or [],
                               "upcoming": up or []})
        return out

    @r.get("/api/downloads/summary")
    async def summary():
        q = ctx.downloads_qbit
        if not q:
            return {"active": 0, "paused": 0, "dl": 0, "up": 0, "error": None, "now": None,
                    "can_pause": False, "can_resume": False}
        (ts, e1), (tr, e2) = await asyncio.gather(_safe(q.torrents()), _safe(q.transfer()))
        ts, tr = ts or [], tr or {"dl": 0, "up": 0}
        left = [t for t in ts if not t["done"]]
        # La que se enseña: la que baja y está más cerca de acabar (por velocidad iría saltando de una a otra)
        now = max(left, key=lambda t: (not t["paused"], t["dl"] > 0, t["progress"]), default=None)
        return {"active": sum(1 for t in left if not t["paused"]), "paused": sum(1 for t in left if t["paused"]), **tr,
                "error": e1 or e2, "now": now and {k: now[k] for k in ("name", "progress", "eta", "paused")},
                "can_pause": any(not t["paused"] for t in ts), "can_resume": any(t["paused"] for t in ts)}

    async def _toggle(hashes: str, verb: str):
        if verb not in ("pause", "resume"):
            raise HTTPException(404, "acción desconocida")
        if not ctx.downloads_qbit:
            raise HTTPException(404, "qBittorrent no está configurado")
        try:
            await ctx.downloads_qbit.set_paused(hashes, verb == "pause")
        except DownloadsError as e:
            raise HTTPException(503, str(e))
        return {"ok": True}

    @r.post("/api/downloads/torrents/{h}/{verb}")
    async def toggle_one(h: str, verb: str):
        if verb not in ("pause", "resume"):
            raise HTTPException(404, "acción desconocida")
        if not HASH_RE.match(h):
            raise HTTPException(400, "torrent no válido")
        return await _toggle(h, verb)

    @r.post("/api/downloads/{verb}")
    async def toggle_all(verb: str):
        return await _toggle("all", verb)

    return r
