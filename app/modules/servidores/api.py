from fastapi import APIRouter, Depends, HTTPException

from ... import auth
from ...apikeys import panel_only
from ...core import json_body
from .client import NAME_RE, VERBS, NodeClient, NodeError
from .keys import KeyStore
from .node_api import build_summary, node_router
from .remotes import Remotes, normalize_url
from .watcher import Watcher


def setup(ctx) -> APIRouter:
    keys, remotes = KeyStore(ctx.cfg.data_dir), Remotes(ctx.cfg.data_dir)
    client = ctx.servidores_client = NodeClient()
    watcher = ctx.servidores = Watcher(remotes, client, lambda: build_summary(ctx), lambda: ctx.cfg.name)
    ctx.hooks.append(watcher)

    r = APIRouter()
    r.include_router(node_router(ctx, keys))  # sin cookie: con clave de enlace
    app = APIRouter(dependencies=[Depends(auth.require_auth)])

    @app.get("/api/servidores")
    async def view(fresh: int = 0):
        await watcher.refresh(4 if fresh else 1e9)
        return watcher.view()

    @app.get("/api/servidores/remotes")
    async def list_remotes():
        return remotes.public()

    async def probe(body: dict) -> dict:
        stored = remotes.get(body.get("id") or "") or {}
        try:
            target = {"url": normalize_url(body.get("url") or stored.get("url", "")),
                      "key": (body.get("key") or stored.get("key") or "").strip(),
                      "insecure": bool(body.get("insecure", stored.get("insecure", False)))}
        except ValueError as e:
            return {"ok": False, "kind": "error", "error": str(e)}
        if not target["key"]:
            return {"ok": False, "kind": "error", "error": "falta la clave de enlace"}
        try:
            s = await client.summary(target)
            return {"ok": True, "name": s.get("name")}
        except NodeError as e:
            return {"ok": False, "kind": e.kind, "error": str(e)}

    @app.post("/api/servidores/remotes/test")
    @panel_only  # lleva una clave de enlace a la dirección que se le dé
    async def test_remote(body: dict = Depends(json_body)):
        return await probe(body)

    @app.post("/api/servidores/remotes")
    @panel_only  # guarda la clave de enlace de otro panel
    async def add_remote(body: dict = Depends(json_body)):
        if not body.get("force"):
            res = await probe({k: v for k, v in body.items() if k != "id"})
            if not res["ok"]:
                raise HTTPException(400, res["error"])
        try:
            out = remotes.add(body.get("name", ""), body.get("url", ""), body.get("key", ""),
                              body.get("open_url", ""), body.get("insecure", False))
        except ValueError as e:
            raise HTTPException(400, str(e))
        await watcher.refresh_one(out["id"])
        return out

    @app.put("/api/servidores/remotes/{rid}")
    @panel_only  # guarda la clave de enlace de otro panel
    async def edit_remote(rid: str, body: dict = Depends(json_body)):
        fields = {k: body[k] for k in ("name", "url", "key", "open_url", "insecure") if k in body}
        try:
            out = remotes.update(rid, **fields)
        except KeyError:
            raise HTTPException(404, "ese servidor no existe")
        except ValueError as e:
            raise HTTPException(400, str(e))
        watcher.state.pop(rid, None)  # con la clave o la URL nuevas, lo de antes ya no vale (ni el «solo ver»)
        await watcher.refresh_one(rid)
        return out

    @app.delete("/api/servidores/remotes/{rid}")
    @panel_only  # borra la conexión con otro panel
    async def del_remote(rid: str):
        if not remotes.remove(rid):
            raise HTTPException(404, "ese servidor no existe")
        watcher.state.pop(rid, None)
        return {"ok": True}

    @app.post("/api/servidores/remotes/{rid}/move")
    @panel_only  # reordena las conexiones
    async def move_remote(rid: str, body: dict = Depends(json_body)):
        try:
            remotes.move(rid, int(body.get("delta", 0)))
        except (KeyError, ValueError, TypeError):
            raise HTTPException(404, "ese servidor no existe")
        return {"ok": True}

    @app.post("/api/servidores/{rid}/containers/{name}/{verb}")
    @panel_only  # actúa sobre otros paneles con su clave de enlace
    async def action(rid: str, name: str, verb: str):
        if verb not in VERBS:
            raise HTTPException(404, "acción desconocida")
        if not NAME_RE.match(name):
            raise HTTPException(400, "nombre de contenedor no válido")
        if rid == "local":
            await ctx.container_action(name, verb)
            await watcher.refresh_one("local")
            return {"ok": True}
        target = remotes.get(rid)
        if not target:
            raise HTTPException(404, "ese servidor no existe")
        try:
            await client.action(target, name, verb)
        except NodeError as e:
            if e.kind == "perm":
                watcher.state.setdefault(rid, {})["can_touch"] = False
            raise HTTPException(403 if e.kind == "perm" else 502, str(e))
        watcher.state.setdefault(rid, {})["can_touch"] = True
        await watcher.refresh_one(rid)
        return {"ok": True}

    @app.get("/api/servidores/keys")
    @panel_only  # las claves de enlace solo se ven y se crean desde el panel
    async def list_keys():
        return keys.list()

    @app.post("/api/servidores/keys")
    @panel_only  # una clave nunca crea otras claves
    async def new_key(body: dict = Depends(json_body)):
        try:
            entry, token = keys.create(body.get("name", ""), body.get("perm", "ver"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {**entry, "token": token}  # la única vez que sale

    @app.delete("/api/servidores/keys/{kid}")
    @panel_only  # las claves de enlace solo se ven y se crean desde el panel
    async def del_key(kid: str):
        if not keys.revoke(kid):
            raise HTTPException(404, "esa clave no existe")
        return {"ok": True}

    r.include_router(app)
    return r
