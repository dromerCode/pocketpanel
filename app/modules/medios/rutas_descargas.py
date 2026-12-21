"""Mandar cosas a qBittorrent, ver cómo van y pararlas o quitarlas. Con una clave de API se puede añadir y mirar, no quitar."""
from types import SimpleNamespace

from fastapi import HTTPException, Request

from ...apikeys import panel_only
from ...core import json_body
from ...base.downloads.downloads import DownloadsError
from .avisos import portada
from .parsers import calidad, version
from .titulos import partir


def montar(r, m) -> SimpleNamespace:
    @r.post("/anadir")
    async def anadir_opcion(request: Request):
        """{"opcion": código, "pack": true si ya se ha confirmado que baja entero, "solo": de un pack, "este" episodio o los que
        "faltan" de la temporada, "cambiar": el hash de la descarga a la que sustituye (solo desde el panel: la quita), "carpeta": "normal" o "anime", si no está claro cuál es}."""
        b = await json_body(request)
        if b.get("cambiar") is not None and getattr(request.state, "api_key", None):
            raise HTTPException(403, "una clave no puede quitar descargas: cámbiala desde el panel")
        return await pedir_opcion(b)

    async def pedir_opcion(b: dict) -> dict:
        x = m.opciones.get(b.get("opcion"))
        if not x:
            raise HTTPException(410, "esa opción ha caducado: vuelve a buscar")
        peli, solo, viejo = x["titulo"]["tipo"] == "movie", b.get("solo"), b.get("cambiar")
        if solo not in (None, "este", "faltan") or solo and (peli or not x["opcion"]["pack"]) or solo == "este" and x["episodio"] is None:
            raise HTTPException(400, "solo no es válido para esa opción")
        if viejo is not None and (not isinstance(viejo, str) or (m.fichas.d.get(viejo) or {}).get("id") != x["titulo"]["id"]):
            raise HTTPException(404, "la descarga que hay que cambiar ya no está")
        quiere = [(x["temporada"], n) for n in ([x["episodio"]] if solo == "este" else await m.que_falta(x["titulo"], x["temporada"]))] if solo else None
        if solo and not quiere:
            raise HTTPException(409, "no falta ningún episodio de esa temporada")
        if not solo and x["opcion"]["pack"] and (peli or x["episodio"] is not None) and b.get("pack") is not True:
            raise HTTPException(409, f"es un pack: se descargaría entero, no solo {'esa película' if peli else 'ese episodio'}. "
                                     "Confírmalo con pack=true, o pide solo=este")
        await m.con_carpeta(x["titulo"], b.get("carpeta"))
        try:
            return await m.mandar(dict(x), quiere, sustituye=viejo)
        except DownloadsError as e:
            raise HTTPException(502, str(e))

    @r.post("/temporada")
    async def temporada_entera(request: Request):
        """Lo que falte de una temporada, eligiendo la mejor opción de cada episodio. {"id", "temporada", "idioma", "carpeta"}.
        Con "elegidas" (como en /seguidas), solo esas: {"ok", "fallos"}."""
        return await pedir_temporada(await json_body(request))

    async def pedir_temporada(b: dict) -> dict:
        m.idiomas_de(b.get("idioma"))
        m.qbit()
        t = await m.titulo_de("series", str(b.get("id") or ""))
        temp = next((x for x in t["temporadas"] if x["temporada"] == b.get("temporada")), None)
        eps = [e for e in temp["episodios"] if e["emitido"]] if temp else []
        if not eps:
            raise HTTPException(404, "esa temporada no existe o no se ha emitido")
        if b.get("elegidas"):
            por_hash = m.leer_elegidas(t, b["elegidas"])
            await m.con_carpeta(t, b.get("carpeta"))
            return {"ok": True, "fallos": await m.mandar_elegidas(t["id"], por_hash)}
        if not m.provs.activos():
            raise HTTPException(409, "no hay ningún proveedor activo: elige de dónde buscar en Indexador → Proveedores")
        hay = await m.tengo(t)
        eps = [e for e in eps if (temp["temporada"], e["episodio"]) not in hay] or eps  # si está entera, es que la quiere otra vez
        nombre = f"{t['titulo']} T{temp['temporada']}"
        if any(j.status == "running" and j.name == nombre for j in m.tareas.values()):
            raise HTTPException(409, "ya se está añadiendo esa temporada")
        await m.con_carpeta(t, b.get("carpeta"))
        return m.lanzar(nombre, lambda j: m.auto.por_episodios(j, t, temp["temporada"], [e["episodio"] for e in eps], b.get("idioma") or ""))

    @r.get("/descargas")
    async def descargas():
        """Por título: lo que se está bajando, lo bajado y las series que se siguen. Los torrents de la categoría que no se
        añadieron desde aquí van sin id."""
        try:
            ts = await m.qbit().torrents(category=m.opts["categoria"])
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        out: dict[str, dict] = {}
        for t in ts:
            h = t["hash"].lower()
            x = m.fichas.d.get(h) or {}
            k = x.get("id") or h
            v = out.setdefault(k, {"id": x.get("id"), "tipo": x.get("tipo"), "titulo": x.get("titulo") or partir(t["name"])[0].capitalize() or t["name"],
                                   "anio": x.get("anio"), "poster": portada(x), "siguiendo": None, "descargas": []})
            eps = x.get("eps") or x.get("quiere") or ([[x["temporada"], x["episodio"]]] if x.get("episodio") is not None and not x.get("pack") else None)
            v["descargas"].append({**{c: t.get(c) for c in ("name", "progress", "state", "paused", "done", "dl", "eta", "size")}, "hash": h,
                                   "eligiendo": not x.get("elegido", True), "parado": bool(x.get("parado")), "auto": bool(x.get("auto")), "sustituye": x.get("sustituye"),
                                   "cambia": m.gestor.cambia(t) if x.get("auto") and not x.get("parado") else m.gestor.relevo(t, x),
                                   "temporada": x.get("temporada"), "episodios": eps, "pack": x.get("pack"), "sospecha": x.get("sospecha") or "", "subs": m.fichas.vista(h),
                                   "version": version({"nombre": t["name"], "calidad": calidad(t["name"]), "fuente": ""})})
        for s in m.seguidas.vista():
            v = out.setdefault(s["id"], {"id": s["id"], "tipo": "series", "titulo": s["titulo"], "anio": None, "poster": portada(s), "descargas": []})
            v["siguiendo"] = {c: s.get(c) for c in ("idioma", "temporadas", "nuevas", "proximo", "buscando", "como", "prefs")}
        # Primero lo que baja, luego lo que se sigue, luego lo demás (lo último añadido, antes)
        return {"idiomas": m.opts["idiomas"], "titulos": sorted(out.values(), key=lambda v: 0 if any(not d["done"] for d in v["descargas"]) else 1 if v["siguiendo"] else 2)}

    async def suya(h: str) -> str:
        """Solo se tocan las de la categoría de este módulo."""
        try:
            if any(t["hash"].lower() == h for t in await m.qbit().torrents(category=m.opts["categoria"])):
                return h
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        raise HTTPException(404, "esa descarga ya no está")

    @r.put("/descargas/{h}")
    @panel_only
    async def pausar(h: str, request: Request):
        """{"pausa": true | false}."""
        pausa = (await json_body(request)).get("pausa")
        if not isinstance(pausa, bool):
            raise HTTPException(400, "no válido")
        try:
            await m.qbit().set_paused(await suya(h), pausa)
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        return {"ok": True}

    @r.delete("/descargas/{h}")
    @panel_only
    async def quitar_descarga(h: str, archivos: bool = False):
        """Quitarla de qBittorrent y, con archivos=true, borrar lo que haya bajado."""
        try:
            await m.gestor.quitar(await suya(h), archivos)
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        return {"ok": True}

    @r.post("/subtitulos")
    async def subtitulos(request: Request):
        """Volver a mirar los subtítulos de una descarga terminada. {"hash"}."""
        b = await json_body(request)
        if not m.post.repetir(str(b.get("hash") or "").lower()):
            raise HTTPException(404, "esa descarga no se ha hecho desde aquí o no ha terminado")
        return {"ok": True}

    @r.get("/tareas/{tid}")
    async def tarea(tid: str):
        if tid not in m.tareas:
            raise HTTPException(404, "esa tarea ya no existe")
        return m.tareas[tid].view()

    return SimpleNamespace(anadir=pedir_opcion, temporada=pedir_temporada, descargas=descargas, tarea=tarea)
