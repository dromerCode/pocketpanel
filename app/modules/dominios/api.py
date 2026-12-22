"""Dominios: los proxy hosts y certificados de Nginx Proxy Manager, con la cuenta de NPM del panel (ctx.npm)."""
import functools
import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

from ... import auth
from ...core import json_body
from ...npm import NPMError
from .suggest import suggestions

log = logging.getLogger(__name__)


def _host_body(b) -> dict:
    if not isinstance(b, dict):
        raise NPMError("faltan los datos del dominio")
    domains, cert, ws = b.get("domains"), b.get("cert", 0), b.get("websockets", False)
    if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
        raise NPMError("pon al menos un dominio")
    if cert != "new" and (not isinstance(cert, int) or isinstance(cert, bool)):
        raise NPMError("elige un certificado")
    if not isinstance(ws, bool):
        raise NPMError("websockets: tiene que ser sí o no")
    return {"domains": domains, "forward": b.get("forward"), "cert": cert, "websockets": ws}


def setup(ctx) -> APIRouter:
    r = APIRouter(prefix="/api/dominios", dependencies=[Depends(auth.require_auth)])
    port = ctx.cfg.panel_port
    protect = (port,)

    def npm_errors(fn):
        @functools.wraps(fn)
        async def wrapped(*a, **kw):
            try:
                return await fn(*a, **kw)
            except NPMError as e:
                raise HTTPException(400, str(e)) from None
            except (KeyError, TypeError, AttributeError):  # NPM contesta algo que no es lo de siempre
                raise HTTPException(400, "NPM ha contestado algo inesperado: ¿es Nginx Proxy Manager?") from None
        return wrapped

    async def state() -> dict:
        account = await ctx.npm.info()
        if account is None:
            return {"account": None, "hosts": [], "certs": [], "suggestions": [], "panel_port": port}
        npm, tok = await ctx.npm.session()
        hosts = await npm.hosts(tok)
        certs = await npm.certs(tok)
        try:
            containers = await ctx.docker.containers()
        except Exception as e:  # noqa: BLE001  (sin Docker no hay sugerencias, lo demás sí)
            log.warning("dominios: no se pueden leer los contenedores: %s", e)
            containers = []
        return {"account": account, "hosts": hosts, "certs": certs,
                "suggestions": suggestions(containers, hosts, port), "panel_port": port}

    @r.get("")
    @npm_errors
    async def get_state():
        return await state()

    @r.post("/account")
    @npm_errors
    async def account(request: Request):
        b = await json_body(request)
        if not isinstance(b, dict):
            raise NPMError("faltan el correo o la contraseña de NPM")
        api = b.get("api", "")
        if not isinstance(api, str):
            raise NPMError("dirección de NPM no válida")
        api = api.strip()
        try:
            url = urlsplit(api)
            if url.port == 0 or url.username is not None or url.fragment:
                raise ValueError
        except ValueError:
            raise NPMError("dirección de NPM no válida") from None
        warnings = await ctx.npm.save(b.get("email"), b.get("password"), api)
        return {**await state(), "warnings": warnings}

    @r.post("/hosts")
    @npm_errors
    async def create(request: Request):
        b = _host_body(await json_body(request))
        npm, tok = await ctx.npm.session()
        await npm.create(tok, b["domains"], b["forward"], b["cert"], websockets=b["websockets"])
        return await state()

    @r.put("/hosts/{hid}")
    @npm_errors
    async def update(hid: int, request: Request):
        b = _host_body(await json_body(request))
        npm, tok = await ctx.npm.session()
        await npm.update(tok, hid, b["domains"], b["forward"], b["cert"], websockets=b["websockets"],
                         protect_ports=protect)
        return await state()

    @r.post("/hosts/{hid}/{verb}")
    @npm_errors
    async def toggle(hid: int, verb: str):
        if verb not in ("enable", "disable"):
            raise HTTPException(404)
        npm, tok = await ctx.npm.session()
        await npm.toggle(tok, hid, verb == "enable", protect_ports=protect)
        return await state()

    @r.delete("/hosts/{hid}")
    @npm_errors
    async def delete(hid: int):
        npm, tok = await ctx.npm.session()
        await npm.delete(tok, hid, protect_ports=protect)
        return await state()

    @r.post("/certs/{cid}/renew")
    @npm_errors
    async def renew(cid: int):
        npm, tok = await ctx.npm.session()
        await npm.renew(tok, cid)
        return await state()

    @r.delete("/certs/{cid}")
    @npm_errors
    async def delete_cert(cid: int):
        npm, tok = await ctx.npm.session()
        await npm.delete_cert(tok, cid)
        return await state()

    return r
