"""Cuánto consume cada proveedor autoalojado y el propio panel al usarlo. Todo medido: lo que no, «sin medir».

La RAM se calcula como `docker stats` (uso menos inactive_file, ver docker_api.mem_usage), en MB de 1024²."""
import asyncio
import json
import logging
import math
import os
import time
from pathlib import Path
from statistics import fmean

from ...docker_api import DockerError
from ...jobs import Job
from .pool import Fallo

log = logging.getLogger("pocketpanel.medios")
REPOSO_S = 60
GUARDAR = 10                 # pruebas por proveedor
CACHE_COMET = 7 * 86400      # LIVE_TORRENT_CACHE_TTL: lo ya buscado lo contesta de su base de datos, más deprisa
PANEL = "pocketpanel"        # container_name en docker-compose.yml
MB = 1024 ** 2


def percentil(v: list[float], q: float) -> float | None:
    """Por rango más cercano: con pocas muestras, un valor que ha pasado de verdad."""
    if not v:
        return None
    s = sorted(v)
    return s[max(0, math.ceil(len(s) * q / 100) - 1)]


def mb(v) -> float | None:
    return None if v is None else round(v / MB, 1)


def media(v: list) -> float | None:
    v = [x for x in v if x is not None]
    return fmean(v) if v else None


class Muestreo:
    """Una muestra por segundo de unos contenedores mientras dura el bloque `async with`."""
    def __init__(self, docker, ids: dict[str, str], cada: float = 1.0):
        self.docker, self.ids, self.cada = docker, ids, cada
        self.mem: dict[str, list] = {k: [] for k in ids}
        self.cpu: dict[str, list] = {k: [] for k in ids}

    async def _bucle(self):
        while True:
            t0 = time.monotonic()
            st = await self.docker.stats(list(self.ids.values()), prune=False)
            for k, cid in self.ids.items():
                s = st.get(cid) or {}
                if s.get("mem") is not None:
                    self.mem[k].append(s["mem"])
                if s.get("cpu") is not None:
                    self.cpu[k].append(s["cpu"])
            await asyncio.sleep(max(0, self.cada - (time.monotonic() - t0)))

    async def __aenter__(self):
        if self.ids:
            await self.docker.stats(list(self.ids.values()), prune=False)  # la CPU sale de comparar con la anterior
        self._t = asyncio.create_task(self._bucle())
        return self

    async def __aexit__(self, *_):
        self._t.cancel()
        try:
            await self._t
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001 — sin muestras, «sin medir»
            log.warning("medir consumo: %s", e)


class Consumo:
    def __init__(self, docker, locales, pool, opts: dict, data_dir: str, reposo_s: float = REPOSO_S, cada: float = 1.0,
                 clock=time.time):
        self.docker, self.locales, self.pool, self.opts = docker, locales, pool, opts
        self.path = Path(data_dir) / "medios" / "pruebas.json"
        self.reposo_s, self.cada, self.clock = reposo_s, cada, clock
        self.midiendo: str | None = None
        try:
            d = json.loads(self.path.read_text())
            self.pruebas: dict[str, list] = {k: v for k, v in d.items() if isinstance(v, list)}
        except (OSError, ValueError, AttributeError):
            self.pruebas = {}

    def _guardar(self, pid: str, prueba: dict) -> None:
        self.pruebas[pid] = [prueba, *self.pruebas.get(pid, [])][:GUARDAR]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.pruebas, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)

    def olvidar(self, pid: str) -> None:
        if self.pruebas.pop(pid, None) is not None:
            self.path.write_text(json.dumps(self.pruebas, ensure_ascii=False, indent=1))

    async def _ids(self, *nombres: str) -> dict[str, str]:
        ids = {n.lstrip("/"): c["Id"] for c in await self.docker.containers() if c["State"] == "running"
               for n in c.get("Names") or []}
        return {n: ids[n] for n in nombres if n in ids}

    async def _buscar_todo(self, p: dict, j: Job, titulos: list[str]) -> tuple[list[int], int, list[str]]:
        ms, streams, errores = [], 0, []
        for t in titulos:
            tipo = "series" if ":" in t else "movie"
            t0 = time.monotonic()
            try:
                ops, _ = await self.pool.streams(p, tipo, t)
            except Fallo as e:
                errores.append(f"{t}: {e}")
                j.log(f"  {t}: {e}")
                continue
            ms.append(round((time.monotonic() - t0) * 1000))
            streams += len(ops)
            j.log(f"  {t}: {len(ops)} resultados en {ms[-1]} ms")
        return ms, streams, errores

    def _panel(self, base: list, uso: list) -> float | None:
        """Lo que crece la memoria del panel mientras busca, sobre su media en reposo."""
        return None if not base or not uso else round(max(0.0, max(uso) - fmean(base)) / MB, 1)

    async def medir(self, p: dict, j: Job) -> None:
        self.midiendo = p["id"]
        try:
            async with self.locales.reservado(p, "se está midiendo su consumo"):
                await self._medir(p, j)
            j.status = "ok"
        except (Fallo, DockerError) as e:
            j.log(f"✗ {e}")
            j.status = "failed"
        except Exception as e:  # noqa: BLE001 — que la tarea no se quede «en marcha» para siempre
            log.exception("medir %s", p["id"])
            j.log(f"✗ Error: {type(e).__name__}")
            j.status = "failed"
        finally:
            self.midiendo = None

    async def _medir(self, p: dict, j: Job) -> None:
        titulos, nombre = self.opts["titulos_prueba"], self.locales.nombre(p)
        arranque = await self.locales.arrancar(p, j.log)
        try:
            j.log(f"Arranque en frío: {arranque / 1000:.1f} s" if arranque else "Ya estaba en marcha: sin arranque en frío.")
            ids = await self._ids(nombre, PANEL)
            if nombre not in ids:
                raise Fallo("el contenedor se ha parado")
            j.log(f"En reposo, {self.reposo_s:g} s sin pedirle nada…")
            async with Muestreo(self.docker, ids, self.cada) as reposo:
                await asyncio.sleep(self.reposo_s)
            if not reposo.mem[nombre]:
                raise Fallo("Docker no da la memoria de este contenedor")
            j.log(f"  {mb(fmean(reposo.mem[nombre]))} MB de media")
            antes = {t for x in self.pruebas.get(p["id"], []) if self.clock() - x["fecha"] < CACHE_COMET
                     for t in x["titulos"]}
            j.log(f"Buscando {len(titulos)} títulos, uno a uno…")
            async with Muestreo(self.docker, ids, self.cada) as uso:
                ms, streams, errores = await self._buscar_todo(p, j, titulos)
                await asyncio.sleep(self.cada)  # la muestra de después de la última búsqueda
            if not ms:
                raise Fallo("ninguna búsqueda ha salido bien: no guardo la prueba")
            r = {"fecha": int(self.clock()), "titulos": titulos, "repetidos": sum(t in antes for t in titulos),
                 "errores": len(errores), "streams": streams, "arranque_ms": arranque,
                 "ram_reposo_mb": mb(fmean(reposo.mem[nombre])), "ram_media_mb": mb(media(uso.mem[nombre])),
                 "ram_pico_mb": mb(max(uso.mem[nombre], default=None)),
                 "cpu_media": round(c, 1) if (c := media(uso.cpu[nombre])) is not None else None,
                 "p50_ms": percentil(ms, 50), "p95_ms": percentil(ms, 95),
                 "panel_mb": self._panel(reposo.mem.get(PANEL), uso.mem.get(PANEL)),
                 "fuentes": list(p["local"]["fuentes"])}
            self._guardar(p["id"], r)
            j.log(f"✓ Reposo {r['ram_reposo_mb']} MB · pico {r['ram_pico_mb']} MB · media {r['ram_media_mb']} MB · "
                  f"p50 {r['p50_ms']} ms · p95 {r['p95_ms']} ms")
        finally:
            if arranque is not None:  # estaba parado: se deja como estaba
                j.log("Lo vuelvo a parar.")
                await self.locales.parar(p)

    async def medir_panel(self, j: Job) -> None:
        """Solo con proveedores por URL: lo que le cuesta al panel buscar. Pocas búsquedas, que van a servidores ajenos."""
        self.midiendo = PANEL
        try:
            provs = [p for p in self.pool.provs.activos() if p["tipo"] == "publico"]
            if not provs:
                raise Fallo("no hay ningún proveedor por URL activo")
            ids = await self._ids(PANEL)
            if not ids:
                raise Fallo(f"no encuentro el contenedor del panel ({PANEL})")
            titulos = self.opts["titulos_prueba"][:3]
            j.log("El panel en reposo, 10 s…")
            async with Muestreo(self.docker, ids, self.cada) as reposo:
                await asyncio.sleep(min(10, self.reposo_s))
            j.log(f"Buscando {len(titulos)} títulos en {len(provs)} proveedores…")
            async with Muestreo(self.docker, ids, self.cada) as uso:
                for t in titulos:
                    r = await asyncio.gather(*(self.pool.probar(p, "series" if ":" in t else "movie", t) for p in provs))
                    j.log(f"  {t}: {sum(x['con_hash'] for x in r)} resultados")
                await asyncio.sleep(self.cada)
            v = self._panel(reposo.mem[PANEL], uso.mem[PANEL])
            if v is None:
                raise Fallo("Docker no da la memoria del panel")
            self._guardar(PANEL, {"fecha": int(self.clock()), "titulos": titulos, "panel_mb": v,
                                  "panel_reposo_mb": mb(fmean(reposo.mem[PANEL]))})
            j.log(f"✓ El panel crece {v} MB mientras busca.")
            j.status = "ok"
        except (Fallo, DockerError) as e:
            j.log(f"✗ {e}")
            j.status = "failed"
        except Exception as e:  # noqa: BLE001
            log.exception("medir el panel")
            j.log(f"✗ Error: {type(e).__name__}")
            j.status = "failed"
        finally:
            self.midiendo = None

    # ---------- resumen ----------

    def de(self, p: dict) -> dict:
        """La última prueba de un proveedor local y si cabe en el presupuesto. Bajo demanda, en reposo está parado: 0."""
        x = (self.pruebas.get(p["id"]) or [None])[0]
        if not x:
            return {"medido": False, "cabe": None, "reposo_mb": None, "uso_mb": None, "prueba": None,
                    "otras_fuentes": False}
        reposo = 0.0 if p["local"]["modo"] == "demanda" else x["ram_reposo_mb"]
        uso = x["ram_pico_mb"]
        return {"medido": True, "reposo_mb": reposo, "uso_mb": uso, "prueba": x,
                "otras_fuentes": sorted(x["fuentes"]) != sorted(p["local"]["fuentes"]),  # se midió con otra configuración
                "cabe": reposo <= self.opts["ram_reposo_mb"] and uso <= self.opts["ram_uso_mb"]}

    def resumen(self) -> dict:
        locales = [p for p in self.pool.provs.activos() if p["tipo"] == "local"]
        medidos = [(p, d) for p in locales if (d := self.de(p))["medido"]]
        # El coste del panel: el mayor que se haya visto en la última prueba de cada cosa
        panel = [x[0]["panel_mb"] for k, x in self.pruebas.items()
                 if x and x[0].get("panel_mb") is not None and (k == PANEL or any(p["id"] == k for p in locales))]
        coste = max(panel) if panel else None
        faltan = [p["nombre"] for p in locales if not self.de(p)["medido"]]
        reposo = round(sum(d["reposo_mb"] for _, d in medidos), 1)
        uso = round(sum(d["uso_mb"] for _, d in medidos) + (coste or 0), 1)
        completo = not faltan and coste is not None
        cabe = reposo <= self.opts["ram_reposo_mb"] and uso <= self.opts["ram_uso_mb"]
        return {"presupuesto": {"reposo_mb": self.opts["ram_reposo_mb"], "uso_mb": self.opts["ram_uso_mb"]},
                "locales": len(locales), "faltan": faltan, "panel_mb": coste, "completo": completo,
                "reposo_mb": reposo if medidos or not locales else None,
                "uso_mb": uso if medidos or (not locales and coste is not None) else None,
                "cabe": cabe if completo or not cabe else None}  # si con lo medido ya no cabe, no hace falta el resto
