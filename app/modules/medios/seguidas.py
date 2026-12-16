"""Series que se siguen: cuando sale un capítulo nuevo se busca y se manda solo a qBittorrent (data/medios/seguidas.json).

Solo lo que se emita desde que se empieza a seguir. El primer día se espera a una opción con subtítulos en español
confirmados (en versión original); después vale la mejor que haya. Si en 30 días no aparece, se avisa y se deja."""
import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("pocketpanel.medios")
HORA, DIA = 3600, 86400
MAX = 100
RENDIRSE = 30 * DIA


def momento(fecha) -> float | None:
    try:
        d = datetime.fromisoformat(str(fecha).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def etiqueta(temporada: int, episodio: int) -> str:
    return f"{temporada}x{episodio:02d}"


class Seguidas:
    """`titulo(id)` da la serie con sus episodios; `tengo(t)`, los que ya están; `poner(t, temporada, episodio, idioma, edad)`
    manda la mejor opción y devuelve su nombre, o None si aún no hay ninguna que valga."""
    def __init__(self, data_dir: str, titulo, tengo, poner, clock=time.time):
        self.path = Path(data_dir) / "medios" / "seguidas.json"
        self.titulo, self.tengo, self.poner, self.clock = titulo, tengo, poner, clock
        self.avisos: list[str] = []
        self.tarea: asyncio.Task | None = None
        try:
            self.d = {k: v for k, v in json.loads(self.path.read_text()).items() if isinstance(v, dict) and "desde" in v}
        except (OSError, ValueError, AttributeError):
            self.d = {}

    def guardar(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)

    def seguir(self, t: dict, idioma: str) -> None:
        viejo = self.d.get(t["id"], {})
        self.d[t["id"]] = {"titulo": t["titulo"], "desde": self.clock(), "hechos": [], **viejo, "idioma": idioma, "cuando": 0,
                           "proximo": self._proximo(t), "buscando": viejo.get("buscando", [])}
        self.guardar()

    def dejar(self, iid: str) -> bool:
        if self.d.pop(iid, None) is None:
            return False
        self.guardar()
        return True

    def _episodios(self, t: dict):
        return [(s["temporada"], e["episodio"], momento(e["fecha"])) for s in t["temporadas"] if s["temporada"] for e in s["episodios"]]

    def _proximo(self, t: dict) -> dict | None:
        x = min(((c, s, e) for s, e, c in self._episodios(t) if c and c > self.clock()), default=None)
        return {"episodio": etiqueta(x[1], x[2]), "cuando": x[0]} if x else None

    def vista(self) -> list[dict]:
        return sorted(({"id": k, **{c: s.get(c) for c in ("titulo", "idioma", "proximo", "buscando")}} for k, s in self.d.items()),
                      key=lambda s: ((s["proximo"] or {}).get("cuando") or 9e12, s["titulo"]))

    async def tick(self, now: float) -> list[str]:
        """Cada 30 s. Buscar va aparte: hay que esperar a los proveedores."""
        avisos, self.avisos = self.avisos, []
        toca = [k for k, s in self.d.items() if s["cuando"] <= now]
        if toca and (self.tarea is None or self.tarea.done()):
            self.tarea = asyncio.create_task(self.mirar(toca))
        return avisos

    async def mirar(self, ids: list[str]) -> None:
        for iid in ids:
            if not (s := self.d.get(iid)):
                continue
            try:
                await self._una(iid, s)
            except Exception as e:  # noqa: BLE001 — una serie que falla no para a las demás
                log.warning("serie seguida %s: %s", iid, type(e).__name__)
                s["cuando"] = self.clock() + HORA
            if iid in self.d:  # la pueden haber dejado de seguir mientras tanto
                self.guardar()

    async def _una(self, iid: str, s: dict) -> None:
        t, ahora = await self.titulo(iid), self.clock()
        s["proximo"] = self._proximo(t)
        nuevos = [(a, b, c) for a, b, c in self._episodios(t) if c and s["desde"] < c <= ahora and etiqueta(a, b) not in s["hechos"]]
        tengo = await self.tengo(t) if nuevos else set()
        esperan, edades = [], []
        for a, b, c in nuevos:  # de uno en uno: el ritmo de cada proveedor lo marca su límite por minuto
            ep, edad = etiqueta(a, b), ahora - c
            if (a, b) in tengo:
                s["hechos"].append(ep)
            elif nombre := await self.poner(t, a, b, s["idioma"], edad):
                s["hechos"].append(ep)
                self.avisos.append(f"{t['titulo']} {ep}: ha salido y se está descargando ({nombre})")
            elif edad > RENDIRSE:
                s["hechos"].append(ep)
                self.avisos.append(f"{t['titulo']} {ep}: salió hace un mes y no hay ninguna opción en tus idiomas. Dejo de buscarlo")
            else:
                esperan.append(ep)
                edades.append(edad)
        s["buscando"] = esperan
        if esperan:
            espera = HORA if min(edades) < 3 * DIA else DIA / 2
        else:
            espera = min(DIA / 2, max(HORA, (s["proximo"]["cuando"] - ahora + HORA) if s["proximo"] else DIA / 2))
        s["cuando"] = ahora + espera
