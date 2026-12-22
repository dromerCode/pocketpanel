import asyncio
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from ... import auth
from ...apikeys import panel_only, read_only
from ...core import json_body
from ...guard import parse_hosts
from ...npm import NPMError, domain_of, npm_hint
from .agent import AgentFiles
from .files import Files, inside
from .fs import FilesError, NotFound, SftpFS
from .respond import SAFE, disposition, send_file
from .share import (UFW_ON, ShareError, Shares, ShareServer, check_public, firewall_hint, forward_target,
                    probe_proxies, proxies_in_docker, public_app)


def setup(ctx) -> APIRouter:
    m = ctx.cfg.mod("files")
    files = Files(SftpFS(ctx.ssh), m.get("roots"))
    # Con una clave de API (un agente), solo su carpeta y sin nada oculto ni la del panel: agent.py
    agent_files = AgentFiles(SftpFS(ctx.ssh), m.get("agent_root"), ctx.cfg.host_dir)
    ctx.files = files
    ctx.busy_checks += [files.busy, agent_files.busy]
    ctx.key_notes["files"] = {"note": f"Solo su carpeta: {m.get('agent_root')} (Módulos → Archivos). Nada oculto."}
    r = APIRouter(prefix="/api/files", dependencies=[Depends(auth.require_auth)])

    def fx(request: Request) -> Files:
        """Los archivos de quien llama: los del panel con la cookie, los de su carpeta con una clave."""
        return agent_files if getattr(request.state, "api_key", None) else files

    async def run(coro):
        try:
            return await coro
        except NotFound as e:
            raise HTTPException(404, str(e))
        except FilesError as e:
            raise HTTPException(400, str(e))

    @r.get("/roots")
    async def roots(request: Request):
        return {"roots": await run(fx(request).roots())}

    @r.get("/list")
    async def listing(path: str, request: Request):
        return await run(fx(request).listing(path))

    @r.get("/text")
    async def text(path: str, request: Request):
        return await run(fx(request).read_text(path))

    @r.put("/text")
    async def save_text(request: Request):
        b = await json_body(request)
        return await run(fx(request).write_text(b.get("path"), b.get("content"), b.get("mtime")))

    @r.post("/new")
    async def new(request: Request):
        b = await json_body(request)
        return await run(fx(request).new(b.get("path"), b.get("name"), bool(b.get("dir"))))

    @r.post("/rename")
    async def rename(request: Request):
        b = await json_body(request)
        return await run(fx(request).rename(b.get("path"), b.get("name")))

    @r.post("/paste")
    async def paste(request: Request):
        b = await json_body(request)
        return await run(fx(request).paste(b.get("sources"), b.get("dest"), bool(b.get("move"))))

    @r.post("/delete")
    async def delete(request: Request):
        return await run(fx(request).delete((await json_body(request)).get("paths")))

    @r.get("/jobs/{jid}")
    async def job(jid: str, request: Request):
        try:
            return fx(request).job(jid)
        except NotFound as e:
            raise HTTPException(404, str(e))

    @r.put("/upload")
    async def upload(path: str, name: str, request: Request):
        return await run(fx(request).upload(path, name, request.stream()))

    @r.get("/download")
    async def download(path: str, request: Request, inline: bool = False):
        f = fx(request)
        p, st = await run(f.file(path))
        if st["dir"]:
            name, chunks = await run(f.tar(p))
            return StreamingResponse(chunks, media_type="application/x-tar",
                                     headers={**SAFE, "Content-Disposition": disposition("attachment", name)})
        return send_file(f.fs, p, st, request.headers.get("range", ""), inline)

    # --- enlaces para compartir (se sirven en otro puerto: share.py) ------------------------------------------
    shares = Shares(ctx.cfg.data_dir, reserved_ports=(ctx.cfg.panel_port,))
    server = ShareServer(public_app(files, shares, ctx.cfg.secret, ctx.tz), shares)
    ctx.lifecycle.append(server)

    async def containers() -> list:
        try:
            found = await asyncio.wait_for(ctx.docker.containers(), 4)
        except Exception:  # noqa: BLE001
            return []

        async def named(c):
            # Si la etiqueta de la imagen se movió (p. ej. se bajó una versión nueva), Docker da su ID y no su nombre:
            # el nombre de verdad está en la configuración del contenedor
            if c.get("State") == "running" and re.fullmatch(r"(sha256:)?[0-9a-f]{12,64}", c.get("Image") or ""):
                try:
                    info = await asyncio.wait_for(ctx.docker.inspect_container(c["Id"]), 3)
                    return {**c, "Image": (info.get("Config") or {}).get("Image") or c["Image"]}
                except Exception:  # noqa: BLE001
                    pass
            return c
        return list(await asyncio.gather(*(named(c) for c in found)))

    async def forward() -> str:
        # adónde escucha de verdad (no lo guardado, que puede no haber podido abrirse)
        return forward_target(server.listening, proxies_in_docker(await containers())) if server.listening else ""

    async def guide() -> dict:
        """Las pistas de la guía de 🔗: el proxy en Docker, si hay ufw, adónde reenviar, la regla del cortafuegos, si el
        proxy ya llega (paso 2) y si es Nginx Proxy Manager (paso 3 desde aquí). Sin SSH o sin Docker, sin esas pistas."""
        async def ufw_on():
            try:
                return (await ctx.ssh.run(UFW_ON, timeout=4)).strip() == "on"
            except Exception:  # noqa: BLE001
                return False
        found, ufw = await asyncio.gather(containers(), ufw_on())
        proxies = proxies_in_docker(found)
        listen = shares.settings["listen"]
        gw = next((p["gateway"] for p in proxies if p.get("gateway")), "")
        reach = await probe_proxies(shares, ctx.docker, proxies, listen) if server.status()["running"] else None
        return {"ufw": ufw, "proxies": proxies, "suggest_listen": f"{gw or '0.0.0.0'}:9301",
                "forward": forward_target(listen, proxies) if listen else "",
                "firewall": firewall_hint(ufw, proxies, listen), "reach": reach, "npm": npm_hint(found),
                "npm_account": await ctx.npm.info()}

    async def own_links(request: Request | None):
        """Con una clave, solo los enlaces de dentro de su carpeta: los demás (y sus URLs) no son cosa del agente."""
        if request is None or not getattr(request.state, "api_key", None):
            return None
        root = (await run(agent_files.roots()))[0]["path"]
        return lambda path: inside(path, root)

    async def share_state(with_guide: bool = True, request: Request | None = None) -> dict:
        mine = await own_links(request)
        links = [x for x in shares.list() if mine is None or mine(x["path"])]
        if request is not None and read_only(request):  # ve qué hay compartido, pero no con qué abrirlo
            links = [{**x, "token": None, "url": None} for x in links]
        out = {"settings": shares.settings, "status": server.status(), "links": links, "check": shares.check}
        return {**out, "guide": await guide()} if with_guide and mine is None else out

    @r.get("/shares")
    async def list_shares(request: Request, guide: bool = False):
        return await share_state(guide, request)  # la guía solo al abrir 🔗: Archivos no pregunta a Docker cada vez

    @r.post("/shares/check")
    async def share_check(request: Request):
        try:
            await check_public(shares)
        except ShareError as e:
            raise HTTPException(400, str(e))
        return await share_state(request=request)

    @r.put("/shares/settings")
    @panel_only  # abre o cambia el puerto de los enlaces
    async def share_settings(request: Request):
        before, check = dict(shares.settings), shares.check
        try:
            restart = shares.set_settings(await json_body(request))
        except ShareError as e:
            raise HTTPException(400, str(e))
        if restart:
            await server.reload()
            if shares.settings["enabled"] and server.status()["error"]:  # no se ha podido abrir: se deja lo de antes
                error = server.status()["error"]
                shares.settings, shares.check = before, check
                shares.save()
                await server.reload()
                raise HTTPException(400, error)
        return await share_state()

    @r.post("/shares")
    async def share(request: Request):
        b = await json_body(request)
        if not shares.settings["enabled"]:
            raise HTTPException(400, "compartir está apagado: enciéndelo en 🔗 (arriba)")
        p, st = await run(fx(request).file(b.get("path")))
        try:
            return shares.create(p, st["dir"], b.get("expires"), b.get("password") or None)
        except ShareError as e:
            raise HTTPException(400, str(e))

    # paso 3 desde el panel, si el proxy es Nginx Proxy Manager, con la cuenta de NPM del panel (ctx.npm: la misma que
    # Clientes). Con correo y contraseña, primero se guarda esa (para todo el panel).
    def npm_errors(fn):
        async def wrapped(request: Request):
            try:
                return await fn(await json_body(request))
            except (ShareError, NPMError) as e:
                raise HTTPException(400, str(e))
            except (KeyError, TypeError, AttributeError):  # NPM contesta algo que no es lo de siempre
                raise HTTPException(400, "NPM ha contestado algo inesperado: ¿es Nginx Proxy Manager?") from None
        return wrapped

    @r.post("/shares/npm/connect")
    @panel_only  # guarda la cuenta de NPM de todo el panel
    @npm_errors
    async def npm_connect(b: dict):
        domain = domain_of(b.get("domain"))
        warnings = []
        if b.get("email") or b.get("password"):  # la dirección solo cuenta con la cuenta: van juntas
            warnings = await ctx.npm.save(b.get("email"), b.get("password"), str(b.get("api") or "").strip())
        npm, token = await ctx.npm.session()
        return {**await npm.plan(token, domain), "forward": await forward(), "account": await ctx.npm.info(),
                "warnings": warnings}

    @r.post("/shares/npm/apply")
    @panel_only  # cambia hosts y certificados en NPM
    @npm_errors
    async def npm_apply(b: dict):
        domain = domain_of(b.get("domain"))
        if not shares.settings["enabled"] or not server.status()["running"]:
            raise ShareError("primero el paso 1: encenderlo y que esté escuchando")
        if domain in parse_hosts(ctx.cfg.allowed_hosts):
            raise ShareError(f"{domain} es la dirección del propio panel: para los enlaces usa otro dominio")
        npm, token = await ctx.npm.session()
        done = await npm.apply(token, domain, await forward(), b.get("cert"), replace=b.get("replace"),
                               protect_ports=(ctx.cfg.panel_port,))
        if shares.set_settings({"url": f"https://{domain}"}):
            await server.reload()
        await check_public(shares)
        return {**await share_state(), "npm_done": done}

    @r.delete("/shares/{token}")
    async def unshare(token: str, request: Request):
        mine = await own_links(request)
        link = shares.links.get(token)
        if link is None or (mine is not None and not mine(link["path"])):
            raise HTTPException(404, "ese enlace ya no existe")
        try:
            shares.remove(token)
        except KeyError:
            raise HTTPException(404, "ese enlace ya no existe")
        return {"ok": True}

    return r
