"""De lo que contesta cada addon de Stremio a una opción de descarga. Todos dan {"streams": [...]}, pero cada uno
escribe a su manera el nombre, el tamaño, los seeds y los idiomas en un texto pensado para leerlo una persona.

Solo interesan los que traen infoHash: los que dan una URL necesitan un servicio de debrid.

Una opción: hash, nombre (el del torrent), archivo, tamano (bytes), tamano_de ("archivo" | "torrent"), seeds (None =
no lo dice), calidad, idiomas (audio), subs, trackers, fuente (de dónde lo saca el addon) y pack:
None (un episodio o una película), "temporada" o "varias" (más de una temporada, o una colección de películas)."""
import ipaddress
import re
from urllib.parse import urlsplit

HASH40 = re.compile(r"^[0-9a-f]{40}\Z")
MAX_TRACKERS = 20
# Solo la forma sencilla: con «@», barras invertidas o cosas raras, qBittorrent podría entender otro equipo del que se mira aquí
TRACKER = re.compile(r"(?:udp|https?|wss?)://(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?(?:/[!-~]*)?", re.A)
DE_CASA = (".local", ".localhost", ".lan", ".home", ".internal", ".intranet", ".home.arpa")
UNIDADES = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}

SIZE = re.compile(r"(?:💾|📦)\s*([\d.,]+)\s*([KMGT]?)i?B\b", re.I)
SEEDS = re.compile(r"[👤👥]\s*(\d+)")
FLAG = re.compile("[\U0001F1E6-\U0001F1FF]{2}")

# Bandera → idioma. Castellano (es) y latino (lat) se distinguen: hacen falta para elegir doblaje
PAIS = {"ES": "es", "MX": "lat", "AR": "lat", "CO": "lat", "GB": "en", "US": "en", "FR": "fr", "DE": "de", "IT": "it",
        "PT": "pt", "BR": "pt", "JP": "ja", "KR": "ko", "CN": "zh", "TW": "zh", "RU": "ru", "UA": "uk", "PL": "pl",
        "IN": "hi", "TH": "th", "NL": "nl", "SE": "sv", "NO": "no", "DK": "da", "FI": "fi", "TR": "tr", "IL": "he",
        "CZ": "cs", "HU": "hu", "RO": "ro", "GR": "el", "VN": "vi", "ID": "id", "SA": "ar"}
NOMBRES = {"english": "en", "spanish": "es", "latino": "lat", "french": "fr", "german": "de", "italian": "it",
           "portuguese": "pt", "japanese": "ja", "korean": "ko", "chinese": "zh", "russian": "ru", "hindi": "hi",
           "thai": "th", "polish": "pl", "dutch": "nl", "turkish": "tr", "ukrainian": "uk"}
EN_NOMBRE = [(re.compile(p, re.I), k) for p, k in (
    (r"\b(castellano|español|espanol|spa(nish)?)\b", "es"), (r"\b(latino|lat)\b", "lat"),
    (r"\b(ingl[eé]s|english|eng)\b", "en"), (r"\b(japon[eé]s|japanese|jpn|jap)\b", "ja"),
    (r"\b(coreano|korean|kor)\b", "ko"), (r"\b(chino|chinese|mandarin)\b", "zh"),
    (r"\b(true)?french\b|\bvf[fq]\b", "fr"), (r"\b(german|deutsch|ger)\b", "de"), (r"\b(italian[oa]?|ita)\b", "it"),
    (r"\b(portugu[eêé]se?|dublado)\b", "pt"), (r"\b(russian|rus)\b", "ru"), (r"\b(hindi|hin)\b", "hi"))]
SUB_ES = re.compile(r"\b(vose|subs?[ ._-]*(esp|español|espanol|castellano|spa(nish)?|es)|(esp|spa(nish)?)[ ._-]*subs?)\b",
                    re.I)
SUB_EN = re.compile(r"\b(esubs?|(english|eng)[ -]*subs?(titles?|bed)?|subs?[ -]*(english|eng))\b", re.I)
SUB_OTRO = re.compile(r"\b(subs?(titles?)?|legendado)[ ._-]*(french|fr|german|ger|ita(lian[oa]?)?|portugu[eêé]se?|rus(sian)?|hindi)\b", re.I)
LATINO = re.compile(r"\b(español|espanol|spanish|spa)[ -]*(latino|lat)\b", re.I)
# Donde acaba el título y empieza lo demás: el año, la temporada o el episodio
MARCA = re.compile(r"\b(19|20)\d\d\b|\bs\d{1,2}\b|\bs\d{1,2}[ -]*e\d|\b\d{1,2}x\d{1,3}\b|\b(temporada|season)\b", re.I)

# 1440p y 2K cuentan como 1080p: el salto de verdad es a 4K
CALIDAD = [(re.compile(p, re.I), k) for p, k in (
    (r"\b(cam(rip)?|hd-?cam|hd-?ts|telesync|telecine|screener|dvdscr)\b", "cam"),
    (r"\b(2160[pi]?|4k|uhd)\b", "2160p"), (r"\b(1080[pi]?|1440[pi]?|2k)\b", "1080p"), (r"\b720[pi]?\b", "720p"),
    (r"\b(480|576)[pi]?\b", "480p"), (r"\b(xvid|divx)\b", "480p"))]  # un XviD sin resolución en el nombre es SD

# «S01E02», «1x02», «6X6», «S01E01-E10», «S06E01-02-03», «S1E1-6 of 6». Lo de detrás no puede ser la calidad («- 720p»)
EPISODIO = re.compile(r"\bs(\d{1,2})[ ._-]*e(\d{1,3})(?!\d)((?:(?:\s*-\s*(?:s\d{1,2})?e?|e)\d{1,3}(?![\dpi]))*)"
                      r"|\b(\d{1,2})x(\d{1,3})(?!\d)((?:\s*-\s*(?:\d{1,2}x)?\d{1,3}(?![\dpi]))*)\b", re.I)
TEMPORADAS = re.compile(r"\bs(\d{1,2})\s*-\s*s?(\d{1,2})\b|\b(?:seasons?|temporadas?)[ ._:-]*(\d{1,2})\s*(?:-|a|to)\s*(\d{1,2})\b", re.I)
SUELTO = re.compile(r"\.(mkv|mp4|avi|m4v|ts)$", re.I)                   # el torrent es un solo archivo
# «[Cap.601]» y «[Cap.601_608]», como lo escriben las webs españolas
CAP = re.compile(r"\bcap[ ._]*(\d{1,2})(\d\d)(?:[ ._-]+(?:cap[ ._]*)?\d{0,2}(\d\d))?(?!\d)", re.I)
# «[Grupo] Título - 01 (1080p)», «… - 03 Uncensored»
ANIME = re.compile(r"\s-\s(\d{2,4})(v\d)?(?=\s*(\(|\[|$)|\s+(uncensored|repack|end|fin|web|bd|raw|multi|\d{3,4}p)\b)", re.I)
EP = re.compile(r"\bep?\s?(\d{2,3})(?:\s*-\s*(?:ep?\s?)?(\d{2,3}))?(?![\dpi])", re.I)     # «EP03», «E01-E06»
# «[Grupo] Título [08][1080p]» y «[01-12]»: así los numeran los grupos asiáticos. 264, 720… no son episodios
CORCHETE = re.compile(r"[\[【](?!264|265|480|576|720)(\d{2,3})(?:\s?-\s?(\d{2,3}))?(?:\s?(?:v\d|end|fin))?[\]】]", re.I)
DELANTE = re.compile(r"\s*[\[【]([^\]】]{1,40})[\]】]")
DETRAS = re.compile(r"-\s?([A-Za-z][A-Za-z0-9]{1,19})\s*(?:[\[(][^\])]*[\])]\s*)*\Z")
NO_GRUPO = {"dl", "rip", "ray", "hd", "lat", "dual", "dub", "sub", "subs", "multi", "castellano"}
COLECCION = re.compile(r"(?<!criterion )\bcollection\b|\b(colecci[oó]n|(tri|quadri|tetra|duo)log(y|[ií]a)|antholog(y|[ií]a)|"
                       r"filmograph?[iíy]a?|\d+[ -]*(movies|films|pel[ií]culas))\b", re.I)
SERIE_ENTERA = re.compile(r"\b(complete[ ._-]*series|serie[ ._-]*completa|all[ ._-]*seasons)\b", re.I)


CALIDAD_SUELTA = re.compile(r"\b(\d{3,4}p|[24]k|uhd|web|hdtv|bluray|x26[45])\b", re.I)


def bytes_de(num: str, unidad: str) -> int | None:
    try:
        return int(float(num.replace(",", ".")) * UNIDADES[unidad.upper() + "B"])
    except (ValueError, KeyError):
        return None


def calidad(*textos: str) -> str | None:
    """Del nombre del archivo o del torrent; si no lo dice, de la etiqueta del addon."""
    for t in textos:
        for rx, k in CALIDAD:
            if rx.search(re.sub(r"[._]", " ", t or "")):
                return k
    return None


def banderas(texto: str) -> list[str]:
    out = []
    for f in FLAG.findall(texto or ""):
        k = PAIS.get("".join(chr(ord(c) - 0x1F1E6 + 65) for c in f))
        if k and k not in out:
            out.append(k)
    return out


def sin_titulo(nombre: str) -> str:
    """Lo que va detrás del título, y lo que vaya entre corchetes: «The Spanish Apartment 2002» no está en español."""
    m = MARCA.search(nombre)
    if not m:
        return nombre
    return " ".join([*re.findall(r"[\[(]([^\])]*)[\])]", nombre[:m.start()]), nombre[m.start():]])


def idiomas_del_nombre(nombre: str) -> list[str]:
    n = sin_titulo(re.sub(r"[._]", " ", nombre or ""))
    n = LATINO.sub("latino", SUB_OTRO.sub(" ", SUB_EN.sub(" ", SUB_ES.sub(" ", n))))  # «Sub Esp» no es audio en español
    return [k for rx, k in EN_NOMBRE if rx.search(n)]


def episodios_de(nombre: str) -> tuple[int, int, int] | None:
    """(temporada, primero, último) de lo que dice un nombre. Uno suelto: primero == último."""
    n = re.sub(r"[._]", " ", nombre or "")
    if m := EPISODIO.search(n):
        s, e, resto = int(m[1] or m[4]), int(m[2] or m[5]), re.sub(r"(?i)s\d+(?=e)|\d+x", "", m[3] or m[6] or "")
        return s, e, max([e, *map(int, re.findall(r"\d+", resto))])
    if m := CAP.search(n):
        return int(m[1]), int(m[2]), max(int(m[2]), int(m[3] or 0))
    return None


def sueltos_de(nombre: str) -> tuple[int, int] | None:
    """(primero, último) cuando solo se dice el número, sin la temporada: lo habitual en el anime."""
    n = re.sub(r"[._]", " ", nombre or "")
    if m := ANIME.search(n):
        return int(m[1]), int(m[1])
    if m := CORCHETE.search(n) or EP.search(n):
        return int(m[1]), max(int(m[1]), int(m[2] or 0))
    return None


def version(o: dict) -> tuple[str, str]:
    """(quién lo ha hecho, calidad): lo que hace que dos episodios sean «de la misma versión». El grupo va delante, entre
    corchetes, o detrás de un guion; las webs españolas no lo ponen, y entonces vale la web."""
    n = SUELTO.sub("", o["nombre"]).strip()
    m = DELANTE.match(n)
    if m and not CALIDAD_SUELTA.search(m[1]) and not m[1].strip().isdigit():
        return m[1].strip(), o["calidad"] or ""
    m = DETRAS.search(n)
    if m and m[1].lower() not in NO_GRUPO:
        return m[1], o["calidad"] or ""
    return (o["fuente"] if CAP.search(n) else ""), o["calidad"] or ""


def parecido(a: str, b: str) -> float:
    """De 0 a 1, cuánto se parecen dos nombres sin contar los números: distingue «UNCENSORED» de «BILI» en un mismo grupo."""
    x, y = ({p for p in re.findall(r"\w+", n.lower().replace("_", " ")) if not re.search(r"\d", p)} for n in (a, b))
    return len(x & y) / (len(x | y) or 1)


def es_pack(nombre: str) -> str | None:
    """Solo para series. Un nombre que no dice episodio es un pack: es como se anuncian las temporadas enteras."""
    n = re.sub(r"[._]", " ", nombre or "")
    if SERIE_ENTERA.search(n) or ((m := TEMPORADAS.search(n)) and not EPISODIO.search(n)
                                  and len({int(x) for x in m.groups() if x}) > 1):
        return "varias"
    if x := episodios_de(nombre):
        return "temporada" if x[2] > x[1] else None
    if x := sueltos_de(nombre):
        return "temporada" if x[1] > x[0] else None
    return None if SUELTO.search(nombre or "") else "temporada"


def es_coleccion(nombre: str) -> str | None:
    """Solo para películas: un torrent con muchas («Trilogy», «27 Movies»). «Criterion Collection» es una edición."""
    return "varias" if COLECCION.search(re.sub(r"[._]", " ", nombre or "")) else None


def ip_publica(ip: str) -> bool:
    """Solo las de internet: ni de casa, ni de Tailscale, ni del propio equipo. False también si no es una IP."""
    try:
        d = ipaddress.ip_address(ip.partition("%")[0])
    except ValueError:
        return False
    d = getattr(d, "ipv4_mapped", None) or d
    return d.is_global and not d.is_multicast


def _de_fuera(host: str) -> bool:
    """Si por el nombre puede estar en internet. A qué IP apunta se mira al añadirlo (descargas.publicos)."""
    if ":" in host or host.rpartition(".")[2].isdigit():
        return ip_publica(host)
    return "." in host and not host.endswith(DE_CASA)


def trackers(sources) -> list[str]:
    """Los trackers del stream, sin los que apuntan a la red de casa (los elige un tercero y los visita qBittorrent)."""
    out = []
    for s in sources if isinstance(sources, list) else []:
        if not isinstance(s, str) or not s.startswith("tracker:"):
            continue
        t = s[8:].strip()
        try:
            u = urlsplit(t)
            host = (u.hostname or "").rstrip(".")
        except ValueError:
            continue
        if not TRACKER.fullmatch(t) or "\\" in t or not _de_fuera(host):
            continue
        if t not in out:
            out.append(t)
    return out[:MAX_TRACKERS]


def _texto(s: dict) -> str:
    return str(s.get("title") or s.get("description") or "")


def _hints(s: dict) -> dict:
    return s["behaviorHints"] if isinstance(s.get("behaviorHints"), dict) else {}


def _comun(s: dict, texto: str) -> dict:
    """Lo que casi todos escriben igual."""
    size = SIZE.search(texto)
    seeds = SEEDS.search(texto)
    exacto = _hints(s).get("videoSize")
    return {"archivo": str(_hints(s).get("filename") or ""), "fuente": "", "subs": [], "idiomas": banderas(texto),
            "tamano": exacto if isinstance(exacto, int) and exacto > 0 else bytes_de(*size.groups()) if size else None,
            "seeds": int(seeds[1]) if seeds else None}


def torrentio(s: dict) -> dict:
    """«<torrent>\\n<ruta del archivo>\\n👤 5 💾 1.2 GB ⚙️ <web>\\n🇬🇧 / 🇪🇸». El tamaño es el del archivo."""
    t = _texto(s)
    o = _comun(s, t)
    src = re.search(r"⚙️?\s*(.+)", t)
    return {**o, "nombre": t.split("\n")[0], "fuente": src[1].strip() if src else "", "tamano_de": "archivo"}


def comet(s: dict) -> dict:
    """«📄 <torrent o archivo>\\n📹 …\\n👤 1 💾 1.1 GB 🔎 StremThru|Knaben\\n🇪🇸»."""
    t = _texto(s)
    o = _comun(s, t)
    nombre = re.search(r"📄\s*(.+)", t)
    src = re.search(r"🔎\s*(.+)", t)
    return {**o, "nombre": nombre[1].strip() if nombre else o["archivo"], "fuente": src[1].strip() if src else "",
            "tamano_de": "archivo"}


def peerflix(s: dict) -> dict:
    """Como Torrentio, con 🌐 en vez de ⚙️ y (en la versión nueva) campos propios."""
    t = _texto(s)
    o = _comun(s, t)
    src = re.search(r"🌐\s*(.+)", t)
    lineas = t.split("\n")
    if not o["archivo"] and len(lineas) > 1 and not SIZE.search(lineas[1]) and not FLAG.search(lineas[1]):
        o["archivo"] = lineas[1].strip()
    return {**o, "nombre": lineas[0], "fuente": src[1].strip() if src else "", "tamano_de": "archivo"}


def torrentclaw(s: dict) -> dict:
    """«TrueSpec Verified»: han mirado las pistas del archivo. El nombre solo está en behaviorHints; 🔊 y 🗣️ son el audio, 💬 los subtítulos. 💾 es el torrent entero."""
    t = _texto(s)
    h = _hints(s)
    audio = " ".join(x for x in t.split("\n") if x.startswith(("🔊", "🗣")))
    subs = " ".join(x for x in t.split("\n") if x.startswith("💬"))
    size = SIZE.search(t)
    o = _comun(s, t)
    entero = bytes_de(*size.groups()) if size else None
    # El redondeo de «1.1 GB» no da para saber si es lo mismo que el archivo: el dato exacto, salvo que difiera de verdad
    if entero and o["tamano"] and entero > o["tamano"] * 1.3:
        o["tamano"], de = entero, "torrent"
    else:
        de = "torrent" if not h.get("folderName") else "archivo"
    return {**o, "nombre": str(h.get("folderName") or h.get("filename") or ""), "idiomas": banderas(audio),
            "subs": banderas(subs), "tamano_de": de, "consta": "TrueSpec Verified" in t and bool(banderas(audio))}


def meteor(s: dict) -> dict:
    """«📄 <nombre>\\n📺 1080p | webdl\\n🔊 eac3\\n🌐 <audio>\\n💬 <subtítulos>\\n💾 1.4 GiB 👥 74 seeders ⚙️ <grupo>»."""
    t = _texto(s)
    nombre, audio, subs = (re.search(p, t) for p in (r"📄\s*(.+)", r"🌐\s*(.+)", r"💬\s*(.+)"))
    return {**_comun(s, t), "nombre": nombre[1].strip() if nombre else str(_hints(s).get("filename") or ""),
            "idiomas": banderas(audio[1]) if audio else [], "subs": banderas(subs[1]) if subs else [], "tamano_de": "archivo"}


def mediafusion(s: dict) -> dict:
    """Plantilla por defecto: «📺 WEB-DL 🎞️ …\\n📦 1.2 GB / 10 GB 👤 5\\n🌐 English + Spanish\\n🔗 <fuente>»."""
    t = _texto(s)
    o = _comun(s, t)
    langs = re.search(r"🌐\s*(.+)", t)
    src = re.search(r"🔗\s*([^|\n]+)", t)
    o["idiomas"] = [NOMBRES[x] for x in (w.strip().lower() for w in langs[1].split("+")) if x in NOMBRES] if langs else []
    return {**o, "nombre": str(_hints(s).get("folderName") or o["archivo"]), "fuente": src[1].strip() if src else "",
            "tamano_de": "archivo"}


def magnetio(s: dict) -> dict:
    """«<torrent>\\nBluRay · x265\\n👥 5 💾 1.2 GB ⚙️ <web>», con las banderas en el nombre del stream."""
    o = torrentio(s)
    o["idiomas"] = banderas(str(s.get("name") or "")) or o["idiomas"]
    return o


def generico(s: dict) -> dict:
    """Un addon que no conocemos: el nombre, del archivo o de la primera línea que no sea solo adornos."""
    t = _texto(s)
    o = _comun(s, t)
    linea = next((x.strip() for x in t.split("\n") if re.search(r"\w{3}", x) and not SIZE.search(x)), "")
    return {**o, "nombre": linea or o["archivo"] or str(s.get("name") or ""), "tamano_de": "archivo"}


FORMATOS = {"torrentio": torrentio, "comet": comet, "peerflix": peerflix, "torrentclaw": torrentclaw,
            "mediafusion": mediafusion, "meteor": meteor, "magnetio": magnetio, "generico": generico}


def parsear(formato: str, data, tipo: str) -> tuple[list[dict], int]:
    """(opciones con infoHash, cuántos streams no sirven por no traerlo). Un stream raro no tira los demás."""
    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list):
        raise ValueError("la respuesta no trae streams")
    fn, out, inutiles = FORMATOS.get(formato, generico), [], 0
    for s in streams:
        if not isinstance(s, dict):
            continue
        h = str(s.get("infoHash") or "").lower()
        if not HASH40.match(h):
            inutiles += bool(s.get("url"))  # los avisos («hazte premium») no son streams
            continue
        try:
            o = fn(s)
        except Exception:  # noqa: BLE001 — su formato ha cambiado: lo que se entienda sin adaptador
            o = generico(s)
        nombre = " ".join(o["nombre"].split())[:300] or h
        texto = f"{nombre} {o['archivo']}"
        subs = list(dict.fromkeys(o["subs"] + (["es"] if SUB_ES.search(re.sub(r"[._]", " ", texto)) else [])))
        del_nombre = list(dict.fromkeys(idiomas_del_nombre(nombre) + idiomas_del_nombre(o["archivo"])))
        idiomas = list(dict.fromkeys(o["idiomas"] + del_nombre))
        if "es" in subs and "es" not in del_nombre and "es" not in o["subs"]:
            idiomas = [k for k in idiomas if k != "es"]  # «Sub Esp»: la bandera 🇪🇸 es por los subtítulos
        if "lat" in del_nombre and "es" not in del_nombre:
            idiomas = [k for k in idiomas if k != "es"]  # «Español Latino»: la bandera 🇪🇸 es por «Español»
        tramo = (episodios_de(nombre) or (0, *(sueltos_de(nombre) or (0, 0)))) if tipo == "series" else None
        out.append({"hash": h, "nombre": nombre, "archivo": o["archivo"][:300], "tamano": o["tamano"],
                    "tamano_de": o["tamano_de"], "seeds": o["seeds"], "fuente": o["fuente"][:80],
                    "calidad": calidad(nombre, o["archivo"], str(s.get("name") or "")),
                    "idiomas": idiomas, "subs": subs, "consta": bool(o.get("consta")), "trackers": trackers(s.get("sources")),
                    "pack": es_pack(nombre) if tipo == "series" else es_coleccion(nombre),
                    "tramo": list(tramo[1:]) if tramo and tramo[2] > tramo[1] else None})
    return out, inutiles
