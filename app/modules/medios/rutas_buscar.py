"""Buscar un título, ver qué opciones hay y qué se tiene ya. También con una clave de API."""
import asyncio
from types import SimpleNamespace

from fastapi import HTTPException, Request

from ...apikeys import panel_only
from ...core import json_body
from ...base.downloads.downloads import DownloadsError
from ...ssh import SSHError
from .cinemeta import TIPOS, CinemetaError
from .descargas import subcarpetas
from .opensubtitles import SubsError
from .perfiles import en_idiomas
from .pool import ordenar
from .preferencias import Gustos, leer
from .subtitulos import PostError

MAX_EPISODIOS = 40  # de una temporada, al mirar cuántos tienen subtítulos


def montar(r, m) -> SimpleNamespace:
    async def alternar(pedidos) -> dict:
        res = await asyncio.gather(*pedidos, return_exceptions=True)
        bien = [x for x in res if not isinstance(x, BaseException)]
        if not bien:
            raise HTTPException(502, str(res[0]) if isinstance(res[0], CinemetaError) else "Cinemeta no responde")
        # Las dos listas, alternadas: lo mejor de cada una queda arriba
        return {"resultados": [x[i] for i in range(max(map(len, bien))) for x in bien if i < len(x)]}

    @r.get("/buscar")
    async def buscar(q: str, tipo: str = "todo"):
        q = " ".join(q.split())
        if not 1 <= len(q) <= 100:
            raise HTTPException(400, "escribe qué buscas (hasta 100 caracteres)")
        if tipo not in (*TIPOS, "todo"):
            raise HTTPException(400, "tipo tiene que ser movie, series o todo")
        return await alternar(m.cine.buscar(t, q) for t in (TIPOS if tipo == "todo" else (tipo,)))

    @r.get("/populares")
    async def populares(tipo: str = "todo"):
        """Lo más visto ahora mismo según Cinemeta, para no empezar con la pantalla vacía."""
        if tipo not in (*TIPOS, "todo"):
            raise HTTPException(400, "tipo tiene que ser movie, series o todo")
        return await alternar(m.cine.populares(t) for t in (TIPOS if tipo == "todo" else (tipo,)))

    @r.get("/titulo/{tipo}/{iid}")
    async def titulo(tipo: str, iid: str):
        t = await m.titulo_de(tipo, iid)
        return {**t, "carpeta": await m.carpeta_de(t)}

    @r.put("/carpeta/{tipo}/{iid}")
    @panel_only
    async def elegir_carpeta(tipo: str, iid: str, request: Request):
        """{"anime": true | false}. Lo que ya se haya bajado de ese título se lleva también."""
        anime = (await json_body(request)).get("anime")
        t = await m.titulo_de(tipo, iid)
        if not isinstance(anime, bool) or not subcarpetas(m.opts, tipo)[1]:
            raise HTTPException(400, "no válido")
        m.carpetas.poner(iid, anime)
        movidas = 0
        if m.ctx.downloads_qbit:
            try:
                movidas = await m.llevar(t, anime)
            except (DownloadsError, PostError, SSHError) as e:
                raise HTTPException(502, f"lo próximo irá a esa carpeta, pero no se ha podido mover lo que ya hay: {e}")
        return {"carpeta": await m.carpeta_de(t), "movidas": movidas}

    @r.get("/opciones")
    async def ver_opciones(tipo: str, id: str, temporada: int | None = None, episodio: int | None = None,
                           limite: int = 5, idioma: str = "", todos: bool = False, packs: bool = True,
                           esperar: bool = False, calidad: int | None = None, gb: int | None = None):
        """Película: tipo e id. Episodio: además, temporada y episodio. Temporada entera: sin episodio.
        idioma: solo las que se oyen en ese (uno de los de los ajustes). todos: también las de otros idiomas.
        packs: al pedir un episodio, si salen también las temporadas completas. esperar: si un proveedor está en su límite por
        minuto, se espera a que se pueda en vez de ir sin él. calidad y gb: lo que se prefiere para esta serie, aunque aún no
        se haya guardado; 0, lo de los ajustes."""
        mios = m.idiomas_de(idioma)
        t = await m.titulo_de(tipo, id)
        vid, entera = id, False
        if tipo == "series":
            temp = next((x for x in t["temporadas"] if x["temporada"] == temporada), None)
            if not temp:
                raise HTTPException(404, "esa temporada no existe")
            entera = episodio is None
            ep = temp["episodios"][0]["episodio"] if entera else episodio
            if not any(x["episodio"] == ep for x in temp["episodios"]):
                raise HTTPException(404, "ese episodio no existe")
            vid = f"{id}:{temporada}:{ep}"
        else:
            temporada = episodio = None
        if not m.provs.activos():
            raise HTTPException(409, "no hay ningún proveedor activo: elige de dónde buscar en Indexador → Proveedores")
        perfil = await m.perfil_de(t, idioma)
        todas, quien = await m.preguntar(tipo, vid, t, perfil, esperar)
        if entera:
            emitidos = sum(e["emitido"] for e in temp["episodios"])  # «E01-03» no es la temporada, salvo que no haya más
            todas = [o for o in todas if o["pack"] and (not o["tramo"] or o["tramo"][1] - o["tramo"][0] + 1 >= emitidos)]
        ven = todas if todos else en_idiomas(todas, mios)
        n_packs = 0 if entera or tipo == "movie" else sum(bool(o["pack"]) for o in ven)
        if not packs and not entera and tipo == "series":
            todas, ven = ([o for o in x if not o["pack"]] for x in (todas, ven))
        otros = len(todas) - len(en_idiomas(todas, mios))

        def mia(o) -> bool:
            x = m.fichas.d.get(o["hash"])
            return bool(x) and x["id"] == id and not x.fuera and (
                tipo == "movie" or entera or [temporada, episodio] in [list(e) for e in x.get("eps") or x.get("quiere") or []])
        try:
            gustos = m.gustos(id) if calidad is None and gb is None else Gustos(m.opts, leer({"calidad": calidad, "gb": gb}))
        except ValueError as e:
            raise HTTPException(400, str(e))
        for o in ven:
            o["pega"] = gustos.pega(o, tipo, len(temp["episodios"]) if tipo == "series" else 0)
        ven = [o for o in ven if o["seeds"] != 0 or mia(o)]  # sin nadie que lo comparta no se puede bajar
        # La que ya se tiene, delante: así se ve aunque no esté entre las mejores
        mejores = sorted(ordenar(ven, gustos, prefiere_pack=entera), key=lambda o: not mia(o))[:max(1, min(limite, 50))]
        return {"titulo": {k: t[k] for k in ("id", "tipo", "titulo", "anio")}, "temporada": temporada,
                "episodio": episodio, "perfil": perfil, "carpeta": await m.carpeta_de(t), "total": len(ven), "packs": n_packs, "otros_idiomas": otros,
                "idiomas": m.opts["idiomas"], "proveedores": quien,
                "tengo": await m.ya_esta(t, temporada, episodio), "faltan": await m.que_falta(t, temporada),
                "emitidos": next((sum(e["emitido"] for e in s["episodios"]) for s in t.get("temporadas", []) if s["temporada"] == temporada), 0),
                "opciones": [m.publica(o, t, temporada, episodio, perfil) for o in mejores]}

    @r.get("/tengo")
    async def lo_que_tengo(ids: str):
        """Qué hay ya en el servidor, o en camino, de los títulos que se han enseñado: {id: true | {temporada: [episodios]}}.
        Solo salen aquellos de los que hay algo."""
        out = {}
        for iid in dict.fromkeys(ids.split(",")[:60]):
            t = m.cine.vistos.get(iid)
            hay = await m.tengo(t) if t else None
            if isinstance(hay, set):
                por_temp: dict[int, list] = {}
                for s, e in sorted(hay):
                    por_temp.setdefault(s, []).append(e)
                hay = por_temp
            if hay:
                out[iid] = hay
        return out

    @r.get("/hay-subtitulos")
    async def hay_subtitulos(tipo: str, id: str, temporada: int | None = None, episodio: int | None = None):
        """Si OpenSubtitles tiene subtítulos en español: {"hay", "de"} en episodios (1 y 1 si es uno o una película)."""
        t = await m.titulo_de(tipo, id)
        if not m.subs.clave:
            return {"activo": False, "hay": 0, "de": 0, "solos": False}
        eps = [None]
        if tipo == "series":
            temp = next((x for x in t["temporadas"] if x["temporada"] == temporada), None)
            eps = [e["episodio"] for e in temp["episodios"] if e["emitido"] and episodio in (None, e["episodio"])] if temp else []
            if not eps:
                raise HTTPException(404, "ese episodio no existe o no se ha emitido")
        eps = eps[:MAX_EPISODIOS]
        try:
            return {"activo": True, "hay": await m.subs.cuantos(id, temporada, eps), "de": len(eps), "solos": m.opts["subtitulos"]}
        except SubsError as e:
            raise HTTPException(502, str(e))

    return SimpleNamespace(buscar=buscar, opciones=ver_opciones)
