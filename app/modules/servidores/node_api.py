"""Lo que otro pocketpanel puede pedirle a este con una clave de enlace (y nada más: ni terminal ni archivos)."""
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from ... import auth
from .client import API, NAME_RE, VERBS

CONTAINER_FIELDS = ("name", "title", "state", "status", "cpu", "mem")


async def build_summary(ctx) -> dict:
    """Lo mismo que enseña Estado (la misma muestra, sin medir otra vez) en un solo JSON."""
    r, _ = await ctx.sampler.sample()
    svcs = await ctx.services.get()
    return {"api": API, "name": ctx.cfg.name, "cores": r.get("cores"), "cpu": r.get("cpu"), "mem": r.get("mem"),
            "load": r.get("load"), "temp": r.get("temp"), "uptime": r.get("uptime"), "disks": r.get("disks") or [],
            "containers": [{k: s.get(k) for k in CONTAINER_FIELDS} for s in svcs], "sampled": int(time.time())}


def node_router(ctx, keys) -> APIRouter:
    limiter = auth.LoginLimiter()  # el suyo: fallar claves no bloquea el PIN, ni al revés

    def need(perm: str):
        async def dep(request: Request) -> dict:
            # async: corre en el bucle de eventos, no en el threadpool (keys.json no se escribe desde dos hilos)
            ip = request.client.host
            h = request.headers.get("authorization", "")
            key = keys.check(h[7:].strip()) if h[:7].lower() == "bearer " else None
            if not key:
                # Una clave buena entra siempre: así nadie de la red bloquea al principal probando claves malas
                if not limiter.allowed(ip):
                    raise HTTPException(429, "demasiados intentos, espera unos minutos")
                limiter.fail(ip)
                raise HTTPException(401, "clave de enlace incorrecta")
            if perm == "tocar" and key["perm"] != "tocar":
                raise HTTPException(403, "esta clave es solo para ver")
            return key
        return dep

    r = APIRouter()

    @r.get("/api/node/summary")
    async def summary(key: dict = Depends(need("ver"))):
        return {**await build_summary(ctx), "perm": key["perm"]}  # el principal sabe si puede tocar

    @r.post("/api/node/containers/{name}/{verb}", dependencies=[Depends(need("tocar"))])
    async def action(name: str, verb: str):
        if verb not in VERBS:
            raise HTTPException(404, "acción desconocida")
        if not NAME_RE.match(name):
            raise HTTPException(400, "nombre de contenedor no válido")
        await ctx.container_action(name, verb)
        return {"ok": True}

    return r
