"""Lo que hace el Indexador por debajo de sus rutas y del bot: qué interesa de un título, qué opciones hay, qué se tiene ya, y
mandarlo a qBittorrent. Aquí se montan todas sus piezas. Lo que elige sin preguntar está en automatico.py."""
import asyncio
import posixpath
import secrets
import shlex

import httpx
from fastapi import HTTPException

from ...base.downloads.downloads import DownloadsError
from ...jobs import Job
from .almacen import Almacen
from .automatico import Automatico
from .avisos import GB, QUIEN, Avisos, SinHueco, ocupa
from .ayudas import Ayudas, NekoBT, Subtitulos, SubsStremio
from .biblioteca import Biblioteca
from .cinemeta import IMDB_RE, TIPOS, Cinemeta, CinemetaError
from .descargas import SIN_QBIT, Carpetas, Opciones, SinSitio, anadir, carpeta, parece_anime, subcarpetas
from .fichas import Fichas
from .gestor import Gestor, Muertos
from .opensubtitles import OpenSubtitles
from .parsers import version
from .perfiles import ESPANOL, decidir, marcar, por_pais
from .pool import Pool
from .preferencias import Gustos
from .proveedores import Proveedores
from .seguidas import Seguidas, etiqueta
from .subtitulos import Post, PostError
from .titulos import marcar_raros, normal
from .tmdb import Tmdb, TmdbError

MAX_TAREAS = 20


def episodio_de_serie(t: dict, e) -> bool:
    return (isinstance(e, list) and len(e) == 2 and all(type(n) is int for n in e)
            and any(x["temporada"] == e[0] and y["episodio"] == e[1] for x in t["temporadas"] for y in x["episodios"]))


class Motor:
    def __init__(self, ctx, http: httpx.AsyncClient):
        self.ctx, self.opts = ctx, ctx.cfg.mod("medios")
        opts, datos = self.opts, ctx.cfg.data_dir
        self.almacen = Almacen(datos)
        self.fichas = Fichas(self.almacen)
        self.provs = Proveedores(datos)
        self.pool = Pool(self.provs, opts, http)
        self.cine = Cinemeta(http)
        self.tmdb = Tmdb(http, ctx.cfg.conn("tmdb").get("key") or "")
        claves = ctx.cfg.conn("opensubtitles")
        oss = OpenSubtitles(http, *(claves.get(k) or "" for k in ("key", "user", "pass")))
        self.ayudas = Ayudas(datos)
        self.subs = Subtitulos(oss, SubsStremio(http), self.ayudas)
        self.neko = NekoBT(http)
        self.auto = Automatico(self)
        self.post = Post(opts, self.fichas, self.hay_qbit, ctx.ssh, self.subs)
        self.biblio = Biblioteca(opts, ctx.ssh, a_medias=lambda: self.gestor.a_medias())
        self.seguidas = Seguidas(self.almacen, lambda iid: self.cine.titulo("series", iid), self.tengo_seguro, self.auto.atascados,
                                 self.auto.poner, self.auto.mejorables)
        self.muertos = Muertos(self.almacen)
        self.gestor = Gestor(opts, self.post, self.hay_qbit, self.biblio, self.seguidas.devolver, self.seguidas.mirar_ya,
                             al_atascar=self.auto.relevar, muertos=self.muertos)
        self.avisos = Avisos(opts, self.almacen, self.fichas, ctx.telegram, push_fin=not ctx.cfg.notify_downloads)
        self.opciones, self.carpetas = Opciones(), Carpetas(self.almacen)
        self.tareas: dict[str, Job] = {}
        self._vivas: set[asyncio.Task] = set()  # asyncio solo guarda referencias débiles a las tareas

    def hay_qbit(self):
        """La conexión con qBittorrent, o None."""
        return self.ctx.downloads_qbit

    async def tick(self, n, now) -> list:
        """Cada 30 s (ctx.hooks). Devuelve los avisos que van por push."""
        caidos, series = await self.pool.vigilar(now), await self.seguidas.tick(now)
        otros = (caidos if self.opts["avisar"] else []) + (series if self.opts["avisar_series"] else []) + await self.gestor.tick(now)
        await self.post.tick(now)
        return [(a, "/#medios") for a in self.avisos.tick(otros)]

    def ocupado(self) -> str | None:
        return "el Indexador está con una tarea" if any(j.status == "running" for j in self.tareas.values()) else None

    def gustos(self, iid: str = "") -> Gustos:
        """Lo que se prefiere, con lo propio de esa serie si se sigue."""
        return Gustos(self.opts, (self.seguidas.d.get(iid) or {}).get("prefs"))

    async def titulo_de(self, tipo: str, iid: str) -> dict:
        if tipo not in TIPOS or not IMDB_RE.match(iid):
            raise HTTPException(400, "título no válido")
        try:
            return await self.cine.titulo(tipo, iid)
        except CinemetaError as e:
            raise HTTPException(502, str(e))

    def idiomas_de(self, pedido) -> set[str]:
        """Los idiomas que se quieren ver: los de los ajustes o, de ellos, el que se pida («es» incluye el latino)."""
        mios = set(self.opts["idiomas"])
        if not pedido:
            return mios
        uno = mios & (ESPANOL if pedido == "es" else {pedido}) if isinstance(pedido, str) else None
        if not uno:
            raise HTTPException(400, "ese idioma no está entre los de los ajustes del Indexador")
        return uno

    async def info_de(self, t: dict) -> dict | None:
        """El idioma original y si es anime. Lo dice TMDB si hay clave y, si no, se deduce del país."""
        info = None
        if self.tmdb.clave:
            try:
                info = await self.tmdb.original(t["tipo"], t["id"])
            except TmdbError:
                pass
        return info or por_pais(t)

    async def aparte(self, t: dict) -> bool:
        """¿Hay otra serie que se llama igual y se ha quedado con la carpeta sin año? («One Piece», la de 1999 y la de 2023)."""
        if t["tipo"] != "series" or not t.get("anio"):
            return False
        if (ya := self.carpetas.aparte.get(t["id"])) is not None:
            return ya
        ids = {x["id"] for x in self.fichas.d.values() if x["tipo"] == "series" and normal(x["titulo"]) == normal(t["titulo"])}
        return t["id"] not in ids and (bool(ids) or await self.biblio.hay_otra(t))

    async def hay_sitio(self, n: int) -> None:
        """Para lo que se baja sin preguntar. SinSitio si después quedaría menos de lo que se ha puesto en los ajustes."""
        minimo = self.opts["libre_min"] * GB
        if not minimo or (libre := await self.qbit().libre()) is None:
            return
        for t in await self.qbit().torrents():  # lo que aún está bajando también lo va a ocupar
            x = self.fichas.d.get(t["hash"].lower())
            if x and x.bajando and not t["done"]:
                libre -= int((x["bytes"] or x["previsto"]) * (1 - t["progress"]))
        if libre - n < minimo:
            raise SinSitio(f"en el disco de las descargas quedarían menos de {self.opts['libre_min']} GB libres")

    async def carpeta_de(self, t: dict) -> dict | None:
        """En cuál va un título: {"anime": None si no está claro, "nombres": [la normal, la de anime]}. None: no se separan."""
        nombres = subcarpetas(self.opts, t["tipo"])
        if not nombres[1]:
            return None
        return {"anime": self.carpetas.d[t["id"]] if t["id"] in self.carpetas.d else parece_anime(t, await self.info_de(t)), "nombres": nombres}

    async def con_carpeta(self, t: dict, pedida=None) -> None:
        """Antes de bajar algo que se pide a mano: si no está claro dónde va, hace falta que lo diga (`pedida`)."""
        if not (c := await self.carpeta_de(t)) or c["anime"] is not None:
            return
        if pedida not in ("normal", "anime"):
            raise HTTPException(409, f"no está claro si «{t['titulo']}» es anime: elige antes la carpeta, {' o '.join(c['nombres'])}")
        self.carpetas.poner(t["id"], pedida == "anime")

    async def perfil_de(self, t: dict, pedido: str = "") -> dict:
        """Si un título interesa doblado o en versión original, por su idioma y por el que se pide."""
        info = await self.info_de(t)
        auto, motivo = decidir(info, self.opts["idiomas"])
        return {"id": ("doblaje" if pedido in ESPANOL else "vos") if pedido else auto, "motivo": motivo,
                "idioma_original": info["idioma"] if info else None, "anime": bool(info and info["anime"])}

    async def preguntar(self, tipo: str, vid: str, t: dict, perfil: dict, esperar: bool = False) -> tuple[list, list]:
        """(opciones ya clasificadas, qué ha hecho cada proveedor)."""
        async def sabido():
            return await self.neko.de(t["titulo"]) if perfil["anime"] and "nekobt" in self.ayudas.on else {}
        (todas, quien), s = await asyncio.gather(self.pool.buscar(tipo, vid, esperar), sabido())
        todas = [o for o in todas if o["hash"] not in self.muertos]  # nadie los comparte
        self.neko.aplicar(todas, s)
        marcar(todas, perfil["id"], perfil["idioma_original"])
        marcar_raros(todas, [t["titulo"]])
        return todas, quien

    async def tengo(self, t: dict) -> bool | set:
        """Lo que ya hay de un título o está en camino. Serie: {(temporada, episodio)}."""
        hay, bajando = await self.biblio.de(t, await self.aparte(t)), self.fichas.bajando(t["id"])
        if t["tipo"] == "movie":
            return hay or bool(bajando)
        eps = {s["temporada"]: [e["episodio"] for e in s["episodios"] if e["emitido"]] for s in t.get("temporadas", [])}
        return hay | {(s, n) for s, e in bajando for n in ([e] if e is not None else eps.get(s, []))}

    async def tengo_seguro(self, t: dict) -> set:
        """Para bajar sin preguntar: si no se ha podido mirar lo que hay, no se baja nada."""
        hay = await self.tengo(t)
        if not self.biblio.leida:
            raise DownloadsError("no se puede leer la carpeta de descargas en el servidor")
        return hay

    async def que_falta(self, t: dict, temporada) -> list[int]:
        """Los episodios emitidos de una temporada que no están ni vienen de camino."""
        hay = await self.tengo(t) if t["tipo"] == "series" else ()
        return [e["episodio"] for s in t.get("temporadas", []) if s["temporada"] == temporada for e in s["episodios"]
                if e["emitido"] and (temporada, e["episodio"]) not in hay]

    async def ya_esta(self, t: dict, temporada, episodio) -> bool:
        hay = await self.tengo(t)
        if isinstance(hay, bool):
            return hay
        eps = [episodio] if episodio is not None else [e["episodio"] for s in t["temporadas"] if s["temporada"] == temporada
                                                       for e in s["episodios"] if e["emitido"]]
        return bool(eps) and all((temporada, e) in hay for e in eps)

    def qbit(self):
        if not self.ctx.downloads_qbit:
            raise HTTPException(409, SIN_QBIT)
        return self.ctx.downloads_qbit

    def publica(self, o: dict, t: dict, temporada, episodio, perfil: dict) -> dict:
        """Una opción como la ven la app y el bot: con su código, sin los trackers."""
        return {"opcion": self.opciones.guardar(o, t, temporada, episodio, perfil),
                **{k: o[k] for k in ("nombre", "calidad", "tamano", "tamano_de", "seeds", "idiomas", "subs", "pack",
                                     "proveedores", "fuente", "grupo", "necesita_subs", "audio", "subs_es", "tramo")},
                "hash": o["hash"], "subs_por": o.get("subs_por"), "raro": o["raro"], "pega": o.get("pega", ""), "dudoso": o["dudoso"], "equipo": version(o)[0]}

    async def mandar(self, x: dict, quiere: list | None = None, auto: bool = False, sustituye: str | None = None) -> dict:
        """A qBittorrent, si a quien lo pide le cabe. DownloadsError."""
        if not (de := QUIEN.get()):
            return await self.a_qbit(x, quiere, auto, sustituye)
        n = ocupa(x, quiere)
        if self.opts["telegram_libre"] and (libre := await self.qbit().libre()) is not None and libre - self.avisos.sin_medir() - n < self.opts["telegram_libre"] * GB:
            raise SinHueco("en el servidor queda poco sitio: ahora mismo no se puede descargar nada más")
        uso = self.avisos.reservar(de["id"], x["opcion"]["hash"], n)
        try:
            r = await self.a_qbit(x, quiere, auto, sustituye)
        except BaseException:
            self.avisos.soltar(de["id"], uso)
            raise
        self.fichas.d[x["opcion"]["hash"]].update(de=de["id"], de_nombre=de["nombre"])
        self.fichas.guardar()
        return r

    async def a_qbit(self, x: dict, quiere: list | None, auto: bool, sustituye: str | None) -> dict:
        """A qBittorrent. `quiere`: de un pack, solo esos [(temporada, episodio)]: lo termina gestor.py. DownloadsError."""
        h, existia = x["opcion"]["hash"], False
        x["anime"] = bool((await self.carpeta_de(x["titulo"]) or {}).get("anime"))
        x["aparte"] = await self.aparte(x["titulo"])
        if quiere:
            existia = any(t["hash"].lower() == h for t in await self.qbit().torrents())
        if existia:  # ya está, con otros episodios: se le piden estos también
            antes = self.fichas.d.get(h) or {}
            if de := QUIEN.get():  # un invitado no toca lo de los demás, ni pide dos veces lo mismo
                if antes.get("de") != de["id"] or {tuple(e) for e in quiere} <= {tuple(e) for e in antes.get("eps") or antes.get("quiere") or []}:
                    raise DownloadsError("ese torrent ya está en el servidor: elige otra opción")
            x["opcion"] = {**x["opcion"], "nombre": antes.get("nombre") or x["opcion"]["nombre"]}
            r = {"ok": True, "nombre": x["opcion"]["nombre"], "carpeta": carpeta(self.opts, x["titulo"], x["temporada"], x["anime"], x["aparte"])}
        else:
            antes = {}
            r = await anadir(self.qbit(), self.opts, x, parar=bool(quiere))
        if x["titulo"]["tipo"] == "series":
            self.carpetas.fijar(x["titulo"]["id"], x["aparte"])
        medio = self.fichas.d.get(sustituye) if sustituye != h else None
        primero = medio.get("sustituye") if medio else None
        self.fichas.apuntar(x, quiere, auto, (primero or sustituye) if sustituye != h else None, existia)
        self.fichas.d[h]["previsto"] = ocupa(x, quiere)
        if self.opts["plantilla"].strip() and x["titulo"]["tipo"] == "series":
            self.fichas.d[h]["nombrar"] = True  # al terminar, gestor.py
        self.fichas.guardar()
        if primero:  # iba a sustituir a otro y tampoco ha arrancado: fuera, y este releva al primero
            medio["sustituye"] = None
            await self.gestor.quitar(sustituye, True)
        if antes:
            self.fichas.d[h].update({k: antes.get(k) for k in ("eps", "archivos", "antes")}, videos=antes["videos"])
            self.fichas.guardar()
        return r

    async def llevar(self, t: dict, anime: bool) -> int:
        aparte = await self.aparte(t)
        de, a, n = carpeta(self.opts, t, None, not anime, aparte), carpeta(self.opts, t, None, anime, aparte), 0
        vivos = {x["hash"].lower() for x in await self.qbit().torrents()}
        for h, x in list(self.fichas.d.items()):
            if x["id"] != t["id"] or h not in vivos:
                continue
            donde, archivos = await self.qbit().archivos(h)
            donde = posixpath.normpath(donde)
            if donde != de and not donde.startswith(de + "/"):
                continue  # ya está, o lo ha puesto alguien en otro sitio
            nueva = a + donde[len(de):]
            if archivos and await self.post.ocupadas([posixpath.join(nueva, y["nombre"]) for y in archivos]):  # qBittorrent los pisaría
                raise PostError("en la otra carpeta ya hay archivos que se llaman igual")
            if subs := list(zip(self.post.anadidos(x, donde), self.post.anadidos(x, nueva))):  # qBittorrent no sabe de estos
                await self.ctx.ssh.run("; ".join(
                    f"mkdir -p -- {shlex.quote(posixpath.dirname(y))}; mv -n -- {shlex.quote(v)} {shlex.quote(y)}" for v, y in subs))
            await self.qbit().mover(h, nueva)
            n += 1
        self.biblio.olvidar()
        return n

    def leer_elegidas(self, t: dict, elegidas) -> dict[str, tuple[dict, list]]:
        """[{"opcion": código, "episodio": [6, 3]}] → por torrent, porque el mismo pack puede estar elegido para varios."""
        if not isinstance(elegidas, list):
            raise HTTPException(400, "episodios no válidos")
        out: dict[str, tuple[dict, list]] = {}
        for y in elegidas:
            x = self.opciones.get(y.get("opcion")) if isinstance(y, dict) and episodio_de_serie(t, y.get("episodio")) else None
            if not x:
                raise HTTPException(410, "alguna opción ha caducado: vuelve a elegir")
            if x["titulo"]["id"] != t["id"] or x["temporada"] != y["episodio"][0]:
                raise HTTPException(400, "esa opción es de otra cosa")
            out.setdefault(x["opcion"]["hash"], (x, []))[1].append(tuple(y["episodio"]))
        if out:
            self.qbit()
        return out

    async def mandar_elegidas(self, iid: str, por_hash: dict) -> list[str]:
        fallos = []
        for x, eps in por_hash.values():
            try:
                await self.mandar(dict(x), eps if x["opcion"]["pack"] else None, iid in self.seguidas.d)
                self.fichas.d[x["opcion"]["hash"]]["pedido"] = True  # no hace falta contarle que empieza
                self.seguidas.hecho(iid, eps)
            except DownloadsError as err:
                fallos.append(f"{', '.join(etiqueta(*e) for e in eps)}: {err}")
        return fallos

    def lanzar(self, nombre: str, coro_de) -> dict:
        for k in [k for k, j in self.tareas.items() if j.status != "running"][:max(0, len(self.tareas) - MAX_TAREAS)]:
            del self.tareas[k]
        tid, j = secrets.token_hex(4), Job(nombre)
        self.tareas[tid] = j
        t = asyncio.create_task(coro_de(j))
        self._vivas.add(t)
        t.add_done_callback(self._vivas.discard)
        return {"tarea": tid}
