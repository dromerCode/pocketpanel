"""De dónde se busca: los proveedores y las ayudas con los subtítulos. Solo desde el panel, menos ver cómo están."""
from fastapi import HTTPException, Request

from ...apikeys import panel_only
from ...core import json_body
from . import PRUEBA, PRUEBA_RE
from .ayudas import AYUDAS
from .parsers import FORMATOS
from .proveedores import PLANTILLAS, ProveedorError


def montar(r, m) -> None:
    @r.get("/estado")
    async def estado():
        """Para la tarjeta de Estado: cómo está cada proveedor activo."""
        return {"proveedores": [{"nombre": p["nombre"], **m.pool.vista(p)} for p in m.provs.activos()],
                "qbit": bool(m.ctx.downloads_qbit)}

    def prov(pid: str) -> dict:
        p = m.provs.get(pid)
        if not p:
            raise HTTPException(404, "ese proveedor no existe")
        return p

    @r.get("/proveedores")
    @panel_only
    async def listar():
        servicios = [{**t, "publico": (p := m.provs.publico(t["id"])) and p["id"]} for t in PLANTILLAS]
        return {"proveedores": sorted(({**m.provs.vista(p), "estado": m.pool.vista(p)} for p in m.provs.lista),
                                      key=lambda p: (p["prioridad"], p["nombre"].lower())),
                "servicios": servicios, "formatos": list(FORMATOS),
                "ayudas": [{**a, "activo": a["id"] in m.ayudas.on} for a in AYUDAS]}

    @r.put("/ayudas/{aid}")
    @panel_only
    async def ayuda(aid: str, request: Request):
        """Encender o apagar una de las ayudas con los subtítulos. {"activo"}."""
        b = await json_body(request)
        if not any(a["id"] == aid for a in AYUDAS) or not isinstance(b.get("activo"), bool):
            raise HTTPException(400, "no válido")
        m.ayudas.poner(aid, b["activo"])
        return {"ok": True}

    @r.post("/proveedores")
    @panel_only
    async def crear(request: Request):
        b = await json_body(request)
        try:
            p = m.provs.crear(b, FORMATOS)
        except ProveedorError as e:
            raise HTTPException(400, str(e))
        return m.provs.vista(p)

    @r.put("/proveedores/{pid}")
    @panel_only
    async def editar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        try:
            m.provs.editar(pid, b, FORMATOS)
        except ProveedorError as e:
            raise HTTPException(400, str(e))
        m.pool.olvidar(pid)
        return m.provs.vista(p)

    @r.delete("/proveedores/{pid}")
    @panel_only
    async def quitar(pid: str):
        prov(pid)
        m.provs.quitar(pid)
        m.pool.olvidar(pid)
        return {"ok": True}

    @r.post("/proveedores/{pid}/probar")
    @panel_only
    async def probar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        vid = b.get("titulo") or PRUEBA
        if not isinstance(vid, str) or not PRUEBA_RE.match(vid):
            raise HTTPException(400, "título de prueba no válido")
        tipo = "series" if ":" in vid else "movie"
        return await m.pool.probar(p, tipo, vid)
