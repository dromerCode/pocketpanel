"""Lo que el Indexador elige sin preguntar: la mejor opción de cada episodio que falta, un relevo para lo que se atasca y una
versión mejor de lo que se bajó con prisas."""
import logging

from fastapi import HTTPException

from ...base.downloads.downloads import DownloadsError, NoAceptado, YaEsta
from ...jobs import Job
from .avisos import SinHueco, ocupa
from .cinemeta import CinemetaError
from .parsers import calidad, parecido, version
from .perfiles import en_idiomas
from .pool import ordenar_solo
from .preferencias import NIVEL
from .seguidas import etiqueta
from .subtitulos import VIDEO

log = logging.getLogger("pocketpanel.medios")

VARIOS = 3  # si faltan tantos episodios de una temporada, mejor un pack


class Automatico:
    def __init__(self, motor):
        self.m = motor

    async def poner(self, t: dict, temporada: int, episodios: list[int], idioma: str = "", edad: float = 9e9, malos=(),
                    sustituye: str | None = None, dudosas: bool = False, como: dict | None = None, mejora: tuple | None = None) -> dict | None:
        """Elige sin preguntar la mejor opción del primero de esos episodios y la manda. Si es un pack, se bajan de él solo los
        que se piden. `dudosas`: valen también las que no dicen en qué idioma están. `como`: la versión elegida al seguirla;
        si aún no está, vale otra, mejor de su misma calidad. `mejora`: (equipo, calidad) de lo que ya se tiene, y entonces solo
        vale algo mejor (`mejorables`); con un tercero, "sin_es", vale cualquiera que se oiga seguro en español. None: no hay ninguna que valga."""
        if not self.m.ctx.downloads_qbit or not self.m.provs.activos():
            return None
        try:
            mios = self.m.idiomas_de(idioma)
        except HTTPException:  # ya no está en los ajustes
            idioma, mios = "", self.m.idiomas_de("")
        perfil = await self.m.perfil_de(t, idioma)
        seguro = perfil["id"] == "vos" and edad < 86400  # el primer día, solo si consta que trae subtítulos
        ep = episodios[0]
        todas, _ = await self.m.preguntar("series", f"{t['id']}:{temporada}:{ep}", t, perfil, esperar=True)
        gustos, emiten = self.m.gustos(t["id"]), next((len(s["episodios"]) for s in t["temporadas"] if s["temporada"] == temporada), 0)
        tope = max(gustos.tope, NIVEL.get(como and como["calidad"], 0))  # la elegida a mano, aunque pase
        valen = [o for o in ordenar_solo(en_idiomas(todas, mios), gustos, len(episodios) >= VARIOS)
                 if o["hash"] not in malos and NIVEL.get(o["calidad"], 0) <= tope]
        o = None
        if como:
            suya = [o for o in valen if version(o) == (como["equipo"], como["calidad"])]
            o = max(suya, key=lambda o: parecido(o["nombre"], como["nombre"]), default=None)
            valen.sort(key=lambda o: o["calidad"] != como["calidad"])
        valen = [o for o in valen if not gustos.pega(o, "series", emiten)]  # la versión elegida a mano, aunque pase
        if mejora:
            valen = [x for x in valen if not x["dudoso"]]  # para cambiarlo, que sea seguro
        if mejora and mejora[2:] == ("sin_es",):  # se oye en otro idioma: vale cualquiera en español, de la calidad que sea
            o = o if o and not o["pack"] and o["grupo"] in ("castellano", "latino", "doblaje") and not o["dudoso"] else None
            valen = [x for x in valen if not x["pack"] and x["grupo"] in ("castellano", "latino", "doblaje")]
        elif mejora:
            tiene, quiere = NIVEL.get(mejora[1], 0), NIVEL.get(como["calidad"], 0) if como else gustos.meta
            o = o if o and not o["pack"] and NIVEL.get(o["calidad"], 0) >= tiene else None
            valen = [x for x in valen if tiene and not x["pack"] and tiene < NIVEL.get(x["calidad"], 0) <= quiere]
            valen.sort(key=lambda x: -NIVEL[x["calidad"]])
        o = o or next((o for o in valen if (o["audio"] or dudosas) and (not seguro or o["subs_es"] in ("si", None))), None)
        if not o:
            return None
        suyos = [ep]
        if o["pack"]:  # los que diga su nombre; si no lo dice, se sabrá al ver sus archivos
            ini, fin = o["tramo"] or (0, 9999)
            suyos += [n for n in episodios[1:] if ini <= n <= fin]
        x, quiere = {"opcion": o, "titulo": t, "temporada": temporada, "episodio": ep, "perfil": perfil}, [(temporada, n) for n in suyos] if o["pack"] else None
        await self.m.hay_sitio(ocupa(x, quiere))
        try:
            await self.m.mandar(x, quiere, True, sustituye)
        except YaEsta:
            raise
        except NoAceptado:  # ese no lo quiere: el siguiente
            return await self.poner(t, temporada, episodios, idioma, edad, {*malos, o["hash"]}, sustituye, dudosas, como, mejora)
        if mejora:
            self.m.fichas.d[o["hash"]]["mejora"] = True
            self.m.fichas.guardar()
        return {"nombre": o["nombre"], "episodios": suyos, "necesita_subs": o["necesita_subs"]}

    async def relevar(self, h: str) -> None:
        """Uno pedido a mano lleva una hora sin bajar nada: se cambia por otro igual (mismo idioma, seguro, y si era un pack,
        otro pack) de la calidad más parecida. El viejo se quita cuando el nuevo empieza a bajar (gestor.py)."""
        x = self.m.fichas.d.get(h)
        if not x or not x.bajando or not self.m.ctx.downloads_qbit:
            return
        try:
            t = await self.m.cine.titulo(x["tipo"], x["id"])
            perfil = await self.m.perfil_de(t)
            perfil["id"] = x["perfil"] or perfil["id"]
            temporada, vid = x["temporada"], x["id"]
            if x["tipo"] == "series":
                eps = x["quiere"] or x["eps"]
                ep = x["episodio"] if x["episodio"] is not None else eps[0][1] if eps else next(
                    (s["episodios"][0]["episodio"] for s in t["temporadas"] if s["temporada"] == temporada and s["episodios"]), 1)
                vid = f"{x['id']}:{temporada}:{ep}"
            todas, _ = await self.m.preguntar(x["tipo"], vid, t, perfil, esperar=True)
            gustos = self.m.gustos(x["id"])
            malos, nivel = {*(x["malos"] or []), h}, NIVEL.get(calidad(x["nombre"]) or "", 0)
            valen = [o for o in ordenar_solo(todas, gustos, bool(x["pack"])) if o["hash"] not in malos and o["grupo"] == x["grupo"]
                     and not o["dudoso"] and o["pack"] == x["pack"] and not gustos.pega(o, x["tipo"])]
            valen.sort(key=lambda o: abs(NIVEL.get(o["calidad"], 0) - nivel))  # sort estable: dentro, el orden de siempre
            if not valen:
                x["detalle"] = "no arranca y no hay otra opción igual: elige otra"
                self.m.fichas.guardar()
                self.m.gestor.avisos.append(f"{self.m.fichas.titulo(x)}: no arranca y no hay otra opción igual. Puedes elegir otra en el Indexador")
                return
            o = valen[0]
            y = {"opcion": o, "titulo": t, "temporada": temporada, "episodio": x["episodio"], "perfil": perfil}
            quiere = [tuple(e) for e in x["quiere"]] if o["pack"] and x["quiere"] else None
            await self.m.a_qbit(y, quiere, False, h)
            if x["de"]:
                self.m.avisos.releva(x["de"], h, o["hash"], ocupa(y, quiere))
            self.m.fichas.d[o["hash"]].update(malos=sorted(malos)[-10:], **{k: x[k] for k in ("de", "de_nombre", "pedido") if k in x})
            self.m.fichas.guardar()
            self.m.gestor.avisos.append(f"{self.m.fichas.titulo(x)}: no arrancaba, nadie lo comparte. Lo cambio por «{o['nombre']}»")
        except (DownloadsError, CinemetaError, HTTPException, KeyError) as e:
            log.info("relevo de %s: %s", h, e)

    async def atascados(self, iid: str) -> list[tuple[str, list]]:
        """Los que eligió una serie seguida y no avanzan, si aún no han terminado ningún episodio."""
        out = []
        con_relevo = self.m.fichas.con_relevo()  # ya se les ha puesto otro
        for h, x in list(self.m.fichas.d.items()):
            if h not in con_relevo and x["id"] == iid and x.bajando and x["auto"] and x["parado"]:
                _, archivos = await self.m.qbit().archivos(h)
                if not any(a["bajado"] and VIDEO.search(a["nombre"]) for a in archivos):
                    out.append((h, [tuple(e) for e in x["eps"] or x["quiere"]]))
        return out

    async def mejorables(self, iid: str, como: dict | None) -> list[tuple[str, tuple, tuple]]:
        """De una serie seguida, los capítulos sueltos que se eligieron solos y no son de la versión elegida (o, sin ella, no
        llegan a la calidad que se prefiere): [(hash, (temporada, episodio), (equipo, calidad))]."""
        out, hay = [], {t["hash"].lower() for t in await self.m.qbit().torrents()} if self.m.ctx.downloads_qbit else set()
        con_relevo = self.m.fichas.con_relevo()
        for h, x in self.m.fichas.d.items():
            if (h not in hay or x["id"] != iid or not x["auto"] or x["pedido"] or x["sustituye"] or h in con_relevo
                    or x.fuera or x["pack"] or len(x["eps"] or []) != 1):
                continue
            v = version({"nombre": x["nombre"], "calidad": calidad(x["nombre"]), "fuente": ""})
            if x["sin_es"]:
                out.append((h, tuple(x["eps"][0]), (*v, "sin_es")))
            elif v != (como["equipo"], como["calidad"]) if como else 0 < NIVEL.get(v[1], 0) < self.m.gustos(iid).meta:
                out.append((h, tuple(x["eps"][0]), v))
        return out

    async def por_episodios(self, j: Job, t: dict, temporada: int, eps: list[int], idioma: str):
        total, mal = len(eps), []
        try:
            while eps:
                try:
                    x = await self.poner(t, temporada, eps, idioma, dudosas=True)
                    error = "no hay ninguna opción con seeds en tus idiomas y dentro de tus preferencias"
                except SinHueco as err:
                    j.log(f"{etiqueta(temporada, eps[0])}: {err}")
                    mal += [etiqueta(temporada, n) for n in eps]
                    break
                except DownloadsError as err:
                    x, error = None, str(err)
                if x:
                    j.log(f"{', '.join(etiqueta(temporada, n) for n in x['episodios'])}: {x['nombre']}" + (" (necesita subs)" if x["necesita_subs"] else ""))
                else:
                    mal.append(etiqueta(temporada, eps[0]))
                    j.log(f"{mal[-1]}: {error}")
                eps = [n for n in eps if n not in (x["episodios"] if x else eps[:1])]
            j.log(f"{total - len(mal)} de {total} añadidos" + (f". Faltan: {', '.join(mal)}" if mal else ""))
            j.status = "ok" if len(mal) < total else "failed"
        except Exception as e:  # noqa: BLE001 — que la tarea no se quede «en marcha» para siempre
            j.log(f"✗ Error: {type(e).__name__}")
            j.status = "failed"
