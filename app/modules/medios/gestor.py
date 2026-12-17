"""Lo que se manda a qBittorrent desde aquí, mientras baja: de un pack, quedarse solo con los episodios que hacen falta;
darse cuenta de que uno se ha parado; y, cuando se cambia un torrent por otro, quitar el viejo.

El pack se añade con `stopCondition`: qBittorrent lo deja parado en cuanto sabe qué archivos trae. Entonces se marcan y se
pone en marcha. Las fichas son las de subtitulos.Post (data/medios/descargas.json)."""
import asyncio
import logging
import posixpath
import re
import time

from ...base.downloads.downloads import DownloadsError
from .subtitulos import MUESTRA, VIDEO, episodio_de

log = logging.getLogger("pocketpanel.medios")
PARADO = 3600             # sin bajar nada en este tiempo: está atascado
MEDIO = 6 * 3600          # lo mismo si ya lleva más de la mitad: cambiarlo es volver a empezar
SIN_METADATOS = 1800      # ni siquiera se sabe qué archivos trae: no hay nadie que lo tenga
METADATOS = ("metaDL", "forcedMetaDL")
ESPERA = ("queuedDL", "checkingDL", "checkingResumeData", "allocating", "moving")
TEXTO = re.compile(r"\.(srt|ass|ssa|sub|idx|sup|vtt)\Z", re.I)


def episodios_en(archivos: list[dict], x: dict) -> dict[str, tuple[int, int]]:
    """{archivo: (temporada, episodio)} de los vídeos de un pack. El proveedor dijo qué archivo era el episodio que se
    pidió: si va numerado de otra forma (en el anime, el 29 es el 2x01), los demás se cuentan a partir de ese."""
    vs = {a["nombre"]: ep for a in archivos if VIDEO.search(a["nombre"]) and not MUESTRA.search(a["nombre"])
          and (ep := episodio_de(a["nombre"], x["temporada"]))}
    archivo, temporada, episodio = x.get("pista") or ("", None, None)
    base = posixpath.basename(archivo)
    suyo = next((ep for n, ep in vs.items() if base and posixpath.basename(n) == base), None)
    if suyo and episodio is not None and suyo != (temporada, episodio):
        salto = suyo[1] - episodio
        return {n: (temporada, e - salto) for n, (s, e) in vs.items() if s == suyo[0] and e > salto}
    return vs


class Gestor:
    """`al_fallar(id, episodios, hash)`: un torrent elegido solo no sirve para esos episodios, hay que buscarlos en otro.
    `al_parar(id)`: uno se ha atascado."""
    def __init__(self, opts: dict, post, qbit, biblio, al_fallar, al_parar, clock=time.time):
        self.opts, self.post, self.qbit, self.biblio, self.clock = opts, post, qbit, biblio, clock
        self.al_fallar, self.al_parar = al_fallar, al_parar
        self.avisos: list[str] = []
        self.tarea: asyncio.Task | None = None
        self._mov: dict[str, tuple[float, float]] = {}  # hash → (cuánto llevaba, cuándo cambió)

    def pendientes(self) -> list[str]:
        return [h for h, x in self.post.d.items() if x["estado"] == "bajando" or x.get("sustituye") or not x.get("elegido", True)]

    async def tick(self, now: float) -> list[str]:
        avisos, self.avisos = self.avisos, []
        if self.qbit() and self.pendientes() and (self.tarea is None or self.tarea.done()):
            self.tarea = asyncio.create_task(self.mirar())
        return avisos

    async def mirar(self) -> None:
        try:
            ts = {t["hash"].lower(): t for t in await self.qbit().torrents()}
        except DownloadsError:
            return
        for h in self.pendientes():
            t, x = ts.get(h), self.post.d.get(h)
            if not x:
                continue
            try:
                if not t:
                    if x.get("visto") and x["estado"] == "bajando":  # lo han quitado de qBittorrent
                        x.update(estado="quitado", elegido=True, sustituye=None)
                        self.post.guardar()
                    continue
                x["visto"] = True
                await self._uno(h, x, t, ts)
            except DownloadsError as e:
                log.info("descarga %s: %s", h, e)
            except Exception as e:  # noqa: BLE001 — una rara no para a las demás
                log.warning("descarga %s: %s", h, type(e).__name__)

    async def _uno(self, h: str, x: dict, t: dict, ts: dict) -> None:
        if not x.get("elegido", True) and t["state"] not in METADATOS:
            if await self._elegir(h, x):
                return
        if "bytes" not in x and x.get("elegido", True) and t["state"] not in METADATOS and t.get("size"):
            x["bytes"] = t["size"]
        self._vigilar(h, x, t)
        if x.get("mejora") and x.get("parado") and (v := ts.get(x.get("sustituye"))) and v["done"]:
            await self.quitar(h, True)  # una mejora que no avanza: se queda lo que había y se prueba con otra
            self.al_fallar(x["id"], [], h)
            return
        if (v := ts.get(x.get("sustituye"))) and t["state"] == "queuedDL" and not v["done"] and not v["paused"]:
            await self.qbit().set_paused(x["sustituye"], True)  # que le deje su hueco en la cola
        if (v := ts.get(x.get("sustituye"))) and v["done"] and x.get("auto") and not t["done"] and not x.get("mejora"):
            x["sustituye"] = None  # al final ha terminado el que parecía atascado: este sobra
            await self.quitar(h, True)
            return
        if (viejo := x.get("sustituye")) and x.get("elegido", True) and (t["done"] or t["progress"] > 0 and not ts.get(viejo, t)["done"]):
            # Uno que ya estaba entero no se quita hasta tener el nuevo entero también
            x["sustituye"] = None
            if viejo in ts:
                await self.quitar(viejo, True)
            self.post.guardar()
        if t["done"] and not x.get("terminado") and x.get("elegido", True):
            x["terminado"] = True
            if not self.opts["subtitulos"]:  # si se miran, el estado lo pone subtitulos.py
                x["estado"] = "terminado"
            self.biblio.olvidar()
            self.post.guardar()

    def _limite(self, t: dict) -> int:
        return SIN_METADATOS if t["state"] in METADATOS else MEDIO if t["progress"] > .5 else PARADO

    def cambia(self, t: dict) -> float | None:
        """Cuándo se dará por atascado uno que lleva un rato sin moverse."""
        h = t["hash"].lower()
        m = self._mov.get(h)
        if not m or t["done"] or t["paused"] or t["state"] in ESPERA or t["progress"] != m[0] or self.clock() - m[1] < 300:
            return None
        return m[1] + self._limite(t)

    def _vigilar(self, h: str, x: dict, t: dict) -> None:
        antes, ahora = self._mov.get(h), self.clock()
        if not antes and 0 < t.get("activo", 0) < ahora:  # el panel se acaba de abrir: qBittorrent sabe desde cuándo no se mueve
            antes = self._mov[h] = (t["progress"], t["activo"])
        if t["done"] or t["paused"] or t["state"] in ESPERA or not antes or t["progress"] != antes[0]:
            self._mov[h] = (t["progress"], ahora)
            if x.get("parado") and antes:
                x["parado"] = False
                self.post.guardar()
        elif not x.get("parado") and ahora - antes[1] > self._limite(t):
            x["parado"] = True
            self.post.guardar()
            if x.get("auto"):
                self.al_parar(x["id"])

    async def _elegir(self, h: str, x: dict) -> bool:
        """Ya se sabe qué trae. True si el torrent se ha quitado."""
        _, archivos = await self.qbit().archivos(h)
        if not archivos:
            return False
        mapa = episodios_en(archivos, x)
        if x["quiere"] is None:  # entero: solo se apunta lo que hay dentro
            x.update(elegido=True, eps=sorted(set(mapa.values())) or None, archivos=mapa)
            self.post.guardar()
            return False
        quiere = {tuple(e) for e in x["quiere"]}
        hay = {n: e for n, e in mapa.items() if e in quiere}
        faltan = sorted(quiere - set(hay.values()))
        if not hay and x.get("auto"):
            if not x.get("existia"):
                await self.qbit().quitar(h, True)
            await self._vuelve(x)
            x.update(estado="descartado", elegido=True, sustituye=None)
            self.post.guardar()
            self.al_fallar(x["id"], faltan, h)
            return True
        if not hay:
            x.update(elegido=True, parado=True, detalle="no se reconoce qué archivo es cada episodio: está parado en qBittorrent")
            self.avisos.append(f"{self.post.titulo(x)}: no se sabe cuál de sus archivos es el que quieres. Está parado en qBittorrent")
            self.post.guardar()
            return False
        if x.get("existia"):  # ya estaba: se le pide más, nunca menos
            await self.qbit().elegir_archivos(h, [a["indice"] for a in archivos if a["nombre"] in hay], True)
        else:
            await self.qbit().elegir_archivos(h, [a["indice"] for a in archivos if a["nombre"] not in hay and not TEXTO.search(a["nombre"])], False)
        await self.qbit().set_paused(h, False)
        viejos = {tuple(e) for e in x.get("eps") or []} if x.get("existia") else set()
        x.update(elegido=True, eps=sorted(viejos | set(hay.values())), bytes=sum(a["tamano"] for a in archivos if a["nombre"] in hay), archivos={**(x.get("archivos") or {}), **hay})
        self.post.guardar()
        if faltan and x.get("auto"):
            self.al_fallar(x["id"], faltan, h)
        return False

    async def _vuelve(self, x: dict) -> None:
        """El que iba a sustituir a otro se ha quitado: el de antes sigue, si se le había parado."""
        if viejo := x.get("sustituye"):
            if any(t["hash"].lower() == viejo and t["paused"] and not t["done"] for t in await self.qbit().torrents()):
                await self.qbit().set_paused(viejo, False)

    async def a_medias(self) -> set[str]:
        """Las rutas, dentro de la carpeta de descargas, de lo que aún no está entero."""
        out = set()
        if not self.qbit():
            return out
        for t in [t for t in await self.qbit().torrents() if not t.get("done", True)][:40]:
            carpeta, archivos = await self.qbit().archivos(t["hash"])
            out |= {posixpath.relpath(posixpath.join(carpeta, a["nombre"]), self.opts["carpeta_base"]) for a in archivos if not a["bajado"]}
        return out

    async def quitar(self, h: str, con_archivos: bool) -> None:
        """Quita una descarga hecha desde aquí. Si otra usa los mismos archivos (la misma versión en dos torrents), se quedan."""
        x = self.post.d.get(h)
        if con_archivos and x:
            async def rutas(k):
                carpeta, archivos = await self.qbit().archivos(k)
                return {posixpath.join(carpeta, a["nombre"]) for a in archivos}
            mias = await rutas(h)
            vivos = {t["hash"].lower() for t in await self.qbit().torrents()}
            for k, y in self.post.d.items():
                if k != h and k in vivos and y["id"] == x["id"] and mias & await rutas(k):
                    con_archivos = False
                    break
        await self.qbit().quitar(h, con_archivos)
        self._mov.pop(h, None)
        if x:
            await self._vuelve(x)
            x.update(estado="quitado", elegido=True, sustituye=None, parado=False)
            self.post.guardar()
            self.biblio.olvidar()
