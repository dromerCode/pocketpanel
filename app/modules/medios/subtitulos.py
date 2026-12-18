"""Al terminar una descarga hecha desde aquí: ¿trae subtítulos en español? Si hacen falta y no, se buscan y se dejan
junto al vídeo como <nombre>.es.srt, que es como los encuentra Jellyfin.

Los archivos se miran en el servidor por SSH (ffprobe), no desde el contenedor: qBittorrent dice dónde están tal como los
ve él (carpeta_base) y `carpeta_host` es esa misma carpeta vista desde el servidor. Nunca se sale de ella, y nunca se
escribe encima de un archivo que ya exista."""
import asyncio
import base64
import binascii
import json
import logging
import os
import posixpath
import re
import shlex
import time
from pathlib import Path

from ...ssh import SSHError
from ...base.downloads.downloads import DownloadsError
from .opensubtitles import SubsError, hash_video
from .parsers import episodios_de, sueltos_de

log = logging.getLogger("pocketpanel.medios")
FILE = "descargas.json"
MAX = 300                # descargas que se recuerdan
MAX_VIDEOS = 120         # de un torrent
MIN_BYTES = 20 * 1024 ** 2
VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|webm|mov|wmv)\Z", re.I)
MUESTRA = re.compile(r"(^|[/ ._-])(sample|muestra|trailer|extras?|featurettes?)([/ ._-]|\Z)", re.I)
ESP = re.compile(r"^(es|spa|esp)([-_]|\Z)", re.I)  # «est» es estonio
ESP_TXT = re.compile(r"\b(español|espanol|castellano|latino|latinoam[eé]rica|spanish|spa)\b", re.I)
FORZADOS = re.compile(r"\b(forced|forzad[oa]s?)\b", re.I)
OCUPADO = ("moving", "checkingUP", "checkingDL", "checkingResumeData", "metaDL", "forcedMetaDL", "allocating")
REINTENTOS = (86400, 2 * 86400)  # si no hay, se vuelve a mirar: los de un estreno tardan unos días
MARCA = "PPSUB|"


class PostError(Exception):
    pass


def en_host(opts: dict, ruta: str) -> str:
    """De una ruta de qBittorrent a la del servidor. PostError si se sale de la carpeta de descargas."""
    base = posixpath.normpath(opts["carpeta_base"])
    r = posixpath.normpath(ruta)
    if not posixpath.isabs(r) or r == base or posixpath.commonpath([base, r]) != base:
        raise PostError("está fuera de la carpeta de descargas configurada")
    return posixpath.join(opts["carpeta_host"].strip() or base, posixpath.relpath(r, base))


def es_espanol(s: dict) -> bool:
    t = s.get("tags") or {}
    t = {str(k).lower(): str(v) for k, v in t.items()} if isinstance(t, dict) else {}
    lang = t.get("language", "")
    return bool(ESP.match(lang) or (lang.lower() in ("", "und") and ESP_TXT.search(re.sub(r"[._]", " ", t.get("title", "")))))


def pistas(d: dict) -> dict:
    """De la salida de ffprobe: {"audio_es", "audio_sabido" (todas las pistas dicen su idioma), "subs_es"}."""
    ss = [s for s in d.get("streams") or [] if isinstance(s, dict)]
    audio = [s for s in ss if s.get("codec_type") == "audio"]

    def lang(s):
        return str(((s.get("tags") or {}) if isinstance(s.get("tags"), dict) else {}).get("language") or "und").lower()

    def forzado(s):
        titulo = str(((s.get("tags") or {}) if isinstance(s.get("tags"), dict) else {}).get("title") or "")
        return bool((s.get("disposition") or {}).get("forced")) or bool(FORZADOS.search(titulo))
    return {"audio_es": any(es_espanol(s) for s in audio),
            "audio_sabido": bool(audio) and all(lang(s) != "und" for s in audio),
            "subs_es": any(s.get("codec_type") == "subtitle" and es_espanol(s) and not forzado(s) for s in ss)}


def hacen_falta(x: dict, p: dict) -> bool:
    """¿Harán falta subtítulos? En VO + subs, siempre (menos si se rodó en español). En doblaje, si al final no está en
    español: lo que diga el archivo y, si no lo dice, lo que decía el torrent."""
    if x.get("original") == "es":
        return False
    if x.get("perfil") == "vos" and x.get("grupo") != "doblaje":
        return True
    return not (p["audio_es"] or (not p["audio_sabido"] and x.get("grupo") in ("castellano", "latino", "doblaje")))


def episodio_de(nombre: str, temporada: int | None) -> tuple[int, int] | None:
    """(temporada, episodio) de un archivo de un pack."""
    n = re.sub(r"[._]", " ", VIDEO.sub("", posixpath.basename(nombre)))
    if x := episodios_de(n):
        return x[:2]
    if temporada and (x := sueltos_de(n)):
        return temporada, x[0]
    return None


def videos(archivos: list[dict], x: dict) -> list[dict]:
    """Los vídeos que interesan, cada uno con su temporada y episodio (None en una película)."""
    vs = [a for a in archivos if VIDEO.search(a["nombre"]) and a["tamano"] >= MIN_BYTES and not MUESTRA.search(a["nombre"])
          and a["bajado"]]
    if not vs:
        return []
    if not x.get("pack"):
        m = max(vs, key=lambda a: a["tamano"])
        return [{**m, "temporada": x.get("temporada"), "episodio": x.get("episodio")}]
    if x["tipo"] == "movie":
        return []  # una colección: no se sabe cuál es cada una
    out, sabido = [], x.get("archivos") or {}
    for a in sorted(vs, key=lambda a: a["nombre"])[:MAX_VIDEOS]:
        if ep := sabido.get(a["nombre"]) or episodio_de(a["nombre"], x.get("temporada")):
            out.append({**a, "temporada": ep[0], "episodio": ep[1]})
    return out


def srt_incluido(archivos: list[dict], video: str, solo: bool) -> str | None:
    """Unos subtítulos en español que vengan sueltos en el torrent («Subs/Spanish.srt»): Jellyfin no los ve ahí."""
    tallo = posixpath.splitext(posixpath.basename(video))[0].lower()
    for a in sorted(archivos, key=lambda a: -a["tamano"]):
        n = a["nombre"]
        if (n.lower().endswith(".srt") and a["bajado"] and (solo or tallo in n.lower())
                and ESP_TXT.search(re.sub(r"[._\d]", " ", posixpath.basename(n))) and not FORZADOS.search(n)):
            return n
    return None


def guion_mirar(ruta: str) -> str:
    """Lo que hay que saber de un vídeo: si ya tiene subtítulos al lado, sus pistas y lo que pide su hash."""
    f, tallo = shlex.quote(ruta), shlex.quote(posixpath.splitext(ruta)[0])
    return f"""f={f}; t={tallo}
[ -f "$f" ] || {{ echo '{MARCA}falta'; exit 0; }}
command -v ffprobe >/dev/null || {{ echo '{MARCA}sin-ffprobe'; exit 0; }}
for s in "$t".es.srt "$t".spa.srt "$t".es.*.srt "$t".es.ass "$t".spa.ass "$t".es-ES.srt; do [ -e "$s" ] && echo '{MARCA}ya'; done
echo "{MARCA}tam|$(stat -c %s -- "$f")"
echo "{MARCA}ini|$(head -c 65536 -- "$f" | base64 -w0)"
echo "{MARCA}fin|$(tail -c 65536 -- "$f" | base64 -w0)"
echo "{MARCA}pistas|$(timeout 40 ffprobe -v error -of json -show_entries stream=codec_type:stream_tags=language,title:stream_disposition=forced -i "$f" 2>/dev/null | tr -d '\\n')"
"""


def leer_mirar(out: str) -> dict:
    d: dict = {}
    for linea in out.splitlines():
        if linea.startswith(MARCA):
            k, _, v = linea[len(MARCA):].partition("|")
            d[k] = v
    return d


def guion_escribir(ruta: str) -> str:
    """Guarda lo que llega por la entrada estándar, entero o nada y sin pisar lo que haya."""
    f = shlex.quote(ruta)
    return (f"f={f}; umask 002; tmp=$(mktemp \"$(dirname -- \"$f\")/.pp-sub.XXXXXX\") || exit 0; chmod 664 \"$tmp\"; "
            f"cat > \"$tmp\" && [ -s \"$tmp\" ] && [ ! -e \"$f\" ] && mv -n -- \"$tmp\" \"$f\" && echo '{MARCA}escrito'; rm -f -- \"$tmp\"")


def guion_copiar(origen: str, destino: str) -> str:
    o, f = shlex.quote(origen), shlex.quote(destino)
    return f"[ -e {f} ] || {{ cp -- {o} {f} && echo '{MARCA}escrito'; }}"


class Post:
    """Lo que se ha añadido desde aquí, y lo que pasa con sus subtítulos al terminar (data/medios/descargas.json)."""
    def __init__(self, opts: dict, data_dir: str, qbit, ssh, oss, clock=time.time):
        self.opts, self.qbit, self.ssh, self.oss, self.clock = opts, qbit, ssh, oss, clock
        self.path = Path(data_dir) / "medios" / FILE
        self.tarea: asyncio.Task | None = None
        self.d: dict[str, dict] = {}
        try:
            d = json.loads(self.path.read_text())
            self.d = {k: v for k, v in d.items() if isinstance(v, dict) and v.get("estado")}
        except (OSError, ValueError, AttributeError):
            pass

    def guardar(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for k in list(self.d)[:max(0, len(self.d) - MAX)]:  # las más antiguas
            del self.d[k]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)

    def apuntar(self, x: dict, quiere: list | None = None, auto: bool = False, sustituye: str | None = None,
                existia: bool = False) -> None:
        """Se acaba de mandar a qBittorrent. `quiere`: de un pack, solo esos [(temporada, episodio)]; None, entero.
        `auto`: lo ha elegido una serie que se sigue. `sustituye`: el hash del que se quita cuando este empiece a bajar."""
        o, t = x["opcion"], x["titulo"]
        self.d.pop(o["hash"], None)
        self.d[o["hash"]] = {
            "id": t["id"], "tipo": t["tipo"], "titulo": t["titulo"], "anio": t.get("anio"), "temporada": x["temporada"],
            "episodio": x["episodio"], "pack": o["pack"], "nombre": o["nombre"], "grupo": o.get("grupo"),
            "perfil": (x.get("perfil") or {}).get("id"), "original": (x.get("perfil") or {}).get("idioma_original"),
            "estado": "bajando", "cuando": 0, "intentos": 0, "videos": {}, "detalle": "", "poster": t.get("poster"),
            # Lo que sigue lo lleva gestor.py. `eps`: los episodios que trae, en cuanto se sabe
            "quiere": [list(e) for e in quiere] if quiere else None, "auto": auto, "sustituye": sustituye, "existia": existia,
            "eps": [[x["temporada"], x["episodio"]]] if x["episodio"] is not None and not o["pack"] else None,
            "avisa": True,  # lo lleva avisos.py
            "pista": [o.get("archivo") or "", x["temporada"], x["episodio"]], "elegido": not o["pack"] or t["tipo"] == "movie"}
        self.guardar()

    def bajando(self, iid: str) -> list[tuple[int | None, int | None]]:
        """Lo que está en camino de un título: (temporada, episodio); sin episodio, la temporada entera."""
        return [tuple(e) for x in self.d.values() if x["id"] == iid and x["estado"] == "bajando"
                for e in x.get("eps") or x.get("quiere")
                or ([] if x["pack"] == "varias" else [(x["temporada"], None if x["pack"] else x["episodio"])])]

    def vista(self, h: str) -> dict | None:
        """{"estado", "detalle"} de los subtítulos de una descarga. None: no se añadió desde aquí."""
        x = self.d.get(h)
        return {"estado": x["estado"], "detalle": x["detalle"]} if x else None

    def repetir(self, h: str) -> bool:
        x = self.d.get(h)
        if not x or x["estado"] == "bajando":
            return False
        # Los que ya los tienen no se vuelven a mirar
        x.update(estado="pendiente", cuando=0, intentos=0,
                 videos={k: v for k, v in x["videos"].items() if v in ("incluidos", "bajados")})
        self.guardar()
        return True

    async def tick(self, now: float) -> None:
        """Cada 30 s. El trabajo va aparte: un pack entero puede llevar minutos."""
        por_hacer = [h for h, x in self.d.items() if x["estado"] in ("bajando", "pendiente") and x["cuando"] <= now]
        if por_hacer and self.opts["subtitulos"] and self.qbit() and (self.tarea is None or self.tarea.done()):
            self.tarea = asyncio.create_task(self.mirar(por_hacer))

    async def mirar(self, hashes: list[str]) -> None:
        try:
            ts = {t["hash"].lower(): t for t in await self.qbit().torrents()}
        except DownloadsError:
            return  # ya lo cuenta Descargas
        for h in hashes:
            t, x = ts.get(h), self.d.get(h)
            if not x:
                continue
            if not t:
                if x["estado"] == "pendiente" or x.get("visto"):  # lo han quitado de qBittorrent
                    x.update(estado="quitado", detalle="")
                    self.guardar()
                continue
            x["visto"] = True
            if not t["done"] or t["state"] in OCUPADO or x.get("quiere") and not x["elegido"] or x.get("nombrar"):
                continue
            try:
                await self.procesar(h, x)
            except (PostError, SubsError, SSHError, DownloadsError) as e:
                self._dejar(x, str(e), getattr(e, "hasta", None))
            except Exception as e:  # noqa: BLE001 — una descarga rara no deja sin mirar a las demás
                log.warning("subtítulos de %s: %s", h, type(e).__name__)
                self._dejar(x, f"error al mirarlo ({type(e).__name__})")
            self.guardar()

    def titulo(self, x: dict) -> str:
        if x["tipo"] == "movie":
            return f"{x['titulo']} ({x['anio']})" if x.get("anio") else x["titulo"]
        if x["episodio"] is not None:
            return f"{x['titulo']} {x['temporada']}x{x['episodio']:02d}"
        return f"{x['titulo']} T{x['temporada']}" if x["pack"] != "varias" else x["titulo"]

    def _dejar(self, x: dict, por_que: str, hasta: float | None = None) -> None:
        """No se ha podido. Con fecha (la cuota, un corte suyo) se repite entonces; si no, se queda para repetir a mano."""
        if hasta and x["intentos"] < 10:
            x.update(estado="pendiente", cuando=hasta, detalle=por_que, intentos=x["intentos"] + 1)
        else:
            x.update(estado="error", detalle=por_que)

    async def procesar(self, h: str, x: dict) -> None:
        carpeta, archivos = await self.qbit().archivos(h)
        vs = videos(archivos, x)
        if not vs:
            x.update(estado="sin_mirar", detalle="es una colección de películas" if x["pack"] and x["tipo"] == "movie"
                     else "no se reconoce ningún vídeo")
            return
        parar = None
        for v in vs:
            if x["videos"].get(v["nombre"]) in ("incluidos", "bajados", "no_hacen_falta"):
                continue
            try:
                x["videos"][v["nombre"]] = await self.un_video(x, v, carpeta, archivos, len(vs) == 1)
            except SubsError as e:
                parar = e  # clave mala, cuota…: con los demás pasaría lo mismo
                break
            self.guardar()
        hechos = [x["videos"].get(v["nombre"]) for v in vs]
        bajados, faltan = hechos.count("bajados"), hechos.count("faltan")
        if parar:
            raise parar
        de = f" ({bajados} de {len(vs)})" if len(vs) > 1 else ""
        if faltan:
            que = f"faltan en {faltan} de {len(vs)} episodios" if len(vs) > 1 else "no los trae"
            if not self.oss.clave:
                x.update(estado="faltan", detalle=f"{que}. Para buscarlos, enciende OpenSubtitles en Proveedores")
            elif x["intentos"] < len(REINTENTOS):
                x.update(estado="pendiente", cuando=self.clock() + REINTENTOS[x["intentos"]], intentos=x["intentos"] + 1,
                         detalle=f"{que} y aún no hay en OpenSubtitles: se volverá a mirar")
            else:
                x.update(estado="faltan", detalle=f"{que} y no hay en OpenSubtitles")
        elif bajados:
            x.update(estado="bajados", detalle=f"añadidos{de}")
        elif "incluidos" in hechos:
            x.update(estado="incluidos", detalle="")
        else:
            x.update(estado="no_hacen_falta", detalle="")

    def anadidos(self, x: dict, carpeta: str) -> list[str]:
        """Los subtítulos que se han dejado junto a sus vídeos: qBittorrent no sabe de ellos."""
        return [posixpath.splitext(en_host(self.opts, posixpath.join(carpeta, n)))[0] + ".es.srt" for n, e in x["videos"].items() if e == "bajados"]

    async def ocupadas(self, rutas: list[str]) -> set[str]:
        """Cuáles de esas rutas de qBittorrent ya existen en el disco."""
        donde = {en_host(self.opts, r): r for r in rutas}
        out = await self.ssh.run("; ".join(f"[ -e {shlex.quote(f)} ] && echo {shlex.quote(MARCA + str(i))}" for i, f in enumerate(donde)) + f"; echo {shlex.quote(MARCA + 'fin')}")
        dice = leer_mirar(out)
        if "fin" not in dice:
            raise PostError("no se ha podido mirar la carpeta de descargas")
        return {r for i, r in enumerate(donde.values()) if str(i) in dice}

    async def un_video(self, x: dict, v: dict, carpeta: str, archivos: list[dict], solo: bool) -> str:
        ruta = en_host(self.opts, posixpath.join(carpeta, v["nombre"]))
        d = leer_mirar(await self.ssh.run(guion_mirar(ruta), timeout=60))
        if "falta" in d:
            raise PostError("no se encuentra el archivo en el servidor: revisa «Esa carpeta, vista desde el servidor» en los ajustes del Indexador")
        if "sin-ffprobe" in d:
            raise PostError("falta ffprobe en el servidor (paquete ffmpeg)")
        if "ya" in d:
            return "incluidos"
        try:
            p = pistas(json.loads(d.get("pistas") or ""))
        except (ValueError, AttributeError, TypeError):
            raise PostError("ffprobe no entiende el archivo") from None
        if x.get("perfil") == "doblaje" and x.get("original") != "es" and p["audio_sabido"] and not p["audio_es"]:
            x["sin_es"] = True  # se quería en español: si es de una serie seguida, se busca otro (api.mejorables)
        if p["subs_es"]:
            return "incluidos"
        if not hacen_falta(x, p):
            return "no_hacen_falta"
        destino = posixpath.splitext(ruta)[0] + ".es.srt"
        if n := srt_incluido(archivos, v["nombre"], solo):
            if f"{MARCA}escrito" in await self.ssh.run(guion_copiar(en_host(self.opts, posixpath.join(carpeta, n)), destino)):
                return "incluidos"
        if not self.oss.clave:
            return "faltan"
        try:
            h = hash_video(int(d["tam"]), base64.b64decode(d["ini"]), base64.b64decode(d["fin"]))
        except (KeyError, ValueError, binascii.Error):
            h = None
        nombre = posixpath.basename((x.get("antes") or {}).get(v["nombre"], v["nombre"])) if x["pack"] else x["nombre"]
        s = await self.oss.buscar(x["id"], v["temporada"], v["episodio"], nombre, h)
        if not s:
            return "faltan"
        texto = await self.oss.bajar(s["file_id"])
        if f"{MARCA}escrito" not in await self.ssh.run(guion_escribir(destino), timeout=30, input=texto):
            raise PostError("no se ha podido escribir junto al vídeo: revisa los permisos de la carpeta")
        return "bajados"
