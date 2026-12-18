"""Preguntar a todos los proveedores a la vez sin abusar de ninguno: espera corta, resultados recordados unos minutos,
tope de peticiones por minuto y un cortacircuitos (tras N fallos seguidos se le deja en paz un rato)."""
import asyncio
import json
import time
from collections import deque

import httpx

from .parsers import idiomas_del_nombre, parsear

MAX_BYTES = 8 * 1024 * 1024   # una respuesta más grande no es una lista de streams
VACIO_TTL = 120               # «no hay nada» se recuerda menos: puede ser que aún no lo haya encontrado
UA = "pocketpanel-medios"
ORDEN_CALIDAD = {"1080p": 0, "720p": 1, "2160p": 2, "480p": 3, None: 4, "cam": 9}


class Fallo(Exception):
    """No ha contestado bien. `espera`: cuántos segundos pide que no se le moleste (429)."""
    def __init__(self, msg: str, espera: float | None = None):
        super().__init__(msg)
        self.espera = espera


class Saltado(Exception):
    """No se le ha llegado a preguntar (apartado, tope propio…): no cuenta como fallo suyo."""


class Estado:
    """Lo que se sabe de un proveedor desde que arrancó el panel."""
    def __init__(self):
        self.fallos = 0            # seguidos, al pedir streams
        self.fallos_manifest = 0   # seguidos, en las comprobaciones de fondo
        self.hasta = 0.0           # apartado hasta
        self.ms = None
        self.error = None
        self.visto = None          # última vez que contestó (o no)
        self.caido = False         # ya se ha avisado
        self.peticiones: deque = deque()


def fusionar(listas: list[list[dict]], nombres: list[str]) -> list[dict]:
    """Una opción por infoHash: los seeds más altos, y los idiomas, trackers y proveedores de todos. `listas` viene en
    orden de prioridad: para el resto de datos manda el primero que los tenga."""
    out: dict[str, dict] = {}
    consta: dict[str, tuple[dict, str]] = {}  # lo de quien ha mirado el archivo por dentro manda sobre las banderas
    for opciones, quien in zip(listas, nombres):
        for o in opciones:
            if o.get("consta"):
                consta.setdefault(o["hash"], (o, quien))
            y = out.get(o["hash"])
            if not y:
                out[o["hash"]] = {**o, "idiomas": list(o["idiomas"]), "subs": list(o["subs"]),
                                  "trackers": list(o["trackers"]), "proveedores": [quien]}
                continue
            if quien not in y["proveedores"]:
                y["proveedores"].append(quien)
            if o["seeds"] is not None:
                y["seeds"] = max(y["seeds"] or 0, o["seeds"])
            for k in ("idiomas", "subs", "trackers"):
                y[k] += [x for x in o[k] if x not in y[k]]
            y["trackers"] = y["trackers"][:20]
            if o["tamano"] and (not y["tamano"] or (o["tamano_de"] == "torrent" and y["tamano_de"] != "torrent")):
                y["tamano"], y["tamano_de"] = o["tamano"], o["tamano_de"]
            y["calidad"] = y["calidad"] or o["calidad"]
            y["archivo"] = y["archivo"] or o["archivo"]
            # Uno dice el nombre del archivo y otro el del torrent: si alguno ve un pack, lo es
            if o["pack"] and not y["pack"]:
                y["pack"], y["nombre"], y["tramo"] = o["pack"], o["nombre"], o.get("tramo")
            elif o["pack"] == "varias":
                y["pack"] = "varias"
    for h, (o, quien) in consta.items():
        y = out[h]
        y["consta"] = True
        y["idiomas"] = list(dict.fromkeys(o["idiomas"] + idiomas_del_nombre(y["nombre"]) + idiomas_del_nombre(y["archivo"])))
        if o["subs"]:
            y["subs"], y["subs_por"] = list(o["subs"]), quien
    return list(out.values())


POCOS = 5  # con menos seeds que estos, puede no terminar nunca


def ordenar(opciones: list[dict], prefiere_pack: bool = False) -> list[dict]:
    """Sin seeds, al final. Luego el idioma (ver perfiles.marcar), lo que se ha pedido (episodio suelto o pack), que
    tenga seeds de sobra, la calidad (1080p primero) y los seeds: un 1080p con un seed no va delante de un 720p con
    veinte. El idioma manda sobre el pack: en castellano, muchas series solo están por temporadas."""
    def clave(o):
        pack = {None: 2, "temporada": 0, "varias": 1}[o["pack"]] if prefiere_pack else {None: 0}.get(o["pack"], 1)
        puesto = o.get("puesto", 0)
        if o["pack"] and not prefiere_pack and o.get("necesita_subs") is None:
            puesto += 1  # bajarse una temporada entera por unos subtítulos que a lo mejor no están, no
        return (bool(o.get("raro")), o["seeds"] == 0, o["calidad"] == "cam", puesto, bool(o.get("dudoso")), pack, (o["seeds"] or POCOS) < POCOS,
                ORDEN_CALIDAD.get(o["calidad"], 4), -(o["seeds"] or 0))
    return sorted(opciones, key=clave)


def ordenar_solo(opciones: list[dict], varios: bool) -> list[dict]:
    """Para elegir sin preguntar, sabiendo que de un pack se bajan solo los episodios que hagan falta: ya no es peor que un
    episodio suelto. `varios`: faltan unos cuantos, así que mejor todos del mismo sitio."""
    def clave(o):
        pack = {"temporada": 0, "varias": 1, None: 2}[o["pack"]] if varios else int(o["pack"] == "varias")
        return o.get("puesto", 0), bool(o.get("dudoso")), (o["seeds"] or POCOS) < POCOS, pack, ORDEN_CALIDAD.get(o["calidad"], 4), -(o["seeds"] or 0)
    return sorted((o for o in opciones if o["seeds"] != 0 and o["calidad"] != "cam" and not o["raro"]), key=clave)


class Pool:
    def __init__(self, provs, opts: dict, http: httpx.AsyncClient, clock=time.time, sleep=asyncio.sleep):
        self.provs, self.opts, self.http = provs, opts, http
        self.clock, self.sleep = clock, sleep
        self.estados: dict[str, Estado] = {}
        self._cache: dict[tuple, tuple[float, list, int]] = {}
        self._en_curso: dict[tuple, asyncio.Task] = {}
        self._avisos: list[str] = []

    def estado(self, pid: str) -> Estado:
        return self.estados.setdefault(pid, Estado())

    def olvidar(self, pid: str) -> None:
        """Ha cambiado (otra URL, apagado, borrado…): nada de lo que se sabía vale."""
        self.estados.pop(pid, None)
        for k in [k for k in self._cache if k[0] == pid]:
            del self._cache[k]

    # ---------- una petición ----------

    async def _json(self, url: str, timeout: float):
        """Los errores no llevan nunca la URL: puede tener claves dentro."""
        async def pedir():
            async with self.http.stream("GET", url, headers={"User-Agent": UA, "Accept": "application/json"},
                                        timeout=timeout, follow_redirects=True) as r:
                if r.status_code == 429:
                    ra = r.headers.get("retry-after", "")
                    raise Fallo("dice que le hemos preguntado demasiado (429)", float(ra) if ra.isdigit() else None)
                if r.status_code != 200:
                    raise Fallo(f"HTTP {r.status_code}")
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise Fallo("respuesta demasiado grande")
                return bytes(buf)
        try:
            raw = await asyncio.wait_for(pedir(), timeout)  # el de httpx es por lectura, no del total
        except (asyncio.TimeoutError, httpx.TimeoutException):
            raise Fallo(f"no ha contestado en {timeout:g} s") from None
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise Fallo(f"no se puede conectar ({type(e).__name__})") from None
        try:
            return await asyncio.to_thread(json.loads, raw) if len(raw) > 200_000 else json.loads(raw)
        except ValueError:
            raise Fallo("ha contestado algo que no es JSON") from None

    def espera(self, p: dict) -> float:
        return p.get("timeout") or self.opts["timeout"]

    async def streams(self, p: dict, tipo: str, vid: str) -> tuple[list[dict], int]:
        """Directo al proveedor: sin caché, tope ni cortacircuitos (para probar y medir)."""
        try:
            data = await self._json(self.provs.url(p, f"stream/{tipo}/{vid}.json"), self.espera(p))
        except Fallo as e:
            if p["formato"] == "peerflix" and str(e) == "HTTP 404":  # son ficheros sueltos: el que no existe es que no tiene nada
                return [], 0
            raise
        try:
            return parsear(p["formato"], data, tipo)
        except ValueError as e:
            raise Fallo(str(e)) from None

    async def manifest(self, p: dict, timeout: float | None = None) -> dict:
        d = await self._json(self.provs.url(p, "manifest.json"), timeout or self.espera(p))
        if not isinstance(d, dict) or not d.get("id"):
            raise Fallo("no parece un addon de Stremio")
        return d

    # ---------- cortacircuitos y tope ----------

    def exito(self, p: dict, ms: int | None) -> None:
        e = self.estado(p["id"])
        e.fallos = e.fallos_manifest = 0
        e.hasta, e.error, e.ms, e.visto = 0.0, None, ms, self.clock()
        self._levantado(p, e)

    def _levantado(self, p: dict, e: Estado) -> None:
        if e.caido:
            e.caido = False
            self._avisos.append(f"{p['nombre']} vuelve a contestar")

    def fallo(self, p: dict, f: Fallo, manifest: bool = False) -> None:
        e = self.estado(p["id"])
        e.error, e.visto = str(f), self.clock()
        if manifest:
            e.fallos_manifest += 1
        else:
            e.fallos += 1
        if f.espera is not None:  # lo ha pedido él
            e.hasta = self.clock() + min(max(f.espera, 30), 3600)
        if max(e.fallos, e.fallos_manifest) >= self.opts["fallos_max"]:
            e.hasta = max(e.hasta, self.clock() + self.opts["pausa_min"] * 60)
            if not e.caido:
                e.caido = True
                self._avisos.append(f"{p['nombre']} no funciona: {f}")

    def _hueco(self, p: dict) -> float:
        """Segundos hasta poder hacerle otra petición sin pasar del tope (0 = ya)."""
        q, ahora = self.estado(p["id"]).peticiones, self.clock()
        while q and ahora - q[0] >= 60:
            q.popleft()
        return 0.0 if len(q) < self.opts["por_minuto"] else 60 - (ahora - q[0])

    async def _preguntar(self, p: dict, tipo: str, vid: str, esperar: bool) -> tuple[list, int, int | None, bool]:
        """(opciones, inútiles, ms, de la caché)."""
        k = (p["id"], tipo, vid)
        hit = self._cache.get(k)
        if hit and self.clock() < hit[0]:
            return hit[1], hit[2], None, True
        e = self.estado(p["id"])
        if e.hasta > self.clock():
            raise Saltado(f"apartado {max(1, round((e.hasta - self.clock()) / 60))} min más: {e.error}")
        while (s := self._hueco(p)) > 0:
            if not esperar:
                raise Saltado(f"tope de {self.opts['por_minuto']} peticiones por minuto: espera {round(s) or 1} s")
            await self.sleep(s)
        e.peticiones.append(self.clock())
        try:
            t0 = time.monotonic()
            ops, inutiles = await self.streams(p, tipo, vid)
        except Fallo as f:
            self.fallo(p, f)
            raise
        ms = round((time.monotonic() - t0) * 1000)
        self.exito(p, ms)
        if len(self._cache) > 400:
            ahora = self.clock()
            self._cache = {a: b for a, b in self._cache.items() if b[0] > ahora} if len(self._cache) < 2000 else {}
        self._cache[k] = (self.clock() + (self.opts["cache_min"] * 60 if ops else VACIO_TTL), ops, inutiles)
        return ops, inutiles, ms, False

    async def _uno(self, p: dict, tipo: str, vid: str, esperar: bool) -> tuple[list, dict]:
        k = (p["id"], tipo, vid)
        res = {"id": p["id"], "nombre": p["nombre"], "ok": True, "streams": 0, "ms": None, "cache": False, "error": None}
        t = self._en_curso.get(k)
        if not t:  # dos pantallas buscando lo mismo: una sola petición
            t = self._en_curso[k] = asyncio.create_task(self._preguntar(p, tipo, vid, esperar))
            t.add_done_callback(lambda t: (self._en_curso.pop(k, None), t.cancelled() or t.exception()))
        try:
            ops, _, res["ms"], res["cache"] = await asyncio.shield(t)
        except (Fallo, Saltado) as e:
            return [], {**res, "ok": False, "error": str(e), "saltado": isinstance(e, Saltado)}
        return ops, {**res, "streams": len(ops)}

    async def buscar(self, tipo: str, vid: str, esperar: bool = False) -> tuple[list[dict], list[dict]]:
        """(opciones fusionadas, qué ha hecho cada proveedor). `esperar`: aguarda su turno en vez de saltárselo."""
        provs = self.provs.activos()
        res = await asyncio.gather(*(self._uno(p, tipo, vid, esperar) for p in provs))
        return fusionar([ops for ops, _ in res], [p["nombre"] for p in provs]), [r for _, r in res]

    async def probar(self, p: dict, tipo: str, vid: str) -> dict:
        """El botón «Probar»: una petición de verdad, sin caché, y qué ha dado."""
        out = {"ok": False, "ms": None, "streams": 0, "con_hash": 0, "inutiles": 0, "idiomas": [], "error": None,
               "titulo": vid}
        if (s := self._hueco(p)) > 0:  # probar también cuenta para su tope
            return {**out, "error": f"tope de {self.opts['por_minuto']} peticiones por minuto: espera {round(s) or 1} s"}
        self.estado(p["id"]).peticiones.append(self.clock())
        t0 = time.monotonic()
        try:
            ops, inutiles = await self.streams(p, tipo, vid)
        except Fallo as e:
            self.fallo(p, e)
            return {**out, "error": str(e)}
        ms = round((time.monotonic() - t0) * 1000)
        self.exito(p, ms)
        idiomas = list(dict.fromkeys(k for o in ops for k in o["idiomas"]))
        return {**out, "ok": True, "ms": ms, "streams": len(ops) + inutiles, "con_hash": len(ops), "inutiles": inutiles,
                "idiomas": idiomas}

    # ---------- de fondo ----------

    async def _comprobar(self, p: dict) -> None:
        e = self.estado(p["id"])
        t0 = time.monotonic()
        try:
            await self.manifest(p, min(self.espera(p), 8))
        except Fallo as f:
            return self.fallo(p, f, manifest=True)
        e.fallos_manifest = 0
        if e.fallos < self.opts["fallos_max"]:  # si lo que falla son las búsquedas, que responda esto no lo arregla
            e.ms, e.visto = round((time.monotonic() - t0) * 1000), self.clock()
            e.error = None if not e.fallos else e.error
            e.hasta = 0.0 if not e.fallos else e.hasta
            self._levantado(p, e)

    async def vigilar(self, ahora: float) -> list[str]:
        """Cada 30 s. Pide el manifest a quien le toque: cada `comprobar_min`, o enseguida si acaba de fallar."""
        cada = self.opts["comprobar_min"] * 60
        if cada:
            toca = []
            for p in self.provs.activos():
                e = self.estado(p["id"])
                if e.hasta > ahora:
                    continue
                if e.visto is None or ahora - e.visto >= cada or (e.fallos_manifest and not e.caido):
                    toca.append(p)
            await asyncio.gather(*(self._comprobar(p) for p in toca))
        out, self._avisos = self._avisos, []
        return out

    def vista(self, p: dict) -> dict:
        e = self.estado(p["id"])
        apartado = max(0, round(e.hasta - self.clock()))
        return {"ms": e.ms, "error": e.error, "visto": int(e.visto) if e.visto else None, "apartado_s": apartado,
                "ok": None if e.visto is None else not e.error}
