import asyncio
import logging
import posixpath
import secrets
import shlex
from types import SimpleNamespace

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ... import auth
from ...apikeys import panel_only
from ...core import json_body
from ...jobs import Job
from ...ssh import SSHError
from . import PRUEBA, PRUEBA_RE
from .avisos import FUERA, GB, QUIEN, Avisos, SinHueco, gb, ocupa, portada
from .ayudas import AYUDAS, Ayudas, NekoBT, Subtitulos, SubsStremio
from .biblioteca import Biblioteca
from .cinemeta import IMDB_RE, TIPOS, Cinemeta, CinemetaError
from .descargas import SIN_QBIT, Carpetas, DownloadsError, Opciones, anadir, carpeta, parece_anime, subcarpetas
from .gestor import Gestor, Muertos
from .opensubtitles import OpenSubtitles, SubsError
from .parsers import FORMATOS, calidad, parecido, version
from .perfiles import ESPANOL, decidir, en_idiomas, marcar, por_pais
from .pool import Pool, ordenar, ordenar_solo
from .bot import ORDENES, Bot
from .proveedores import PLANTILLAS, ProveedorError, Proveedores
from .seguidas import MAX as MAX_SEGUIDAS, Seguidas, etiqueta
from .subtitulos import VIDEO, Post, PostError
from .titulos import marcar_raros, partir
from .tmdb import Tmdb, TmdbError

log = logging.getLogger("pocketpanel.medios")

MAX_TAREAS = 20
VARIOS = 3  # si faltan tantos episodios de una temporada, mejor un pack
NIVEL = {"480p": 1, "720p": 2, "1080p": 3, "2160p": 4}
META = "1080p"  # hasta dónde se mejora solo lo de una serie seguida sin versión elegida
TOPE = {720: 2, 1080: 3, 2160: 4, 0: 4}  # calidad_max, en NIVEL
MAX_EPISODIOS = 40  # de una temporada, al mirar cuántos tienen subtítulos


class MediosHook:
    def __init__(self, pool, post, gestor, seguidas, avisos, opts):
        self.pool, self.post, self.gestor, self.seguidas, self.avisos, self.opts = pool, post, gestor, seguidas, avisos, opts

    async def tick(self, n, now):
        caidos, series = await self.pool.vigilar(now), await self.seguidas.tick(now)
        otros = (caidos if self.opts["avisar"] else []) + (series if self.opts["avisar_series"] else []) + await self.gestor.tick(now)
        await self.post.tick(now)
        return [(a, "/#medios") for a in self.avisos.tick(otros)]


def setup(ctx) -> APIRouter:
    opts = ctx.cfg.mod("medios")
    http = httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=10))
    provs = Proveedores(ctx.cfg.data_dir)
    pool = Pool(provs, opts, http)
    cine = Cinemeta(http)
    tmdb = Tmdb(http, ctx.cfg.conn("tmdb").get("key") or "")
    claves = ctx.cfg.conn("opensubtitles")
    oss = OpenSubtitles(http, *(claves.get(k) or "" for k in ("key", "user", "pass")))
    ayudas = Ayudas(ctx.cfg.data_dir)
    subs = Subtitulos(oss, SubsStremio(http), ayudas)
    neko = NekoBT(http)
    post = Post(opts, ctx.cfg.data_dir, lambda: ctx.downloads_qbit, ctx.ssh, subs)
    biblio = Biblioteca(opts, ctx.ssh, a_medias=lambda: gestor.a_medias())
    seguidas = Seguidas(ctx.cfg.data_dir, lambda iid: cine.titulo("series", iid), lambda t: tengo_seguro(t), lambda i: atascados(i),
                        lambda *a, **k: poner(*a, **k), lambda *a: mejorables(*a))
    muertos = Muertos(ctx.cfg.data_dir)
    gestor = Gestor(opts, post, lambda: ctx.downloads_qbit, biblio, seguidas.devolver, seguidas.mirar_ya,
                    al_atascar=lambda h: relevar(h), muertos=muertos)
    avisos = Avisos(opts, ctx.cfg.data_dir, post, ctx.telegram, push_fin=not ctx.cfg.notify_downloads)
    opciones, carpetas = Opciones(), Carpetas(ctx.cfg.data_dir)
    tareas: dict[str, Job] = {}
    vivas: set[asyncio.Task] = set()  # asyncio solo guarda referencias débiles a las tareas
    ctx.medios = pool
    ctx.hooks.append(MediosHook(pool, post, gestor, seguidas, avisos, opts))
    ctx.busy_checks.append(lambda: "el Indexador está con una tarea" if any(j.status == "running" for j in tareas.values())
                           else None)
    ctx.key_notes["medios"] = {
        "note": "Buscar títulos, ver sus opciones, añadirlas a qBittorrent y ver esas descargas.",
        "write_warning": "Con cambios, una clave puede añadir descargas a qBittorrent (solo lo que salga de una "
                         "búsqueda). Los proveedores se manejan solo desde el panel."}
    r = APIRouter(prefix="/api/medios", dependencies=[Depends(auth.require_auth)])

    def lanzar(nombre: str, coro_de) -> dict:
        for k in [k for k, j in tareas.items() if j.status != "running"][:max(0, len(tareas) - MAX_TAREAS)]:
            del tareas[k]
        tid, j = secrets.token_hex(4), Job(nombre)
        tareas[tid] = j
        t = asyncio.create_task(coro_de(j))
        vivas.add(t)
        t.add_done_callback(vivas.discard)
        return {"tarea": tid}

    async def titulo_de(tipo: str, iid: str) -> dict:
        if tipo not in TIPOS or not IMDB_RE.match(iid):
            raise HTTPException(400, "título no válido")
        try:
            return await cine.titulo(tipo, iid)
        except CinemetaError as e:
            raise HTTPException(502, str(e))

    def idiomas_de(pedido) -> set[str]:
        """Los idiomas que se quieren ver: los de los ajustes o, de ellos, el que se pida («es» incluye el latino)."""
        mios = set(opts["idiomas"])
        if not pedido:
            return mios
        uno = mios & (ESPANOL if pedido == "es" else {pedido}) if isinstance(pedido, str) else None
        if not uno:
            raise HTTPException(400, "ese idioma no está entre los de los ajustes del Indexador")
        return uno

    async def info_de(t: dict) -> dict | None:
        """El idioma original y si es anime. Lo dice TMDB si hay clave y, si no, se deduce del país."""
        info = None
        if tmdb.clave:
            try:
                info = await tmdb.original(t["tipo"], t["id"])
            except TmdbError:
                pass
        return info or por_pais(t)

    async def carpeta_de(t: dict) -> dict | None:
        """En cuál va un título: {"anime": None si no está claro, "nombres": [la normal, la de anime]}. None: no se separan."""
        nombres = subcarpetas(opts, t["tipo"])
        if not nombres[1]:
            return None
        return {"anime": carpetas.d[t["id"]] if t["id"] in carpetas.d else parece_anime(t, await info_de(t)), "nombres": nombres}

    async def con_carpeta(t: dict, pedida=None) -> None:
        """Antes de bajar algo que se pide a mano: si no está claro dónde va, hace falta que lo diga (`pedida`)."""
        if not (c := await carpeta_de(t)) or c["anime"] is not None:
            return
        if pedida not in ("normal", "anime"):
            raise HTTPException(409, f"no está claro si «{t['titulo']}» es anime: elige antes la carpeta, {' o '.join(c['nombres'])}")
        carpetas.poner(t["id"], pedida == "anime")

    async def perfil_de(t: dict, pedido: str = "") -> dict:
        """Si un título interesa doblado o en versión original, por su idioma y por el que se pide."""
        info = await info_de(t)
        auto, motivo = decidir(info, opts["idiomas"])
        return {"id": ("doblaje" if pedido in ESPANOL else "vos") if pedido else auto, "motivo": motivo,
                "idioma_original": info["idioma"] if info else None, "anime": bool(info and info["anime"])}

    async def preguntar(tipo: str, vid: str, t: dict, perfil: dict, esperar: bool = False) -> tuple[list, list]:
        """(opciones ya clasificadas, qué ha hecho cada proveedor)."""
        async def sabido():
            return await neko.de(t["titulo"]) if perfil["anime"] and "nekobt" in ayudas.on else {}
        (todas, quien), s = await asyncio.gather(pool.buscar(tipo, vid, esperar), sabido())
        todas = [o for o in todas if o["hash"] not in muertos]  # nadie los comparte
        neko.aplicar(todas, s)
        marcar(todas, perfil["id"], perfil["idioma_original"])
        marcar_raros(todas, [t["titulo"]])
        return todas, quien

    async def tengo(t: dict) -> bool | set:
        """Lo que ya hay de un título o está en camino. Serie: {(temporada, episodio)}."""
        hay, bajando = await biblio.de(t), post.bajando(t["id"])
        if t["tipo"] == "movie":
            return hay or bool(bajando)
        eps = {s["temporada"]: [e["episodio"] for e in s["episodios"] if e["emitido"]] for s in t.get("temporadas", [])}
        return hay | {(s, n) for s, e in bajando for n in ([e] if e is not None else eps.get(s, []))}

    async def tengo_seguro(t: dict) -> set:
        """Para bajar sin preguntar: si no se ha podido mirar lo que hay, no se baja nada."""
        hay = await tengo(t)
        if not biblio.leida:
            raise DownloadsError("no se puede leer la carpeta de descargas en el servidor")
        return hay

    async def que_falta(t: dict, temporada) -> list[int]:
        """Los episodios emitidos de una temporada que no están ni vienen de camino."""
        hay = await tengo(t) if t["tipo"] == "series" else ()
        return [e["episodio"] for s in t.get("temporadas", []) if s["temporada"] == temporada for e in s["episodios"]
                if e["emitido"] and (temporada, e["episodio"]) not in hay]

    async def ya_esta(t: dict, temporada, episodio) -> bool:
        hay = await tengo(t)
        if isinstance(hay, bool):
            return hay
        eps = [episodio] if episodio is not None else [e["episodio"] for s in t["temporadas"] if s["temporada"] == temporada
                                                       for e in s["episodios"] if e["emitido"]]
        return bool(eps) and all((temporada, e) in hay for e in eps)

    async def mandar(x: dict, quiere: list | None = None, auto: bool = False, sustituye: str | None = None) -> dict:
        """A qBittorrent, si a quien lo pide le cabe. DownloadsError."""
        if not (de := QUIEN.get()):
            return await a_qbit(x, quiere, auto, sustituye)
        n = ocupa(x, quiere)
        if opts["telegram_libre"] and (libre := await qbit().libre()) is not None and libre - avisos.sin_medir() - n < opts["telegram_libre"] * GB:
            raise SinHueco("en el servidor queda poco sitio: ahora mismo no se puede descargar nada más")
        uso = avisos.reservar(de["id"], x["opcion"]["hash"], n)
        try:
            r = await a_qbit(x, quiere, auto, sustituye)
        except BaseException:
            avisos.soltar(de["id"], uso)
            raise
        post.d[x["opcion"]["hash"]].update(de=de["id"], de_nombre=de["nombre"])
        post.guardar()
        return r

    async def a_qbit(x: dict, quiere: list | None, auto: bool, sustituye: str | None) -> dict:
        """A qBittorrent. `quiere`: de un pack, solo esos [(temporada, episodio)]: lo termina gestor.py. DownloadsError."""
        h, existia = x["opcion"]["hash"], False
        x["anime"] = bool((await carpeta_de(x["titulo"]) or {}).get("anime"))
        if quiere:
            existia = any(t["hash"].lower() == h for t in await qbit().torrents())
        if existia:  # ya está, con otros episodios: se le piden estos también
            antes = post.d.get(h) or {}
            if de := QUIEN.get():  # un invitado no toca lo de los demás, ni pide dos veces lo mismo
                if antes.get("de") != de["id"] or {tuple(e) for e in quiere} <= {tuple(e) for e in antes.get("eps") or antes.get("quiere") or []}:
                    raise DownloadsError("ese torrent ya está en el servidor: elige otra opción")
            x["opcion"] = {**x["opcion"], "nombre": antes.get("nombre") or x["opcion"]["nombre"]}
            r = {"ok": True, "nombre": x["opcion"]["nombre"], "carpeta": carpeta(opts, x["titulo"], x["temporada"], x["anime"])}
        else:
            antes = {}
            r = await anadir(qbit(), opts, x, parar=bool(quiere))
        medio = post.d.get(sustituye) if sustituye != h else None
        primero = medio.get("sustituye") if medio else None
        post.apuntar(x, quiere, auto, (primero or sustituye) if sustituye != h else None, existia)
        if opts["plantilla"].strip() and x["titulo"]["tipo"] == "series":
            post.d[h]["nombrar"] = True  # al terminar, gestor.py
            post.guardar()
        if primero:  # iba a sustituir a otro y tampoco ha arrancado: fuera, y este releva al primero
            medio["sustituye"] = None
            await gestor.quitar(sustituye, True)
        if antes:
            post.d[h].update({k: antes.get(k) for k in ("eps", "archivos", "antes")}, videos=antes["videos"])
            post.guardar()
        return r

    async def poner(t: dict, temporada: int, episodios: list[int], idioma: str = "", edad: float = 9e9, malos=(),
                    sustituye: str | None = None, dudosas: bool = False, como: dict | None = None, mejora: tuple | None = None) -> dict | None:
        """Elige sin preguntar la mejor opción del primero de esos episodios y la manda. Si es un pack, se bajan de él solo los
        que se piden. `dudosas`: valen también las que no dicen en qué idioma están. `como`: la versión elegida al seguirla;
        si aún no está, vale otra, mejor de su misma calidad. `mejora`: (equipo, calidad) de lo que ya se tiene, y entonces solo
        vale algo mejor (`mejorables`); con un tercero, "sin_es", vale cualquiera que se oiga seguro en español. None: no hay ninguna que valga."""
        if not ctx.downloads_qbit or not provs.activos():
            return None
        try:
            mios = idiomas_de(idioma)
        except HTTPException:  # ya no está en los ajustes
            idioma, mios = "", idiomas_de("")
        perfil = await perfil_de(t, idioma)
        seguro = perfil["id"] == "vos" and edad < 86400  # el primer día, solo si consta que trae subtítulos
        ep = episodios[0]
        todas, _ = await preguntar("series", f"{t['id']}:{temporada}:{ep}", t, perfil, esperar=True)
        tope = max(TOPE.get(opts["calidad_max"], 4), NIVEL.get(como and como["calidad"], 0))  # la elegida a mano, aunque pase
        valen = [o for o in ordenar_solo(en_idiomas(todas, mios), len(episodios) >= VARIOS)
                 if o["hash"] not in malos and NIVEL.get(o["calidad"], 0) <= tope]
        o = None
        if como:
            suya = [o for o in valen if version(o) == (como["equipo"], como["calidad"])]
            o = max(suya, key=lambda o: parecido(o["nombre"], como["nombre"]), default=None)
            valen.sort(key=lambda o: o["calidad"] != como["calidad"])
        if mejora:
            valen = [x for x in valen if not x["dudoso"]]  # para cambiarlo, que sea seguro
        if mejora and mejora[2:] == ("sin_es",):  # se oye en otro idioma: vale cualquiera en español, de la calidad que sea
            o = o if o and not o["pack"] and o["grupo"] in ("castellano", "latino", "doblaje") and not o["dudoso"] else None
            valen = [x for x in valen if not x["pack"] and x["grupo"] in ("castellano", "latino", "doblaje")]
        elif mejora:
            tiene, quiere = NIVEL.get(mejora[1], 0), NIVEL.get(como["calidad"], 0) if como else min(NIVEL[META], tope)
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
        await mandar({"opcion": o, "titulo": t, "temporada": temporada, "episodio": ep, "perfil": perfil},
                     [(temporada, n) for n in suyos] if o["pack"] else None, True, sustituye)
        if mejora:
            post.d[o["hash"]]["mejora"] = True
            post.guardar()
        return {"nombre": o["nombre"], "episodios": suyos, "necesita_subs": o["necesita_subs"]}

    async def relevar(h: str) -> None:
        """Uno pedido a mano lleva una hora sin bajar nada: se cambia por otro igual (mismo idioma, seguro, y si era un pack,
        otro pack) de la calidad más parecida. El viejo se quita cuando el nuevo empieza a bajar (gestor.py)."""
        x = post.d.get(h)
        if not x or x["estado"] != "bajando" or not ctx.downloads_qbit:
            return
        try:
            t = await cine.titulo(x["tipo"], x["id"])
            perfil = await perfil_de(t)
            perfil["id"] = x.get("perfil") or perfil["id"]
            temporada, vid = x["temporada"], x["id"]
            if x["tipo"] == "series":
                eps = x.get("quiere") or x.get("eps")
                ep = x["episodio"] if x["episodio"] is not None else eps[0][1] if eps else next(
                    (s["episodios"][0]["episodio"] for s in t["temporadas"] if s["temporada"] == temporada and s["episodios"]), 1)
                vid = f"{x['id']}:{temporada}:{ep}"
            todas, _ = await preguntar(x["tipo"], vid, t, perfil, esperar=True)
            malos, nivel = {*x.get("malos", []), h}, NIVEL.get(calidad(x["nombre"]) or "", 0)
            valen = [o for o in ordenar_solo(todas, bool(x["pack"])) if o["hash"] not in malos and o["grupo"] == x["grupo"]
                     and not o["dudoso"] and o["pack"] == x["pack"]]
            valen.sort(key=lambda o: abs(NIVEL.get(o["calidad"], 0) - nivel))  # sort estable: dentro, el orden de siempre
            if not valen:
                x["detalle"] = "no arranca y no hay otra opción igual: elige otra"
                post.guardar()
                gestor.avisos.append(f"{post.titulo(x)}: no arranca y no hay otra opción igual. Puedes elegir otra en el Indexador")
                return
            o = valen[0]
            await a_qbit({"opcion": o, "titulo": t, "temporada": temporada, "episodio": x["episodio"], "perfil": perfil},
                         [tuple(e) for e in x["quiere"]] if o["pack"] and x.get("quiere") else None, False, h)
            post.d[o["hash"]].update(malos=sorted(malos)[-10:], **{k: x[k] for k in ("de", "de_nombre", "pedido") if k in x})
            post.guardar()
            gestor.avisos.append(f"{post.titulo(x)}: no arrancaba, nadie lo comparte. Lo cambio por «{o['nombre']}»")
        except (DownloadsError, CinemetaError, HTTPException, KeyError) as e:
            log.info("relevo de %s: %s", h, e)

    async def atascados(iid: str) -> list[tuple[str, list]]:
        """Los que eligió una serie seguida y no avanzan, si aún no han terminado ningún episodio."""
        out = []
        con_relevo = {x.get("sustituye") for x in post.d.values() if x["estado"] == "bajando"}  # ya se les ha puesto otro
        for h, x in list(post.d.items()):
            if h not in con_relevo and x["id"] == iid and x["estado"] == "bajando" and x.get("auto") and x.get("parado"):
                _, archivos = await qbit().archivos(h)
                if not any(a["bajado"] and VIDEO.search(a["nombre"]) for a in archivos):
                    out.append((h, [tuple(e) for e in x.get("eps") or x["quiere"]]))
        return out

    async def mejorables(iid: str, como: dict | None) -> list[tuple[str, tuple, tuple]]:
        """De una serie seguida, los capítulos sueltos que se eligieron solos y no son de la versión elegida (o, sin ella, no
        llegan a META): [(hash, (temporada, episodio), (equipo, calidad))]."""
        out, hay = [], {t["hash"].lower() for t in await qbit().torrents()} if ctx.downloads_qbit else set()
        con_relevo = {x.get("sustituye") for x in post.d.values() if x["estado"] == "bajando"}
        for h, x in post.d.items():
            if (h not in hay or x["id"] != iid or not x.get("auto") or x.get("pedido") or x.get("sustituye") or h in con_relevo
                    or x["estado"] in FUERA or x["pack"] or len(x.get("eps") or []) != 1):
                continue
            v = version({"nombre": x["nombre"], "calidad": calidad(x["nombre"]), "fuente": ""})
            if x.get("sin_es"):
                out.append((h, tuple(x["eps"][0]), (*v, "sin_es")))
            elif v != (como["equipo"], como["calidad"]) if como else 0 < NIVEL.get(v[1], 0) < min(NIVEL[META], TOPE.get(opts["calidad_max"], 4)):
                out.append((h, tuple(x["eps"][0]), v))
        return out

    def qbit():
        if not ctx.downloads_qbit:
            raise HTTPException(409, SIN_QBIT)
        return ctx.downloads_qbit

    def publica(o: dict, t: dict, temporada, episodio, perfil: dict) -> dict:
        """Una opción como la ven la app y el bot: con su código, sin los trackers."""
        return {"opcion": opciones.guardar(o, t, temporada, episodio, perfil),
                **{k: o[k] for k in ("nombre", "calidad", "tamano", "tamano_de", "seeds", "idiomas", "subs", "pack",
                                     "proveedores", "fuente", "grupo", "necesita_subs", "audio", "subs_es", "tramo")},
                "hash": o["hash"], "subs_por": o.get("subs_por"), "raro": o["raro"], "dudoso": o["dudoso"], "equipo": version(o)[0]}

    # ---------- buscar y descargar (también con una clave de API) ----------

    @r.get("/buscar")
    async def buscar(q: str, tipo: str = "todo"):
        q = " ".join(q.split())
        if not 1 <= len(q) <= 100:
            raise HTTPException(400, "escribe qué buscas (hasta 100 caracteres)")
        if tipo not in (*TIPOS, "todo"):
            raise HTTPException(400, "tipo tiene que ser movie, series o todo")
        return await alternar(cine.buscar(t, q) for t in (TIPOS if tipo == "todo" else (tipo,)))

    async def alternar(pedidos) -> dict:
        res = await asyncio.gather(*pedidos, return_exceptions=True)
        bien = [x for x in res if not isinstance(x, BaseException)]
        if not bien:
            raise HTTPException(502, str(res[0]) if isinstance(res[0], CinemetaError) else "Cinemeta no responde")
        # Las dos listas, alternadas: lo mejor de cada una queda arriba
        return {"resultados": [x[i] for i in range(max(map(len, bien))) for x in bien if i < len(x)]}

    @r.get("/populares")
    async def populares(tipo: str = "todo"):
        """Lo más visto ahora mismo según Cinemeta, para no empezar con la pantalla vacía."""
        if tipo not in (*TIPOS, "todo"):
            raise HTTPException(400, "tipo tiene que ser movie, series o todo")
        return await alternar(cine.populares(t) for t in (TIPOS if tipo == "todo" else (tipo,)))

    @r.get("/titulo/{tipo}/{iid}")
    async def titulo(tipo: str, iid: str):
        t = await titulo_de(tipo, iid)
        return {**t, "carpeta": await carpeta_de(t)}

    @r.put("/carpeta/{tipo}/{iid}")
    @panel_only
    async def elegir_carpeta(tipo: str, iid: str, request: Request):
        """{"anime": true | false}. Lo que ya se haya bajado de ese título se lleva también."""
        anime = (await json_body(request)).get("anime")
        t = await titulo_de(tipo, iid)
        if not isinstance(anime, bool) or not subcarpetas(opts, tipo)[1]:
            raise HTTPException(400, "no válido")
        carpetas.poner(iid, anime)
        movidas = 0
        if ctx.downloads_qbit:
            try:
                movidas = await llevar(t, anime)
            except (DownloadsError, PostError, SSHError) as e:
                raise HTTPException(502, f"lo próximo irá a esa carpeta, pero no se ha podido mover lo que ya hay: {e}")
        return {"carpeta": await carpeta_de(t), "movidas": movidas}

    async def llevar(t: dict, anime: bool) -> int:
        de, a, n = carpeta(opts, t, None, not anime), carpeta(opts, t, None, anime), 0
        vivos = {x["hash"].lower() for x in await qbit().torrents()}
        for h, x in list(post.d.items()):
            if x["id"] != t["id"] or h not in vivos:
                continue
            donde, archivos = await qbit().archivos(h)
            donde = posixpath.normpath(donde)
            if donde != de and not donde.startswith(de + "/"):
                continue  # ya está, o lo ha puesto alguien en otro sitio
            nueva = a + donde[len(de):]
            if archivos and await post.ocupadas([posixpath.join(nueva, y["nombre"]) for y in archivos]):  # qBittorrent los pisaría
                raise PostError("en la otra carpeta ya hay archivos que se llaman igual")
            if subs := list(zip(post.anadidos(x, donde), post.anadidos(x, nueva))):  # qBittorrent no sabe de estos
                await ctx.ssh.run("; ".join(
                    f"mkdir -p -- {shlex.quote(posixpath.dirname(y))}; mv -n -- {shlex.quote(v)} {shlex.quote(y)}" for v, y in subs))
            await qbit().mover(h, nueva)
            n += 1
        biblio.olvidar()
        return n

    @r.get("/opciones")
    async def ver_opciones(tipo: str, id: str, temporada: int | None = None, episodio: int | None = None,
                           limite: int = 5, idioma: str = "", todos: bool = False, packs: bool = True,
                           esperar: bool = False):
        """Película: tipo e id. Episodio: además, temporada y episodio. Temporada entera: sin episodio.
        idioma: solo las que se oyen en ese (uno de los de los ajustes). todos: también las de otros idiomas.
        packs: al pedir un episodio, si salen también las temporadas completas. esperar: si un proveedor está en su límite por
        minuto, se espera a que se pueda en vez de ir sin él."""
        mios = idiomas_de(idioma)
        t = await titulo_de(tipo, id)
        vid, entera = id, False
        if tipo == "series":
            temp = next((x for x in t["temporadas"] if x["temporada"] == temporada), None)
            if not temp:
                raise HTTPException(404, "esa temporada no existe")
            entera = episodio is None
            ep = temp["episodios"][0]["episodio"] if entera else episodio
            if not any(x["episodio"] == ep for x in temp["episodios"]):
                raise HTTPException(404, "ese episodio no existe")
            vid = f"{id}:{temporada}:{ep}"
        else:
            temporada = episodio = None
        if not provs.activos():
            raise HTTPException(409, "no hay ningún proveedor activo: elige de dónde buscar en Indexador → Proveedores")
        perfil = await perfil_de(t, idioma)
        todas, quien = await preguntar(tipo, vid, t, perfil, esperar)
        if entera:
            emitidos = sum(e["emitido"] for e in temp["episodios"])  # «E01-03» no es la temporada, salvo que no haya más
            todas = [o for o in todas if o["pack"] and (not o["tramo"] or o["tramo"][1] - o["tramo"][0] + 1 >= emitidos)]
        ven = todas if todos else en_idiomas(todas, mios)
        n_packs = 0 if entera or tipo == "movie" else sum(bool(o["pack"]) for o in ven)
        if not packs and not entera and tipo == "series":
            todas, ven = ([o for o in x if not o["pack"]] for x in (todas, ven))
        otros = len(todas) - len(en_idiomas(todas, mios))

        def mia(o) -> bool:
            x = post.d.get(o["hash"])
            return bool(x) and x["id"] == id and x["estado"] not in FUERA and (
                tipo == "movie" or entera or [temporada, episodio] in [list(e) for e in x.get("eps") or x.get("quiere") or []])
        ven = [o for o in ven if o["seeds"] != 0 or mia(o)]  # sin nadie que lo comparta no se puede bajar
        # La que ya se tiene, delante: así se ve aunque no esté entre las mejores
        mejores = sorted(ordenar(ven, prefiere_pack=entera), key=lambda o: not mia(o))[:max(1, min(limite, 50))]
        return {"titulo": {k: t[k] for k in ("id", "tipo", "titulo", "anio")}, "temporada": temporada,
                "episodio": episodio, "perfil": perfil, "carpeta": await carpeta_de(t), "total": len(ven), "packs": n_packs, "otros_idiomas": otros,
                "idiomas": opts["idiomas"], "proveedores": quien,
                "tengo": await ya_esta(t, temporada, episodio), "faltan": await que_falta(t, temporada),
                "emitidos": next((sum(e["emitido"] for e in s["episodios"]) for s in t.get("temporadas", []) if s["temporada"] == temporada), 0),
                "opciones": [publica(o, t, temporada, episodio, perfil) for o in mejores]}

    @r.get("/tengo")
    async def lo_que_tengo(ids: str):
        """Qué hay ya en el servidor, o en camino, de los títulos que se han enseñado: {id: true | {temporada: [episodios]}}.
        Solo salen aquellos de los que hay algo."""
        out = {}
        for iid in dict.fromkeys(ids.split(",")[:60]):
            t = cine.vistos.get(iid)
            hay = await tengo(t) if t else None
            if isinstance(hay, set):
                por_temp: dict[int, list] = {}
                for s, e in sorted(hay):
                    por_temp.setdefault(s, []).append(e)
                hay = por_temp
            if hay:
                out[iid] = hay
        return out

    @r.get("/seguidas")
    async def ver_seguidas():
        return {"series": seguidas.vista()}

    def episodio_de_serie(t: dict, e) -> bool:
        return (isinstance(e, list) and len(e) == 2 and all(type(n) is int for n in e)
                and any(x["temporada"] == e[0] and y["episodio"] == e[1] for x in t["temporadas"] for y in x["episodios"]))

    def leer_elegidas(t: dict, elegidas) -> dict[str, tuple[dict, list]]:
        """[{"opcion": código, "episodio": [6, 3]}] → por torrent, porque el mismo pack puede estar elegido para varios."""
        if not isinstance(elegidas, list):
            raise HTTPException(400, "episodios no válidos")
        out: dict[str, tuple[dict, list]] = {}
        for y in elegidas:
            x = opciones.get(y.get("opcion")) if isinstance(y, dict) and episodio_de_serie(t, y.get("episodio")) else None
            if not x:
                raise HTTPException(410, "alguna opción ha caducado: vuelve a elegir")
            if x["titulo"]["id"] != t["id"] or x["temporada"] != y["episodio"][0]:
                raise HTTPException(400, "esa opción es de otra cosa")
            out.setdefault(x["opcion"]["hash"], (x, []))[1].append(tuple(y["episodio"]))
        if out:
            qbit()
        return out

    async def mandar_elegidas(iid: str, por_hash: dict) -> list[str]:
        fallos = []
        for x, eps in por_hash.values():
            try:
                await mandar(dict(x), eps if x["opcion"]["pack"] else None, iid in seguidas.d)
                post.d[x["opcion"]["hash"]]["pedido"] = True  # no hace falta contarle que empieza
                seguidas.hecho(iid, eps)
            except DownloadsError as err:
                fallos.append(f"{', '.join(etiqueta(*e) for e in eps)}: {err}")
        return fallos

    @r.put("/seguidas/{iid}")
    @panel_only
    async def seguir(iid: str, request: Request):
        """{"temporadas": [6], "nuevas": también las que salgan, "faltan": también lo ya emitido que no se tiene, "idioma",
        "carpeta": "normal" o "anime", si no está claro cuál es, "como": la versión, {"equipo", "calidad", "nombre"}, "elegidas": [{"opcion": código, "episodio": [6, 3]}] para
        mandarlas ya, "omitidos": [[6, 4]]}. Lo que falte y no vaya en elegidas ni en omitidos se busca solo."""
        b = await json_body(request)
        temporadas, nuevas, idioma = b.get("temporadas"), b.get("nuevas") is True, b.get("idioma") or ""
        idiomas_de(idioma)
        t = await titulo_de("series", iid)
        existen = [x["temporada"] for x in t["temporadas"]]
        if not isinstance(temporadas, list) or any(type(n) is not int or n not in existen for n in temporadas):
            raise HTTPException(400, "esas temporadas no existen")
        if not temporadas and not nuevas:
            raise HTTPException(400, "elige al menos una temporada")
        if iid not in seguidas.d and len(seguidas.d) >= MAX_SEGUIDAS:
            raise HTTPException(400, f"ya sigues {MAX_SEGUIDAS} series")
        como = b.get("como")
        if como is not None and not (isinstance(como, dict) and all(isinstance(como.get(k), str) and len(como[k]) <= 300 for k in ("equipo", "calidad", "nombre"))):
            raise HTTPException(400, "como no es válido")
        omitidos = b.get("omitidos") or []
        if not isinstance(omitidos, list) or not all(episodio_de_serie(t, e) for e in omitidos):
            raise HTTPException(400, "episodios no válidos")
        por_hash = leer_elegidas(t, b.get("elegidas") or [])
        await con_carpeta(t, b.get("carpeta"))
        seguidas.seguir(t, list(set(temporadas)), nuevas, idioma, b.get("faltan") is True,
                        como and {k: como[k] for k in ("equipo", "calidad", "nombre")}, omitidos)
        seguidas.esperar(iid)
        fallos = await mandar_elegidas(iid, por_hash)
        seguidas.mirar_ya(iid)
        seguidas.empezar(seguidas.clock())  # lo demás, sin esperar a la próxima vuelta
        return {"ok": True, "fallos": fallos}

    @r.delete("/seguidas/{iid}")
    @panel_only
    async def dejar(iid: str):
        if not seguidas.dejar(iid):
            raise HTTPException(404, "no sigues esa serie")
        return {"ok": True}

    @r.get("/hay-subtitulos")
    async def hay_subtitulos(tipo: str, id: str, temporada: int | None = None, episodio: int | None = None):
        """Si OpenSubtitles tiene subtítulos en español: {"hay", "de"} en episodios (1 y 1 si es uno o una película)."""
        t = await titulo_de(tipo, id)
        if not subs.clave:
            return {"activo": False, "hay": 0, "de": 0, "solos": False}
        eps = [None]
        if tipo == "series":
            temp = next((x for x in t["temporadas"] if x["temporada"] == temporada), None)
            eps = [e["episodio"] for e in temp["episodios"] if e["emitido"] and episodio in (None, e["episodio"])] if temp else []
            if not eps:
                raise HTTPException(404, "ese episodio no existe o no se ha emitido")
        eps = eps[:MAX_EPISODIOS]
        try:
            return {"activo": True, "hay": await subs.cuantos(id, temporada, eps), "de": len(eps), "solos": opts["subtitulos"]}
        except SubsError as e:
            raise HTTPException(502, str(e))

    @r.post("/anadir")
    async def anadir_opcion(request: Request):
        """{"opcion": código, "pack": true si ya se ha confirmado que baja entero, "solo": de un pack, "este" episodio o los que
        "faltan" de la temporada, "cambiar": el hash de la descarga a la que sustituye (solo desde el panel: la quita), "carpeta": "normal" o "anime", si no está claro cuál es}."""
        b = await json_body(request)
        if b.get("cambiar") is not None and getattr(request.state, "api_key", None):
            raise HTTPException(403, "una clave no puede quitar descargas: cámbiala desde el panel")
        return await pedir_opcion(b)

    async def pedir_opcion(b: dict) -> dict:
        x = opciones.get(b.get("opcion"))
        if not x:
            raise HTTPException(410, "esa opción ha caducado: vuelve a buscar")
        peli, solo, viejo = x["titulo"]["tipo"] == "movie", b.get("solo"), b.get("cambiar")
        if solo not in (None, "este", "faltan") or solo and (peli or not x["opcion"]["pack"]) or solo == "este" and x["episodio"] is None:
            raise HTTPException(400, "solo no es válido para esa opción")
        if viejo is not None and (not isinstance(viejo, str) or (post.d.get(viejo) or {}).get("id") != x["titulo"]["id"]):
            raise HTTPException(404, "la descarga que hay que cambiar ya no está")
        quiere = [(x["temporada"], n) for n in ([x["episodio"]] if solo == "este" else await que_falta(x["titulo"], x["temporada"]))] if solo else None
        if solo and not quiere:
            raise HTTPException(409, "no falta ningún episodio de esa temporada")
        if not solo and x["opcion"]["pack"] and (peli or x["episodio"] is not None) and b.get("pack") is not True:
            raise HTTPException(409, f"es un pack: se descargaría entero, no solo {'esa película' if peli else 'ese episodio'}. "
                                     "Confírmalo con pack=true, o pide solo=este")
        await con_carpeta(x["titulo"], b.get("carpeta"))
        try:
            return await mandar(dict(x), quiere, sustituye=viejo)
        except DownloadsError as e:
            raise HTTPException(502, str(e))

    async def por_episodios(j: Job, t: dict, temporada: int, eps: list[int], idioma: str):
        total, mal = len(eps), []
        try:
            while eps:
                try:
                    x = await poner(t, temporada, eps, idioma, dudosas=True)
                    error = "no hay ninguna opción con seeds en tus idiomas y hasta la calidad máxima"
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

    @r.post("/temporada")
    async def temporada_entera(request: Request):
        """Lo que falte de una temporada, eligiendo la mejor opción de cada episodio. {"id", "temporada", "idioma", "carpeta"}.
        Con "elegidas" (como en /seguidas), solo esas: {"ok", "fallos"}."""
        return await pedir_temporada(await json_body(request))

    async def pedir_temporada(b: dict) -> dict:
        idiomas_de(b.get("idioma"))
        qbit()
        t = await titulo_de("series", str(b.get("id") or ""))
        temp = next((x for x in t["temporadas"] if x["temporada"] == b.get("temporada")), None)
        eps = [e for e in temp["episodios"] if e["emitido"]] if temp else []
        if not eps:
            raise HTTPException(404, "esa temporada no existe o no se ha emitido")
        if b.get("elegidas"):
            por_hash = leer_elegidas(t, b["elegidas"])
            await con_carpeta(t, b.get("carpeta"))
            return {"ok": True, "fallos": await mandar_elegidas(t["id"], por_hash)}
        if not provs.activos():
            raise HTTPException(409, "no hay ningún proveedor activo: elige de dónde buscar en Indexador → Proveedores")
        hay = await tengo(t)
        eps = [e for e in eps if (temp["temporada"], e["episodio"]) not in hay] or eps  # si está entera, es que la quiere otra vez
        nombre = f"{t['titulo']} T{temp['temporada']}"
        if any(j.status == "running" and j.name == nombre for j in tareas.values()):
            raise HTTPException(409, "ya se está añadiendo esa temporada")
        await con_carpeta(t, b.get("carpeta"))
        return lanzar(nombre, lambda j: por_episodios(j, t, temp["temporada"], [e["episodio"] for e in eps], b.get("idioma") or ""))

    @r.get("/descargas")
    async def descargas():
        """Por título: lo que se está bajando, lo bajado y las series que se siguen. Los torrents de la categoría que no se
        añadieron desde aquí van sin id."""
        try:
            ts = await qbit().torrents(category=opts["categoria"])
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        out: dict[str, dict] = {}
        for t in ts:
            h = t["hash"].lower()
            x = post.d.get(h) or {}
            k = x.get("id") or h
            v = out.setdefault(k, {"id": x.get("id"), "tipo": x.get("tipo"), "titulo": x.get("titulo") or partir(t["name"])[0].capitalize() or t["name"],
                                   "anio": x.get("anio"), "poster": portada(x), "siguiendo": None, "descargas": []})
            eps = x.get("eps") or x.get("quiere") or ([[x["temporada"], x["episodio"]]] if x.get("episodio") is not None and not x.get("pack") else None)
            v["descargas"].append({**{c: t.get(c) for c in ("name", "progress", "state", "paused", "done", "dl", "eta", "size")}, "hash": h,
                                   "eligiendo": not x.get("elegido", True), "parado": bool(x.get("parado")), "auto": bool(x.get("auto")), "sustituye": x.get("sustituye"),
                                   "cambia": gestor.cambia(t) if x.get("auto") and not x.get("parado") else gestor.relevo(t, x),
                                   "temporada": x.get("temporada"), "episodios": eps, "pack": x.get("pack"), "subs": post.vista(h),
                                   "version": version({"nombre": t["name"], "calidad": calidad(t["name"]), "fuente": ""})})
        for s in seguidas.vista():
            v = out.setdefault(s["id"], {"id": s["id"], "tipo": "series", "titulo": s["titulo"], "anio": None, "poster": portada(s), "descargas": []})
            v["siguiendo"] = {c: s[c] for c in ("idioma", "temporadas", "nuevas", "proximo", "buscando", "como")}
        # Primero lo que baja, luego lo que se sigue, luego lo demás (lo último añadido, antes)
        return {"idiomas": opts["idiomas"], "titulos": sorted(out.values(), key=lambda v: 0 if any(not d["done"] for d in v["descargas"]) else 1 if v["siguiendo"] else 2)}

    async def suya(h: str) -> str:
        """Solo se tocan las de la categoría de este módulo."""
        try:
            if any(t["hash"].lower() == h for t in await qbit().torrents(category=opts["categoria"])):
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
            await qbit().set_paused(await suya(h), pausa)
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        return {"ok": True}

    @r.delete("/descargas/{h}")
    @panel_only
    async def quitar_descarga(h: str, archivos: bool = False):
        """Quitarla de qBittorrent y, con archivos=true, borrar lo que haya bajado."""
        try:
            await gestor.quitar(await suya(h), archivos)
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        return {"ok": True}

    @r.post("/subtitulos")
    async def subtitulos(request: Request):
        """Volver a mirar los subtítulos de una descarga terminada. {"hash"}."""
        b = await json_body(request)
        if not post.repetir(str(b.get("hash") or "").lower()):
            raise HTTPException(404, "esa descarga no se ha hecho desde aquí o no ha terminado")
        return {"ok": True}

    @r.get("/tareas/{tid}")
    async def tarea(tid: str):
        if tid not in tareas:
            raise HTTPException(404, "esa tarea ya no existe")
        return tareas[tid].view()

    async def opciones_bot(tipo, iid, temporada, episodio, idioma, todos):
        return await ver_opciones(tipo, iid, temporada, episodio, limite=5, idioma=idioma, todos=todos)

    async def descargas_bot() -> dict:
        d, de = await descargas(), QUIEN.get()
        if de:  # solo lo suyo
            for v in d["titulos"]:
                v.update(siguiendo=None, descargas=[x for x in v["descargas"] if (post.d.get(x["hash"]) or {}).get("de") == de["id"]])
            d["titulos"] = [v for v in d["titulos"] if v["descargas"]]
        return d

    def cuanto_queda() -> str | None:
        """Para quien tiene límite."""
        de = QUIEN.get()
        queda = avisos.queda(de["id"]) if de else None
        return None if queda is None else f"Te quedan {gb(queda)} de los {opts['telegram_gb']} GB de cada 7 días."

    charla = Bot(SimpleNamespace(buscar=buscar, titulo=titulo_de, opciones=opciones_bot, anadir=pedir_opcion, temporada=pedir_temporada,
                                 descargas=descargas_bot, tarea=tarea, tengo=tengo, queda=cuanto_queda, de_que=opciones.get, carpeta=carpeta_de), opts["idiomas"])

    if opts["telegram"] and ctx.telegram:
        async def contesta(quien: dict, texto, boton):
            QUIEN.set(None if quien["id"] == ctx.telegram.chat else quien)
            return await charla.contesta(texto, boton)
        ctx.telegram.escuchar(contesta, ORDENES, opts["telegram_usuarios"].replace(",", " ").split())

    @r.get("/estado")
    async def estado():
        """Para la tarjeta de Estado: cómo está cada proveedor activo."""
        return {"proveedores": [{"nombre": p["nombre"], **pool.vista(p)} for p in provs.activos()],
                "qbit": bool(ctx.downloads_qbit)}

    # ---------- proveedores: solo desde el panel ----------

    def prov(pid: str) -> dict:
        p = provs.get(pid)
        if not p:
            raise HTTPException(404, "ese proveedor no existe")
        return p

    @r.get("/proveedores")
    @panel_only
    async def listar():
        servicios = [{**t, "publico": (p := provs.publico(t["id"])) and p["id"]} for t in PLANTILLAS]
        return {"proveedores": sorted(({**provs.vista(p), "estado": pool.vista(p)} for p in provs.lista),
                                      key=lambda p: (p["prioridad"], p["nombre"].lower())),
                "servicios": servicios, "formatos": list(FORMATOS),
                "ayudas": [{**a, "activo": a["id"] in ayudas.on} for a in AYUDAS]}

    @r.put("/ayudas/{aid}")
    @panel_only
    async def ayuda(aid: str, request: Request):
        """Encender o apagar una de las ayudas con los subtítulos. {"activo"}."""
        b = await json_body(request)
        if not any(a["id"] == aid for a in AYUDAS) or not isinstance(b.get("activo"), bool):
            raise HTTPException(400, "no válido")
        ayudas.poner(aid, b["activo"])
        return {"ok": True}

    @r.post("/proveedores")
    @panel_only
    async def crear(request: Request):
        b = await json_body(request)
        try:
            p = provs.crear(b, FORMATOS)
        except ProveedorError as e:
            raise HTTPException(400, str(e))
        return provs.vista(p)

    @r.put("/proveedores/{pid}")
    @panel_only
    async def editar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        try:
            provs.editar(pid, b, FORMATOS)
        except ProveedorError as e:
            raise HTTPException(400, str(e))
        pool.olvidar(pid)
        return provs.vista(p)

    @r.delete("/proveedores/{pid}")
    @panel_only
    async def quitar(pid: str):
        prov(pid)
        provs.quitar(pid)
        pool.olvidar(pid)
        return {"ok": True}

    @r.post("/proveedores/{pid}/probar")
    @panel_only
    async def probar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        vid = b.get("titulo") or PRUEBA
        if not isinstance(vid, str) or not PRUEBA_RE.match(vid):
            raise HTTPException(400, "título de prueba no válido")
        tipo = "series" if ":" in vid else "movie"
        return await pool.probar(p, tipo, vid)

    return r
