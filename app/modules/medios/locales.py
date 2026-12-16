"""Proveedores autoalojados: un contenedor por proveedor, que crea y maneja el panel con la API de Docker.

- Publicado solo en 127.0.0.1 (el panel va con la red del host), con límite de memoria y sin privilegios.
- Se llama pocketpanel-medios-<plantilla> y lleva una etiqueta: no se toca ningún contenedor que no la tenga.
- Los datos van en un volumen con su mismo nombre, que el panel no borra nunca.
- Dos modos: «siempre» encendido, o «demanda»: parado en reposo, se arranca al buscar y se para tras unos minutos.

Las imágenes, puertos y variables salen de la documentación de cada addon. Comet (v2.59.0):
https://github.com/g0ldyy/comet/blob/v2.59.0/deployment/docker-compose.yml (contenedor endurecido, /app/data)
https://github.com/g0ldyy/comet/blob/v2.59.0/.env-sample (variables)
Trae todos los scrapers apagados, y sin debrid devuelve los torrents tal cual (DISABLE_TORRENT_STREAMS=False)."""
import asyncio
import hashlib
import json
import logging
import socket
import time
from contextlib import asynccontextmanager

from ...docker_api import DockerError
from ...jobs import Job
from .pool import Fallo, Saltado

log = logging.getLogger("pocketpanel.medios")

PREFIJO = "pocketpanel-medios-"
ETIQUETA = "pocketpanel.medios"            # de qué plantilla es
ETIQUETA_CFG = "pocketpanel.medios.config"  # con qué opciones se creó: si cambian, se vuelve a crear
MODOS = ("demanda", "siempre")
ARRANQUE_MAX = 90    # s hasta que contesta su manifest.json
PUERTOS = range(17000, 17100)

LOCALES = [{
    "id": "comet", "nombre": "Comet (local)", "formato": "comet", "imagen": "ghcr.io/g0ldyy/comet", "tag": "latest",
    "puerto": 8000, "datos": "/app/data", "timeout": 15,
    "icono": "https://raw.githubusercontent.com/g0ldyy/comet/main/comet/assets/icon.png",
    "notas": "Un contenedor con SQLite. No rastrea webs por sí mismo (salvo las de anime): pregunta a las fuentes que "
             "marques y recuerda lo que encuentra.",
    "fuentes": [
        {"id": "torrentio", "nombre": "Torrentio", "env": "SCRAPE_TORRENTIO"},
        {"id": "stremthru", "nombre": "StremThru", "env": "SCRAPE_STREMTHRU"},
        {"id": "zilean", "nombre": "Zilean", "env": "SCRAPE_ZILEAN"},
        {"id": "bitmagnet", "nombre": "Bitmagnet", "env": "SCRAPE_BITMAGNET"},
        {"id": "torrentsdb", "nombre": "TorrentsDB", "env": "SCRAPE_TORRENTSDB"},
        {"id": "peerflix", "nombre": "Peerflix", "env": "SCRAPE_PEERFLIX"},
        {"id": "comet", "nombre": "Otro Comet (público)", "env": "SCRAPE_COMET"},
        {"id": "mediafusion", "nombre": "MediaFusion", "env": "SCRAPE_MEDIAFUSION"},
        {"id": "nyaa", "nombre": "Nyaa (anime)", "env": "SCRAPE_NYAA", "anime": True},
        {"id": "animetosho", "nombre": "AnimeTosho (anime)", "env": "SCRAPE_ANIMETOSHO", "anime": True},
        {"id": "nekobt", "nombre": "nekoBT (anime)", "env": "SCRAPE_NEKOBT", "anime": True},
    ],
    "por_defecto": ["torrentio"],
}]


def plantilla(pid: str) -> dict | None:
    return next((x for x in LOCALES if x["id"] == pid), None)


def entorno(t: dict, fuentes: list[str]) -> list[str]:
    anime = any(f["id"] in fuentes and f.get("anime") for f in t["fuentes"])
    env = {"DATABASE_TYPE": "sqlite", "FASTAPI_PORT": str(t["puerto"]), "FASTAPI_WORKERS": "1",
           "USE_GUNICORN": "False",            # un solo proceso web: menos memoria
           "BACKGROUND_SCRAPER_ENABLED": "False",
           "LIVE_SCRAPE_TIMEOUT": "10",
           # La base de datos de anime se descarga al arrancar: solo si alguna fuente la necesita
           "ANIME_MAPPING_ENABLED": str(anime),
           **{f["env"]: ("live" if f["id"] in fuentes else "False") for f in t["fuentes"]}}
    return [f"{k}={v}" for k, v in env.items()]


def cuerpo(t: dict, p: dict, mem_mb: int) -> dict:
    """El cuerpo de POST /containers/create."""
    nombre, l = PREFIJO + t["id"], p["local"]
    body = {
        "Image": f"{t['imagen']}:{t['tag']}", "Env": entorno(t, l["fuentes"]),
        "ExposedPorts": {f"{t['puerto']}/tcp": {}},
        "HostConfig": {
            "PortBindings": {f"{t['puerto']}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(l["puerto"])}]},
            "Binds": [f"{nombre}:{t['datos']}"],
            "Memory": mem_mb * 1024 ** 2, "MemorySwap": mem_mb * 1024 ** 2,  # sin swap: que el límite sea el límite
            "RestartPolicy": {"Name": "unless-stopped" if l["modo"] == "siempre" else "no"},
            "Init": True, "ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
            "Tmpfs": {"/tmp": "size=64m,mode=1777"},
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "2"}},
        },
    }
    huella = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
    body["Labels"] = {ETIQUETA: t["id"], ETIQUETA_CFG: huella, "icon": t["icono"]}
    return body


def puerto_libre(usados: set[int]) -> int:
    for n in PUERTOS:
        if n in usados:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", n))
                return n
            except OSError:
                continue
    raise Fallo("no hay ningún puerto libre para el contenedor")


class Locales:
    def __init__(self, ctx, provs, opts: dict, clock=time.time, sleep=asyncio.sleep):
        self.ctx, self.docker, self.provs, self.opts = ctx, ctx.docker, provs, opts
        self.clock, self.sleep = clock, sleep
        self.pool = None            # lo pone api.py: cada uno necesita al otro
        self.uso: dict[str, float] = {}      # cuándo se usó por última vez
        self.dentro: dict[str, int] = {}     # peticiones en marcha
        self.bloqueo: dict[str, str] = {}    # por qué no se puede usar ahora (activando, midiendo…)
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, pid: str) -> asyncio.Lock:
        return self._locks.setdefault(pid, asyncio.Lock())

    def nombre(self, p: dict) -> str:
        return PREFIJO + p["local"]["plantilla"]

    # ---------- Docker ----------

    async def inspeccionar(self, p: dict) -> dict | None:
        """El contenedor, o None si no existe. Fallo si hay uno con ese nombre que no es nuestro."""
        nombre = self.nombre(p)
        if not any(nombre in [n.lstrip("/") for n in c.get("Names") or []] for c in await self.docker.containers()):
            return None
        c = await self.docker.inspect_container(nombre)
        if (c["Config"].get("Labels") or {}).get(ETIQUETA) != p["local"]["plantilla"]:
            raise Fallo(f"ya hay un contenedor {nombre} que no ha creado este módulo: no lo toco")
        return c

    async def _accion(self, p: dict, verbo: str) -> None:
        """Con ctx.container_action, que le dice al monitor que la parada es nuestra (si no, avisaría de una caída)."""
        await (self.ctx.container_action or self.docker.action)(self.nombre(p), verbo)

    async def _crear(self, p: dict, nota) -> None:
        t = plantilla(p["local"]["plantilla"])
        body = cuerpo(t, p, self.opts["local_mem_mb"])
        c = await self.inspeccionar(p)
        if c and (c["Config"].get("Labels") or {}).get(ETIQUETA_CFG) == body["Labels"][ETIQUETA_CFG]:
            return
        if not await self.docker.inspect_image(body["Image"]):
            nota(f"Descargando {body['Image']}…")
            await self.docker.pull(t["imagen"], t["tag"])
        if c:
            nota("Han cambiado las opciones: vuelvo a crear el contenedor (los datos se quedan)…")
            if c["State"].get("Running"):
                await self._accion(p, "stop")
            await self.docker.remove(self.nombre(p))
        nota(f"Creando {self.nombre(p)} en 127.0.0.1:{p['local']['puerto']}…")
        await self.docker.create(self.nombre(p), body)

    async def _arrancar(self, p: dict, nota=lambda _: None) -> int | None:
        """Lo deja contestando. Devuelve los ms del arranque en frío, o None si ya estaba en marcha."""
        c = await self.inspeccionar(p)
        if not c:
            raise Fallo("su contenedor no existe: apágalo y enciéndelo en Indexador → Proveedores")
        if c["State"].get("Running"):
            return None
        nota("Arrancando…")
        t0 = time.monotonic()
        await self._accion(p, "start")
        while True:
            try:
                await self.pool.manifest(p, timeout=3)
                break
            except Fallo as e:
                st = (await self.docker.inspect_container(self.nombre(p)))["State"]
                if not st.get("Running"):
                    raise Fallo(f"el contenedor no se mantiene en marcha (código {st.get('ExitCode')})") from None
                if time.monotonic() - t0 > ARRANQUE_MAX:
                    raise Fallo(f"no ha arrancado en {ARRANQUE_MAX} s: {e}") from None
            await self.sleep(0.25)
        ms = round((time.monotonic() - t0) * 1000)
        p["local"]["arranque_ms"] = ms
        self.provs.guardar()
        return ms

    async def arrancar(self, p: dict, nota=lambda _: None) -> int | None:
        async with self._lock(p["id"]):
            try:
                ms = await self._arrancar(p, nota)
            except DockerError as e:
                raise Fallo(f"Docker: {e}") from None
            self.uso[p["id"]] = self.clock()
            return ms

    async def parar(self, p: dict) -> None:
        async with self._lock(p["id"]):
            c = await self.inspeccionar(p)
            if c and c["State"].get("Running"):
                await self._accion(p, "stop")

    # ---------- lo que usa el pool ----------

    def ocupado(self, p: dict) -> str | None:
        return self.bloqueo.get(p["id"])

    def vigilable(self, p: dict) -> bool:
        """¿Tiene sentido comprobar si contesta? A uno que está parado a propósito, no."""
        return p["tipo"] != "local" or (p["local"]["modo"] == "siempre" and p["id"] not in self.bloqueo)

    @asynccontextmanager
    async def usando(self, p: dict):
        """Mientras dure, no se apaga. Si está parado, lo arranca."""
        pid = p["id"]
        if why := self.ocupado(p):
            raise Saltado(why)
        self.dentro[pid] = self.dentro.get(pid, 0) + 1
        try:
            await self.arrancar(p)
            yield
        finally:
            self.dentro[pid] -= 1
            self.uso[pid] = self.clock()

    @asynccontextmanager
    async def reservado(self, p: dict, motivo: str):
        """Nadie más lo usa (activar, desactivar, medir)."""
        if why := self.bloqueo.get(p["id"]):
            raise Fallo(why)
        self.bloqueo[p["id"]] = motivo
        try:
            while self.dentro.get(p["id"]):
                await self.sleep(0.2)
            yield
        finally:
            self.bloqueo.pop(p["id"], None)
            self.uso[p["id"]] = self.clock()

    # ---------- interruptor ----------

    async def activar(self, p: dict, j: Job) -> None:
        try:
            async with self.reservado(p, "se está activando"):
                async with self._lock(p["id"]):
                    await self._crear(p, j.log)
                ms = await self.arrancar(p, j.log)
                j.log(f"Contesta{f': arranque en frío de {ms / 1000:.1f} s' if ms else ''}.")
                p["activo"] = True
                self.provs.guardar()
                self.pool.olvidar(p["id"])
                if p["local"]["modo"] == "demanda":
                    j.log(f"Bajo demanda: se apagará tras {self.opts['apagar_min']} min sin uso.")
                j.log("✓ Activado.")
                j.status = "ok"
        except (Fallo, DockerError) as e:
            j.log(f"✗ {e}")
            j.status = "failed"
        except Exception as e:  # noqa: BLE001 — que la tarea no se quede «en marcha» para siempre
            log.exception("activar %s", p["id"])
            j.log(f"✗ Error: {type(e).__name__}")
            j.status = "failed"

    async def desactivar(self, p: dict) -> None:
        async with self.reservado(p, "se está desactivando"):
            p["activo"] = False  # primero fuera del pool: que ninguna búsqueda lo vuelva a arrancar
            self.provs.guardar()
            self.pool.olvidar(p["id"])
            await self.parar(p)

    async def quitar(self, p: dict) -> None:
        """Borra el contenedor. El volumen con sus datos se queda."""
        async with self.reservado(p, "se está quitando"):
            await self.parar(p)
            if await self.inspeccionar(p):
                await self.docker.remove(self.nombre(p))

    # ---------- de fondo ----------

    async def apagar_ociosos(self) -> None:
        for p in self.provs.lista:
            pid = p["id"]
            if p["tipo"] != "local" or p["local"]["modo"] != "demanda" or pid in self.bloqueo or self.dentro.get(pid):
                continue
            # Recién arrancado el panel (o si lo ha encendido otro) no se sabe desde cuándo está así: se cuenta desde ahora
            if self.clock() - self.uso.setdefault(pid, self.clock()) < self.opts["apagar_min"] * 60:
                continue
            try:
                await self.parar(p)
            except (Fallo, DockerError) as e:
                log.warning("no se ha podido parar %s: %s", self.nombre(p), e)
            self.uso[pid] = self.clock()

    async def estado(self, p: dict) -> str:
        """no existe | parado | en marcha | desconocido"""
        try:
            c = await self.inspeccionar(p)
        except (Fallo, DockerError):
            return "desconocido"
        return "no existe" if not c else "en marcha" if c["State"].get("Running") else "parado"
