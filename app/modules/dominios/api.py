"""Dominios: los proxy hosts y certificados de Nginx Proxy Manager, con la cuenta de NPM del panel (ctx.npm, la de
Ajustes generales → Conexiones)."""
import functools
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from ... import auth
from ...apikeys import panel_only
from ...core import json_body
from ...guard import parse_hosts
from ...npm import NPMError, protected_domain
from .check import check_all, check_host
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
    reserved = parse_hosts(ctx.cfg.allowed_hosts)
    protect = {"protect_ports": (port,), "protect_domains": reserved}
    ctx.key_notes["dominios"] = {
        "note": "Ver los dominios y certificados y comprobarlos; crear, cambiar, borrar o renovar, solo desde el panel."}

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
        if await ctx.npm.get() is None:
            return {"connected": False, "hosts": [], "certs": [], "suggestions": [], "panel_port": port}
        npm, tok = await ctx.npm.session()
        hosts = await npm.hosts(tok)
        for h in hosts:
            h["protected"] = h["port"] == port or protected_domain(h["domains"], reserved)
        certs = await npm.certs(tok, hosts)
        try:
            containers = await ctx.docker.containers()
        except Exception as e:  # noqa: BLE001  (sin Docker no hay sugerencias, lo demás sí)
            log.warning("dominios: no se pueden leer los contenedores (%s)", type(e).__name__)
            containers = []
        return {"connected": True, "hosts": hosts, "certs": certs,
                "suggestions": suggestions(containers, hosts, port), "panel_port": port}

    @r.get("")
    @npm_errors
    async def get_state():
        return await state()

    @r.get("/check")
    @npm_errors
    async def check_every_domain():
        npm, tok = await ctx.npm.session()
        return await check_all(await npm.hosts(tok))

    @r.get("/hosts/{hid}/check")
    @npm_errors
    async def check(hid: int):
        """Por qué no va un dominio: a dónde apunta, su certificado y si contesta la web (check.py)."""
        npm, tok = await ctx.npm.session()
        host = next((h for h in await npm.hosts(tok) if h["id"] == hid), None)
        if host is None:
            raise NPMError("ese host ya no está en NPM")
        if not host["enabled"]:
            raise NPMError("está apagado: actívalo para comprobarlo")
        return await check_host(host)

    @r.post("/hosts")
    @panel_only  # cambia lo que se publica en internet
    @npm_errors
    async def create(request: Request):
        b = _host_body(await json_body(request))
        npm, tok = await ctx.npm.session()
        await npm.create(tok, b["domains"], b["forward"], b["cert"], websockets=b["websockets"],
                         protect_domains=reserved)
        return await state()

    @r.put("/hosts/{hid}")
    @panel_only  # cambia lo que se publica en internet
    @npm_errors
    async def update(hid: int, request: Request):
        b = _host_body(await json_body(request))
        npm, tok = await ctx.npm.session()
        await npm.update(tok, hid, b["domains"], b["forward"], b["cert"], websockets=b["websockets"],
                         **protect)
        return await state()

    @r.post("/hosts/{hid}/{verb}")
    @panel_only  # cambia lo que se publica en internet
    @npm_errors
    async def toggle(hid: int, verb: str):
        if verb not in ("enable", "disable"):
            raise HTTPException(404)
        npm, tok = await ctx.npm.session()
        await npm.toggle(tok, hid, verb == "enable", **protect)
        return await state()

    @r.delete("/hosts/{hid}")
    @panel_only  # cambia lo que se publica en internet
    @npm_errors
    async def delete(hid: int):
        npm, tok = await ctx.npm.session()
        await npm.delete(tok, hid, **protect)
        return await state()

    @r.post("/certs/{cid}/renew")
    @panel_only  # NPM ya renueva solo; un agente en bucle agotaría los intentos de Let's Encrypt
    @npm_errors
    async def renew(cid: int):
        npm, tok = await ctx.npm.session()
        await npm.renew(tok, cid)
        return await state()

    @r.delete("/certs/{cid}")
    @panel_only  # cambia lo que se publica en internet
    @npm_errors
    async def delete_cert(cid: int):
        npm, tok = await ctx.npm.session()
        await npm.delete_cert(tok, cid)
        return await state()

    return r
