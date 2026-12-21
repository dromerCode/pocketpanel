"""Las series que se siguen: solo desde el panel, menos verlas."""
from fastapi import HTTPException, Request

from ...apikeys import panel_only
from ...core import json_body
from .motor import episodio_de_serie
from .preferencias import leer
from .seguidas import MAX as MAX_SEGUIDAS


def montar(r, m) -> None:
    @r.get("/seguidas")
    async def ver_seguidas():
        return {"series": m.seguidas.vista()}

    @r.put("/seguidas/{iid}")
    @panel_only
    async def seguir(iid: str, request: Request):
        """{"temporadas": [6], "nuevas": también las que salgan, "faltan": también lo ya emitido que no se tiene, "idioma",
        "carpeta": "normal" o "anime", si no está claro cuál es, "como": la versión, {"equipo", "calidad", "nombre"}, "prefs": lo que se
        prefiere en esta, {"calidad": 1080, "gb": 4}, "elegidas": [{"opcion": código, "episodio": [6, 3]}] para
        mandarlas ya, "omitidos": [[6, 4]]}. Lo que falte y no vaya en elegidas ni en omitidos se busca solo."""
        b = await json_body(request)
        temporadas, nuevas, idioma = b.get("temporadas"), b.get("nuevas") is True, b.get("idioma") or ""
        m.idiomas_de(idioma)
        t = await m.titulo_de("series", iid)
        existen = [x["temporada"] for x in t["temporadas"]]
        if not isinstance(temporadas, list) or any(type(n) is not int or n not in existen for n in temporadas):
            raise HTTPException(400, "esas temporadas no existen")
        if not temporadas and not nuevas:
            raise HTTPException(400, "elige al menos una temporada")
        if iid not in m.seguidas.d and len(m.seguidas.d) >= MAX_SEGUIDAS:
            raise HTTPException(400, f"ya sigues {MAX_SEGUIDAS} series")
        como = b.get("como")
        if como is not None and not (isinstance(como, dict) and all(isinstance(como.get(k), str) and len(como[k]) <= 300 for k in ("equipo", "calidad", "nombre"))):
            raise HTTPException(400, "como no es válido")
        try:
            prefs = None if b.get("prefs") is None else leer(b["prefs"])
        except ValueError as e:
            raise HTTPException(400, str(e))
        omitidos = b.get("omitidos") or []
        if not isinstance(omitidos, list) or not all(episodio_de_serie(t, e) for e in omitidos):
            raise HTTPException(400, "episodios no válidos")
        por_hash = m.leer_elegidas(t, b.get("elegidas") or [])
        await m.con_carpeta(t, b.get("carpeta"))
        m.seguidas.seguir(t, list(set(temporadas)), nuevas, idioma, b.get("faltan") is True,
                        como and {k: como[k] for k in ("equipo", "calidad", "nombre")}, omitidos, prefs)
        m.seguidas.esperar(iid)
        fallos = await m.mandar_elegidas(iid, por_hash)
        m.seguidas.mirar_ya(iid)
        m.seguidas.empezar(m.seguidas.clock())  # lo demás, sin esperar a la próxima vuelta
        return {"ok": True, "fallos": fallos}

    @r.delete("/seguidas/{iid}")
    @panel_only
    async def dejar(iid: str):
        if not m.seguidas.dejar(iid):
            raise HTTPException(404, "no sigues esa serie")
        return {"ok": True}
