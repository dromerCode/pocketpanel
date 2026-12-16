import asyncio
import secrets

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ... import auth
from ...apikeys import panel_only
from ...core import json_body
from ...docker_api import DockerError
from ...jobs import Job
from . import PRUEBA_RE
from .ayudas import AYUDAS, Ayudas, NekoBT, Subtitulos, SubsStremio
from .cinemeta import IMDB_RE, TIPOS, Cinemeta, CinemetaError
from .consumo import PANEL, Consumo
from .descargas import SIN_QBIT, DownloadsError, Opciones, anadir
from .locales import LOCALES, MODOS, Locales, plantilla, puerto_libre
from .opensubtitles import OpenSubtitles, SubsError
from .parsers import FORMATOS
from .perfiles import ESPANOL, decidir, en_idiomas, marcar, por_pais
from .pool import Fallo, Pool, ordenar
from .proveedores import PLANTILLAS, ProveedorError, Proveedores
from .subtitulos import Post
from .tmdb import Tmdb, TmdbError

MAX_TAREAS = 20
MAX_EPISODIOS = 40  # de una temporada, al mirar cuántos tienen subtítulos


class MediosHook:
    def __init__(self, pool, locales, post, avisar: bool):
        self.pool, self.locales, self.post, self.avisar = pool, locales, post, avisar

    async def tick(self, n, now):
        await self.locales.apagar_ociosos()
        avisos = await self.pool.vigilar(now)
        return [(a, "/#medios") for a in (avisos if self.avisar else []) + await self.post.tick(now)]


class Apagado:
    """Al cerrarse el panel: si es porque se ha desactivado el módulo, sus contenedores no se quedan encendidos."""
    def __init__(self, cfg, provs, locales):
        self.cfg, self.provs, self.locales = cfg, provs, locales

    async def start(self):
        pass

    def desactivado(self) -> bool:
        import yaml
        try:
            with open(self.cfg.config_path) as fh:
                m = ((yaml.safe_load(fh) or {}).get("modules") or {}).get("medios") or {}
        except (OSError, yaml.YAMLError, AttributeError):
            return False  # si no se sabe, no se toca nada
        return m.get("enabled") is not True

    async def stop(self):
        if self.desactivado():
            await asyncio.gather(*(self.locales.parar(p) for p in self.provs.lista if p["tipo"] == "local"),
                                 return_exceptions=True)


def setup(ctx) -> APIRouter:
    opts = ctx.cfg.mod("medios")
    http = httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=10))
    provs = Proveedores(ctx.cfg.data_dir)
    locales = Locales(ctx, provs, opts)
    pool = Pool(provs, opts, http, locales)
    locales.pool = pool
    consumo = Consumo(ctx.docker, locales, pool, opts, ctx.cfg.data_dir)
    cine = Cinemeta(http)
    tmdb = Tmdb(http, ctx.cfg.conn("tmdb").get("key") or "")
    claves = ctx.cfg.conn("opensubtitles")
    oss = OpenSubtitles(http, *(claves.get(k) or "" for k in ("key", "user", "pass")))
    ayudas = Ayudas(ctx.cfg.data_dir)
    subs = Subtitulos(oss, SubsStremio(http), ayudas)
    neko = NekoBT(http)
    post = Post(opts, ctx.cfg.data_dir, lambda: ctx.downloads_qbit, ctx.ssh, subs)
    opciones = Opciones()
    tareas: dict[str, Job] = {}
    vivas: set[asyncio.Task] = set()  # asyncio solo guarda referencias débiles a las tareas
    ctx.medios = pool
    ctx.hooks.append(MediosHook(pool, locales, post, opts["avisar"]))
    ctx.lifecycle.append(Apagado(ctx.cfg, provs, locales))
    ctx.busy_checks.append(lambda: "el Indexador está con una tarea" if any(j.status == "running" for j in tareas.values())
                           else None)
    ctx.key_notes["medios"] = {
        "note": "Buscar títulos, ver sus opciones, añadirlas a qBittorrent y ver esas descargas.",
        "write_warning": "Con cambios, una clave puede añadir descargas a qBittorrent (solo lo que salga de una "
                         "búsqueda). Los proveedores y sus contenedores se manejan solo desde el panel."}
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

    async def perfil_de(t: dict, pedido: str = "") -> dict:
        """Si un título interesa doblado o en versión original, por su idioma y por el que se pide. El idioma lo dice
        TMDB si hay clave y, si no, se deduce del país."""
        info = None
        if tmdb.clave:
            try:
                info = await tmdb.original(t["tipo"], t["id"])
            except TmdbError:
                pass
        info = info or por_pais(t)
        auto, motivo = decidir(info, opts["idiomas"])
        return {"id": ("doblaje" if pedido in ESPANOL else "vos") if pedido else auto, "motivo": motivo,
                "idioma_original": info["idioma"] if info else None, "anime": bool(info and info["anime"])}

    async def preguntar(tipo: str, vid: str, t: dict, perfil: dict, esperar: bool = False) -> tuple[list, list]:
        """(opciones ya clasificadas, qué ha hecho cada proveedor)."""
        async def sabido():
            return await neko.de(t["titulo"]) if perfil["anime"] and "nekobt" in ayudas.on else {}
        (todas, quien), s = await asyncio.gather(pool.buscar(tipo, vid, esperar), sabido())
        neko.aplicar(todas, s)
        return marcar(todas, perfil["id"], perfil["idioma_original"]), quien

    def qbit():
        if not ctx.downloads_qbit:
            raise HTTPException(409, SIN_QBIT)
        return ctx.downloads_qbit

    def publica(o: dict, t: dict, temporada, episodio, perfil: dict) -> dict:
        """Una opción como la ven la app y el bot: con su código, sin los trackers."""
        return {"opcion": opciones.guardar(o, t, temporada, episodio, perfil),
                **{k: o[k] for k in ("nombre", "calidad", "tamano", "tamano_de", "seeds", "idiomas", "subs", "pack",
                                     "proveedores", "fuente", "grupo", "necesita_subs", "audio", "subs_es")},
                "subs_por": o.get("subs_por")}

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
        return await titulo_de(tipo, iid)

    @r.get("/opciones")
    async def ver_opciones(tipo: str, id: str, temporada: int | None = None, episodio: int | None = None,
                           limite: int = 5, idioma: str = "", todos: bool = False, packs: bool = True):
        """Película: tipo e id. Episodio: además, temporada y episodio. Temporada entera: sin episodio.
        idioma: solo las que se oyen en ese (uno de los de los ajustes). todos: también las de otros idiomas.
        packs: al pedir un episodio, si salen también las temporadas completas."""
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
        todas, quien = await preguntar(tipo, vid, t, perfil)
        if entera:
            todas = [o for o in todas if o["pack"]]
        ven = todas if todos else en_idiomas(todas, mios)
        n_packs = 0 if entera or tipo == "movie" else sum(bool(o["pack"]) for o in ven)
        if not packs and not entera and tipo == "series":
            todas, ven = ([o for o in x if not o["pack"]] for x in (todas, ven))
        otros = len(todas) - len(en_idiomas(todas, mios))
        mejores = ordenar(ven, prefiere_pack=entera)[:max(1, min(limite, 50))]
        return {"titulo": {k: t[k] for k in ("id", "tipo", "titulo", "anio")}, "temporada": temporada,
                "episodio": episodio, "perfil": perfil, "total": len(ven), "packs": n_packs, "otros_idiomas": otros,
                "idiomas": opts["idiomas"], "proveedores": quien,
                "opciones": [publica(o, t, temporada, episodio, perfil) for o in mejores]}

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
        """{"opcion": código, "pack": true si ya se ha confirmado que baja entero}."""
        b = await json_body(request)
        x = opciones.get(b.get("opcion"))
        if not x:
            raise HTTPException(410, "esa opción ha caducado: vuelve a buscar")
        peli = x["titulo"]["tipo"] == "movie"
        if x["opcion"]["pack"] and (peli or x["episodio"] is not None) and b.get("pack") is not True:
            raise HTTPException(409, f"es un pack: se descargaría entero, no solo {'esa película' if peli else 'ese episodio'}. "
                                     "Confírmalo con pack=true")
        try:
            r = await anadir(qbit(), opts, x)
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        post.apuntar(x)
        return r

    async def por_episodios(j: Job, t: dict, temporada: int, eps: list[dict], perfil: dict, mios: set):
        bien, mal = 0, []
        try:
            for e in eps:
                n = e["episodio"]
                etiqueta = f"{temporada}x{n:02d}"
                todas, _ = await preguntar("series", f"{t['id']}:{temporada}:{n}", t, perfil, esperar=True)
                o = next((o for o in ordenar(en_idiomas(todas, mios))
                          if not o["pack"] and o["seeds"] != 0 and o["calidad"] != "cam"), None)
                if not o:
                    mal.append(etiqueta)
                    j.log(f"{etiqueta}: no hay ninguna opción con seeds en tus idiomas")
                    continue
                x = {"opcion": o, "titulo": t, "temporada": temporada, "episodio": n, "perfil": perfil}
                try:
                    await anadir(ctx.downloads_qbit, opts, x)
                except DownloadsError as err:
                    mal.append(etiqueta)
                    j.log(f"{etiqueta}: {err}")
                    continue
                post.apuntar(x)
                bien += 1
                j.log(f"{etiqueta}: {o['nombre']}" + (" (necesita subs)" if o["necesita_subs"] else ""))
            j.log(f"{bien} de {len(eps)} añadidos" + (f". Faltan: {', '.join(mal)}" if mal else ""))
            j.status = "ok" if bien else "failed"
        except Exception as e:  # noqa: BLE001 — que la tarea no se quede «en marcha» para siempre
            j.log(f"✗ Error: {type(e).__name__}")
            j.status = "failed"

    @r.post("/temporada")
    async def temporada_entera(request: Request):
        """Episodio a episodio, cuando no hay pack: elige la mejor opción de cada uno. {"id", "temporada", "idioma"}."""
        b = await json_body(request)
        mios = idiomas_de(b.get("idioma"))
        qbit()
        t = await titulo_de("series", str(b.get("id") or ""))
        temp = next((x for x in t["temporadas"] if x["temporada"] == b.get("temporada")), None)
        eps = [e for e in temp["episodios"] if e["emitido"]] if temp else []
        if not eps:
            raise HTTPException(404, "esa temporada no existe o no se ha emitido")
        if not provs.activos():
            raise HTTPException(409, "no hay ningún proveedor activo: elige de dónde buscar en Indexador → Proveedores")
        perfil = await perfil_de(t, b.get("idioma") or "")
        nombre = f"{t['titulo']} T{temp['temporada']}"
        if any(j.status == "running" and j.name == nombre for j in tareas.values()):
            raise HTTPException(409, "ya se está añadiendo esa temporada")
        return lanzar(nombre, lambda j: por_episodios(j, t, temp["temporada"], eps, perfil, mios))

    @r.get("/descargas")
    async def descargas():
        try:
            ts = await qbit().torrents(category=opts["categoria"])
        except DownloadsError as e:
            raise HTTPException(502, str(e))
        return {"descargas": [{**t, "subs": post.vista(t["hash"].lower())} for t in ts]}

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

    @r.get("/estado")
    async def estado():
        """Para la tarjeta de Estado: cómo está cada proveedor activo y lo que consume el módulo."""
        out = []
        for p in provs.activos():
            local = p["tipo"] == "local"
            out.append({"nombre": p["nombre"], "tipo": p["tipo"], **pool.vista(p),
                        "contenedor": await locales.estado(p) if local else None})
        return {"proveedores": out, "consumo": consumo.resumen(), "qbit": bool(ctx.downloads_qbit)}

    # ---------- proveedores: solo desde el panel ----------

    def prov(pid: str, local: bool = False) -> dict:
        p = provs.get(pid)
        if not p or (local and p["tipo"] != "local"):
            raise HTTPException(404, "ese proveedor no existe")
        return p

    @r.get("/proveedores")
    @panel_only
    async def listar():
        out = []
        for p in provs.lista:
            v = {**provs.vista(p), "estado": pool.vista(p)}
            if p["tipo"] == "local":
                v |= {"contenedor": await locales.estado(p), "consumo": consumo.de(p), "bloqueo": locales.ocupado(p),
                      "fuentes": plantilla(p["local"]["plantilla"])["fuentes"]}
            out.append(v)
        # Cada servicio conocido, con lo que haya de él: la instancia pública y/o la que corre aquí
        servicios = []
        for t in PLANTILLAS:
            pub, loc, casa = provs.publico(t["id"]), provs.local(t["id"]), plantilla(t["id"])
            servicios.append({**t, "publico": pub and pub["id"], "local": loc and loc["id"],
                              "alojable": casa and {"notas": casa["notas"]}})
        usadas = {p["local"]["plantilla"] for p in provs.lista if p["tipo"] == "local"}
        return {"proveedores": sorted(out, key=lambda p: (p["prioridad"], p["nombre"].lower())),
                "servicios": servicios, "formatos": list(FORMATOS), "consumo": consumo.resumen(),
                "locales": [{k: t[k] for k in ("id", "nombre", "notas")} for t in LOCALES if t["id"] not in usadas],
                "midiendo": consumo.midiendo, "ayudas": [{**a, "activo": a["id"] in ayudas.on} for a in AYUDAS]}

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
            if b.get("local"):
                t = plantilla(str(b["local"]))
                if not t:
                    raise ProveedorError("esa plantilla no existe")
                if any(p["tipo"] == "local" and p["local"]["plantilla"] == t["id"] for p in provs.lista):
                    raise ProveedorError("ya lo tienes")
                p = provs.crear_local(t, puerto_libre({p["local"]["puerto"] for p in provs.lista if p["tipo"] == "local"}),
                                      {"modo": "demanda", "fuentes": list(t["por_defecto"]), "arranque_ms": None})
            else:
                p = provs.crear(b, FORMATOS)
        except (ProveedorError, Fallo) as e:
            raise HTTPException(400, str(e))
        return provs.vista(p)

    @r.put("/proveedores/{pid}")
    @panel_only
    async def editar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        local = p["tipo"] == "local"
        if local and "activo" in b:
            raise HTTPException(400, "un proveedor local se enciende con activar y desactivar")
        if local and (why := locales.ocupado(p)):
            raise HTTPException(409, why)
        nuevo = {}
        if local:
            if "modo" in b:
                if b["modo"] not in MODOS:
                    raise HTTPException(400, "modo no válido")
                nuevo["modo"] = b["modo"]
            if "fuentes" in b:
                validas = [f["id"] for f in plantilla(p["local"]["plantilla"])["fuentes"]]
                if not isinstance(b["fuentes"], list) or not b["fuentes"] or any(f not in validas for f in b["fuentes"]):
                    raise HTTPException(400, "elige al menos una fuente")
                nuevo["fuentes"] = [f for f in validas if f in b["fuentes"]]
        try:
            provs.editar(pid, b, FORMATOS)
        except ProveedorError as e:
            raise HTTPException(400, str(e))
        pool.olvidar(pid)
        if b.get("activo") is True and (otro := provs.local(p.get("plantilla") or "")) and otro["activo"]:
            try:  # de cada servicio, o la instancia pública o la de aquí
                await locales.desactivar(otro)
            except (Fallo, DockerError) as e:
                raise HTTPException(409, f"activado, pero {otro['nombre']} no se ha podido apagar: {e}")
        if any(p["local"][k] != v for k, v in nuevo.items()):
            p["local"] |= nuevo
            provs.guardar()
            if p["activo"]:  # van en el contenedor: hay que volver a crearlo
                return {**provs.vista(p), **lanzar(f"Aplicar cambios a {p['nombre']}", lambda j: locales.activar(p, j))}
        return provs.vista(p)

    @r.delete("/proveedores/{pid}")
    @panel_only
    async def quitar(pid: str):
        p = prov(pid)
        try:
            if p["tipo"] == "local":
                await locales.quitar(p)
        except (Fallo, DockerError) as e:
            raise HTTPException(409, str(e))
        provs.quitar(pid)
        pool.olvidar(pid)
        consumo.olvidar(pid)
        return {"ok": True}

    @r.post("/proveedores/{pid}/probar")
    @panel_only
    async def probar(pid: str, request: Request):
        p, b = prov(pid), await json_body(request)
        vid = b.get("titulo") or opts["titulos_prueba"][0]
        if not isinstance(vid, str) or not PRUEBA_RE.match(vid):
            raise HTTPException(400, "título de prueba no válido")
        tipo = "series" if ":" in vid else "movie"
        if p["tipo"] != "local":
            return await pool.probar(p, tipo, vid)
        if why := locales.ocupado(p):
            raise HTTPException(409, why)
        try:
            async with locales.usando(p):
                return await pool.probar(p, tipo, vid)
        except Fallo as e:
            raise HTTPException(409, str(e))

    @r.post("/proveedores/{pid}/activar")
    @panel_only
    async def activar(pid: str):
        p = prov(pid, local=True)
        if why := locales.ocupado(p):
            raise HTTPException(409, why)

        async def tarea(j: Job):
            await locales.activar(p, j)
            otro = provs.publico(p["local"]["plantilla"])
            if j.status == "ok" and otro and otro["activo"]:
                provs.editar(otro["id"], {"activo": False}, FORMATOS)
                pool.olvidar(otro["id"])
        return lanzar(f"Activar {p['nombre']}", tarea)

    @r.post("/proveedores/{pid}/desactivar")
    @panel_only
    async def desactivar(pid: str):
        p = prov(pid, local=True)
        try:
            await locales.desactivar(p)
        except (Fallo, DockerError) as e:
            raise HTTPException(409, str(e))
        return provs.vista(p)

    @r.post("/proveedores/{pid}/medir")
    @panel_only
    async def medir(pid: str):
        p = prov(pid, local=True)
        if consumo.midiendo:
            raise HTTPException(409, "ya se está midiendo")
        if why := locales.ocupado(p):
            raise HTTPException(409, why)
        if await locales.estado(p) in ("no existe", "desconocido"):
            raise HTTPException(409, "actívalo primero")
        consumo.midiendo = pid
        return lanzar(f"Medir {p['nombre']}", lambda j: consumo.medir(p, j))

    @r.get("/proveedores/{pid}/pruebas")
    @panel_only
    async def pruebas(pid: str):
        prov(pid, local=True)
        return {"pruebas": consumo.pruebas.get(pid, [])}

    @r.post("/medir-panel")
    @panel_only
    async def medir_panel():
        if consumo.midiendo:
            raise HTTPException(409, "ya se está midiendo")
        consumo.midiendo = PANEL
        return lanzar("Medir el panel", consumo.medir_panel)

    return r
