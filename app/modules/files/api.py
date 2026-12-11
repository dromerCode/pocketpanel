from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ... import auth
from ...core import json_body
from .files import Files
from .fs import FilesError, NotFound, SftpFS
from .respond import SAFE, disposition, send_file
from .share import (UFW_ON, ShareError, Shares, ShareServer, check_public, firewall_hint, forward_target,
                    proxies_in_docker, public_app)


def setup(ctx) -> APIRouter:
    files = Files(SftpFS(ctx.ssh), ctx.cfg.mod("files").get("roots"))
    ctx.files = files
    ctx.busy_checks.append(files.busy)
    r = APIRouter(prefix="/api/files", dependencies=[Depends(auth.require_auth)])

    async def run(coro):
        try:
            return await coro
        except NotFound as e:
            raise HTTPException(404, str(e))
        except FilesError as e:
            raise HTTPException(400, str(e))

    @r.get("/roots")
    async def roots():
        return {"roots": await run(files.roots())}

    @r.get("/list")
    async def listing(path: str):
        return await run(files.listing(path))

    @r.get("/text")
    async def text(path: str):
        return await run(files.read_text(path))

    @r.put("/text")
    async def save_text(request: Request):
        b = await json_body(request)
        return await run(files.write_text(b.get("path"), b.get("content"), b.get("mtime")))

    @r.post("/new")
    async def new(request: Request):
        b = await json_body(request)
        return await run(files.new(b.get("path"), b.get("name"), bool(b.get("dir"))))

    @r.post("/rename")
    async def rename(request: Request):
        b = await json_body(request)
        return await run(files.rename(b.get("path"), b.get("name")))

    @r.post("/paste")
    async def paste(request: Request):
        b = await json_body(request)
        return await run(files.paste(b.get("sources"), b.get("dest"), bool(b.get("move"))))

    @r.post("/delete")
    async def delete(request: Request):
        return await run(files.delete((await json_body(request)).get("paths")))

    @r.get("/jobs/{jid}")
    async def job(jid: str):
        try:
            return files.job(jid)
        except NotFound as e:
            raise HTTPException(404, str(e))

    @r.put("/upload")
    async def upload(path: str, name: str, request: Request):
        return await run(files.upload(path, name, request.stream()))

    @r.get("/download")
    async def download(path: str, request: Request, inline: bool = False):
        p, st = await run(files.file(path))
        if st["dir"]:
            name, chunks = await run(files.tar(p))
            return StreamingResponse(chunks, media_type="application/x-tar",
                                     headers={**SAFE, "Content-Disposition": disposition("attachment", name)})
        return send_file(files.fs, p, st, request.headers.get("range", ""), inline)

    # --- enlaces para compartir (se sirven en otro puerto: share.py) ------------------------------------------
    shares = Shares(ctx.cfg.data_dir)
    server = ShareServer(public_app(files, shares, ctx.cfg.secret, ctx.tz), shares)
    ctx.lifecycle.append(server)

    async def share_state() -> dict:
        """Todo lo que enseña 🔗: ajustes, estado, la guía (proxy, cortafuegos, reenvío, comprobación) y los enlaces."""
        listen = shares.settings["listen"]
        try:  # lo de la guía nunca rompe la lista: sin SSH o sin Docker, sin esas pistas
            proxies = proxies_in_docker(await ctx.docker.containers())
        except Exception:  # noqa: BLE001
            proxies = []
        try:
            ufw = (await ctx.ssh.run(UFW_ON, timeout=5)).strip() == "on"
        except Exception:  # noqa: BLE001
            ufw = False
        gw = next((p["gateway"] for p in proxies if p.get("gateway")), "")
        return {"settings": shares.settings, "status": server.status(), "links": shares.list(), "check": shares.check,
                "guide": {"ufw": ufw, "proxies": proxies, "suggest_listen": f"{gw or '0.0.0.0'}:9301",
                          "forward": forward_target(listen, proxies) if listen else "",
                          "firewall": firewall_hint(ufw, proxies, listen)}}

    @r.get("/shares")
    async def list_shares():
        return await share_state()

    @r.post("/shares/check")
    async def share_check():
        try:
            await check_public(shares)
        except ShareError as e:
            raise HTTPException(400, str(e))
        return await share_state()

    @r.put("/shares/settings")
    async def share_settings(request: Request):
        try:
            restart = shares.set_settings(await json_body(request))
        except ShareError as e:
            raise HTTPException(400, str(e))
        if restart:
            await server.reload()
        return await share_state()

    @r.post("/shares")
    async def share(request: Request):
        b = await json_body(request)
        if not shares.settings["enabled"]:
            raise HTTPException(400, "compartir está apagado: enciéndelo en 🔗 (arriba)")
        p, st = await run(files.file(b.get("path")))
        try:
            return shares.create(p, st["dir"], b.get("expires"), b.get("password") or None)
        except ShareError as e:
            raise HTTPException(400, str(e))

    @r.delete("/shares/{token}")
    async def unshare(token: str):
        try:
            shares.remove(token)
        except KeyError:
            raise HTTPException(404, "ese enlace ya no existe")
        return {"ok": True}

    return r
