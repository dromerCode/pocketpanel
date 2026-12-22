"""Series que se siguen : de las temporadas elegidas, se descarga solo lo que falte.

- Qué temporadas, y si también las que salgan nuevas, se elige al seguirla. También si se quiere lo que ya ha salido o solo
  lo que salga desde entonces.
- Lo que ya se tiene o está en camino no se pide. Lo que se tuvo y se ha borrado, tampoco: se supone que ya se ha visto.
- Se baja lo primero que salga, aunque no sea de la versión elegida; si en una semana aparece esa, u otra de más calidad, lo
  remplaza. Lo elegido a mano no se toca.
- Si un torrent elegido no sirve o se atasca, se busca otro. Si en 30 días no hay ninguno, se avisa y se deja."""
import asyncio
import logging
import time
from datetime import datetime, timezone

from ...base.downloads.downloads import NoAceptado
from .descargas import SinSitio

log = logging.getLogger("pocketpanel.medios")
HORA, DIA = 3600, 86400
MAX = 100
RENDIRSE = 30 * DIA
MEJORAR = 7 * DIA
MAX_MALOS = 100


def momento(fecha) -> float | None:
    try:
        d = datetime.fromisoformat(str(fecha).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def etiqueta(temporada: int, episodio: int) -> str:
    return f"{temporada}x{episodio:02d}"


class Seguidas:
    """`titulo(id)` da la serie con sus episodios; `tengo(t)`, los que ya están o vienen de camino; `atascados(id)`, los que
    se eligieron solos y no avanzan: [(hash, [(temporada, episodio)])]. `poner(t, temporada, episodios, **más)` manda la mejor
    opción del primero, con los demás que traiga, y devuelve {"nombre", "episodios"}, o None si no hay ninguna que valga."""
    def __init__(self, almacen, titulo, tengo, atascados, poner, mejorables=None, clock=time.time):
        self.tabla = almacen.series
        self.titulo, self.tengo, self.atascados, self.poner, self.mejorables, self.clock = titulo, tengo, atascados, poner, mejorables, clock
        self.avisos: list[str] = []
        self.lleno = False  # ya se ha avisado de que no hay sitio
        self.tarea: asyncio.Task | None = None
        self.d = {k: v for k, v in self.tabla.cargar().items() if "temporadas" in v}
        for s in self.d.values():
            if "emision" not in s:  # de antes de saberlo: se mira al arrancar
                s["cuando"] = 0

    def guardar(self) -> None:
        self.tabla.guardar(self.d)

    def seguir(self, t: dict, temporadas: list[int], nuevas: bool, idioma: str, faltan: bool, como: dict | None = None,
               omitidos: list | None = None, prefs: dict | None = None) -> None:
        """`faltan`: también lo que ya ha salido y no se tiene, menos los `omitidos`. Si no, lo que haya salido se da por hecho.
        `como`: la versión que se quiere, {"equipo", "calidad", "nombre" de uno de muestra}.
        `prefs`: lo que se prefiere en esta serie (preferencias.py); None: como estaba."""
        ahora, viejo = self.clock(), self.d.get(t["id"], {})
        salidos = [] if faltan else [etiqueta(a, b) for a, b, c in self._episodios(t, temporadas) if c and c <= ahora]
        s = {"titulo": t["titulo"], "poster": t.get("poster"), "idioma": idioma, "temporadas": sorted(temporadas), "nuevas": nuevas,
             "hasta": max((x["temporada"] for x in t["temporadas"]), default=0), "malos": [], "intentos": {}, "buscando": [], "como": como,
             "prefs": viejo.get("prefs", {}) if prefs is None else prefs,
             "hechos": [etiqueta(a, b) for a, b in omitidos or []] if faltan else sorted({*viejo.get("hechos", []), *salidos}), "cuando": 0}
        s["proximo"] = self._proximo(t, s)
        self.d[t["id"]] = s
        self.guardar()

    def esperar(self, iid: str) -> None:
        """Que no se busque solo mientras se mandan los que se han elegido a mano."""
        self.d[iid]["cuando"] = self.clock() + HORA

    def hecho(self, iid: str, eps: list[tuple[int, int]]) -> None:
        if s := self.d.get(iid):
            s["hechos"] = sorted({*s["hechos"], *(etiqueta(a, b) for a, b in eps)})
            self.guardar()

    def dejar(self, iid: str) -> bool:
        if self.d.pop(iid, None) is None:
            return False
        self.guardar()
        return True

    def devolver(self, iid: str, eps: list, malo: str) -> None:
        """Un torrent no traía esos episodios: se buscan en otro, ya."""
        if s := self.d.get(iid):
            fuera = {etiqueta(a, b) for a, b in eps}
            s.update(hechos=[e for e in s["hechos"] if e not in fuera], malos=[*s["malos"], malo][-MAX_MALOS:], cuando=0)
            self.guardar()

    def mirar_ya(self, iid: str) -> None:
        if s := self.d.get(iid):
            s["cuando"] = 0

    @staticmethod
    def _episodios(t: dict, temporadas) -> list[tuple[int, int, float | None]]:
        return [(x["temporada"], e["episodio"], momento(e["fecha"])) for x in t["temporadas"] if x["temporada"] in temporadas for e in x["episodios"]]

    def _proximo(self, t: dict, s: dict) -> dict | None:
        ts = {x["temporada"] for x in t["temporadas"] if x["temporada"] in s["temporadas"] or s["nuevas"] and x["temporada"] > s["hasta"]}
        x = min(((c, a, b) for a, b, c in self._episodios(t, ts) if c and c > self.clock()), default=None)
        return {"episodio": etiqueta(x[1], x[2]), "cuando": x[0]} if x else None

    def vista(self) -> list[dict]:
        return sorted(({"id": k, **{c: s.get(c) for c in ("titulo", "poster", "idioma", "temporadas", "nuevas", "proximo", "buscando", "como", "prefs")},
                        "emision": s.get("emision", bool(s.get("proximo")))}
                       for k, s in self.d.items()), key=lambda s: ((s["proximo"] or {}).get("cuando") or 9e12, s["titulo"]))

    async def tick(self, now: float) -> list[str]:
        """Cada 30 s. Buscar va aparte: hay que esperar a los proveedores."""
        avisos, self.avisos = self.avisos, []
        self.empezar(now)
        return avisos

    def empezar(self, now: float) -> None:
        toca = [k for k, s in self.d.items() if s["cuando"] <= now]
        if toca and (self.tarea is None or self.tarea.done()):
            self.tarea = asyncio.create_task(self.mirar(toca))

    async def mirar(self, ids: list[str]) -> None:
        for iid in ids:
            if not (s := self.d.get(iid)):
                continue
            s["cuando"] = self.clock() + HORA  # si falla. Antes de empezar: lo que cambie mientras tanto lo pone a 0
            antes = s["cuando"]
            try:
                espera = await self._una(iid, s)
                if s["cuando"] == antes:
                    s["cuando"] = self.clock() + espera
            except SinSitio as e:
                if not self.lleno:
                    self.avisos.append(f"{e}. Lo que falta de tus series espera a que haya sitio")
                self.lleno = True
            except Exception as e:  # noqa: BLE001 — una serie que falla no para a las demás
                log.warning("serie seguida %s: %s", iid, type(e).__name__)
            if self.d.get(iid) is s:  # la pueden haber dejado, o cambiado, mientras tanto
                self.guardar()

    async def _una(self, iid: str, s: dict) -> float:
        t, ahora = await self.titulo(iid), self.clock()
        s["proximo"], s["emision"] = self._proximo(t, s), t.get("estado") != "Ended"
        if s["nuevas"]:
            s["temporadas"] = sorted({*s["temporadas"], *(x["temporada"] for x in t["temporadas"] if x["temporada"] > s["hasta"])})
            s["hasta"] = max([s["hasta"], *(x["temporada"] for x in t["temporadas"])])
        tengo = await self.tengo(t)
        faltan: dict[int, list[tuple[int, float]]] = {}
        for a, b, c in self._episodios(t, s["temporadas"]):
            ep = etiqueta(a, b)
            if (a, b) in tengo:
                if ep not in s["hechos"]:
                    s["hechos"].append(ep)
                s["intentos"].pop(ep, None)
            elif c and c <= ahora and ep not in s["hechos"]:
                faltan.setdefault(a, []).append((b, ahora - c))
        esperan, edades = [], []
        for a, xs in faltan.items():
            while xs:
                b, edad = xs[0]
                if self.d.get(iid) is not s:
                    return HORA
                try:
                    r = await self.poner(t, a, [n for n, _ in xs], idioma=s["idioma"], edad=edad, malos=s["malos"], como=s.get("como"))
                except NoAceptado as e:  # ya lo tiene, puesto por otro lado: cuando acabe, constará. Los demás, sí
                    log.info("serie seguida %s, %s: %s", iid, etiqueta(a, b), e)
                    esperan.append(etiqueta(a, b))
                    edades.append(edad)
                    xs = xs[1:]
                    continue
                if r:
                    self.lleno = False
                    suyos = [etiqueta(a, n) for n in r["episodios"]]
                    s["hechos"] += suyos
                    xs = [x for x in xs if x[0] not in r["episodios"]]
                    self.guardar()
                    continue
                ep = etiqueta(a, b)
                if ahora - s["intentos"].setdefault(ep, ahora) > RENDIRSE:
                    s["hechos"].append(ep)
                    del s["intentos"][ep]
                    self.avisos.append(f"{t['titulo']} {ep}: llevo un mes buscando y no hay ninguna opción en tus idiomas y dentro de tus preferencias. Lo dejo")
                else:
                    esperan.append(ep)
                    edades.append(edad)
                xs = xs[1:]
        s["buscando"] = esperan
        async def otra(*a, **k):
            try:
                return await self.poner(*a, **k)
            except NoAceptado as e:
                log.info("serie seguida %s: %s", iid, e)
                return None
        for h, eps in await self.atascados(iid):
            a = eps[0][0]
            r = await otra(t, a, [n for x, n in eps if x == a], idioma=s["idioma"], edad=RENDIRSE, malos=[*s["malos"], h], sustituye=h, como=s.get("como"))
            if r:
                s["malos"] = [*s["malos"], h][-MAX_MALOS:]
            else:
                edades.append(RENDIRSE)
        salio = {(a, b): c for a, b, c in self._episodios(t, s["temporadas"])}
        for h, ep, tiene in await self.mejorables(iid, s.get("como")) if self.mejorables else []:
            edad = ahora - (salio.get(ep) or 0)
            # Si no se oye en español, aunque haga más de una semana que salió
            if (edad < MEJORAR or tiene[2:] == ("sin_es",)) and not await otra(t, ep[0], [ep[1]], idioma=s["idioma"], edad=edad, malos=s["malos"], sustituye=h,
                                                       como=s.get("como"), mejora=tiene):
                edades.append(edad)
        if esperan or edades:
            return HORA if min(edades) < 3 * DIA else DIA / 2
        return min(DIA / 2, max(HORA, s["proximo"]["cuando"] - ahora + HORA)) if s["proximo"] else DIA / 2
