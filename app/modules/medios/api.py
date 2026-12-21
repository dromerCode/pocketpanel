"""Las rutas del Indexador (/api/medios) y su bot. Lo que hacen está en motor.py."""
from types import SimpleNamespace

import httpx
from fastapi import APIRouter, Depends

from ... import auth
from . import rutas_buscar, rutas_descargas, rutas_proveedores, rutas_series
from .avisos import QUIEN, gb
from .bot import ORDENES, Bot
from .motor import Motor


def setup(ctx) -> APIRouter:
    m = Motor(ctx, httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=10)))
    ctx.medios = m.pool
    ctx.hooks.append(m)
    ctx.busy_checks.append(m.ocupado)
    ctx.key_notes["medios"] = {
        "note": "Buscar títulos, ver sus opciones, añadirlas a qBittorrent y ver esas descargas.",
        "write_warning": "Con cambios, una clave puede añadir descargas a qBittorrent (solo lo que salga de una "
                         "búsqueda). Los proveedores se manejan solo desde el panel."}
    r = APIRouter(prefix="/api/medios", dependencies=[Depends(auth.require_auth)])
    ver, bajar = rutas_buscar.montar(r, m), rutas_descargas.montar(r, m)
    rutas_series.montar(r, m)
    rutas_proveedores.montar(r, m)
    if m.opts["telegram"] and ctx.telegram:
        conectar_bot(ctx, m, ver, bajar)
    return r


def conectar_bot(ctx, m: Motor, ver, bajar) -> None:
    """El bot usa las mismas funciones que las rutas, con lo que puede ver y bajar cada persona."""
    async def opciones_bot(tipo, iid, temporada, episodio, idioma, todos):
        return await ver.opciones(tipo, iid, temporada, episodio, limite=5, idioma=idioma, todos=todos)

    async def descargas_bot() -> dict:
        d, de = await bajar.descargas(), QUIEN.get()
        if de:  # solo lo suyo
            for v in d["titulos"]:
                v.update(siguiendo=None, descargas=[x for x in v["descargas"] if (m.fichas.d.get(x["hash"]) or {}).get("de") == de["id"]])
            d["titulos"] = [v for v in d["titulos"] if v["descargas"]]
        return d

    def cuanto_queda() -> str | None:
        """Para quien tiene límite."""
        de = QUIEN.get()
        queda = m.avisos.queda(de["id"]) if de else None
        return None if queda is None else f"Te quedan {gb(queda)} de los {m.opts['telegram_gb']} GB de cada 7 días."

    charla = Bot(SimpleNamespace(buscar=ver.buscar, titulo=m.titulo_de, opciones=opciones_bot, anadir=bajar.anadir, temporada=bajar.temporada,
                                 descargas=descargas_bot, tarea=bajar.tarea, tengo=m.tengo, queda=cuanto_queda, de_que=m.opciones.get,
                                 carpeta=m.carpeta_de), m.opts["idiomas"])

    async def contesta(quien: dict, texto, boton):
        QUIEN.set(None if quien["id"] == ctx.telegram.chat else quien)
        return await charla.contesta(texto, boton)
    ctx.telegram.escuchar(contesta, ORDENES, m.opts["telegram_usuarios"].replace(",", " ").split())
