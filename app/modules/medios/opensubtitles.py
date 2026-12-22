"""OpenSubtitles.com: buscar subtítulos en español y bajarlos. La API, como la usan sus clientes oficiales
(github.com/opensubtitles/mcp.opensubtitles.com): cabecera `Api-Key`, parámetros en orden alfabético y en minúsculas, e
identificadores de IMDb sin «tt» ni ceros delante. Buscar no gasta cuota; cada descarga sí (la de la cuenta, si se
pone usuario y contraseña; si no, la anónima, que es menor).

Español: «es» (sin decir de dónde), «sp» (de España) y «ea» (de América)."""
import re
import time
from datetime import datetime

import httpx

API = "https://api.opensubtitles.com/api/v1"
UA = "pocketpanel v1.0"
IDIOMAS = "ea,es,sp"
SESION = 12 * 3600      # el token dura más, pero así se renueva de sobra
MAX_BYTES = 5 * 1024 * 1024
HOST = re.compile(r"^([a-z0-9-]+\.)*opensubtitles\.com\Z")


class SubsError(Exception):
    """Nunca lleva claves. `hasta`: cuándo se puede volver a intentar (cuota o demasiadas peticiones)."""
    def __init__(self, msg: str, hasta: float | None = None):
        super().__init__(msg)
        self.hasta = hasta


def hash_video(tam: int, inicio: bytes, fin: bytes) -> str | None:
    """El hash de OpenSubtitles: tamaño + los primeros y los últimos 64 KiB. Si coincide, van sincronizados seguro."""
    if tam < 131072 or len(inicio) != 65536 or len(fin) != 65536:
        return None
    h = tam
    for b in (inicio, fin):
        h += sum(int.from_bytes(b[i:i + 8], "little") for i in range(0, 65536, 8))
    return f"{h & 0xFFFFFFFFFFFFFFFF:016x}"


def _trozos(nombre: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (nombre or "").lower()) if len(t) > 1}


def elegir(datos: list, release: str) -> dict | None:
    """El mejor: los del mismo archivo, luego los de España o sin especificar, luego el que más se parezca al nombre
    del torrent (los de otra edición van desfasados), y a igualdad, sin descripciones para sordos y el más bajado."""
    nuestro = _trozos(release)
    out = []
    for d in datos:
        a = d.get("attributes") if isinstance(d, dict) else None
        if not isinstance(a, dict) or a.get("foreign_parts_only") or a.get("ai_translated") or a.get("machine_translated"):
            continue
        fs = [f for f in a.get("files") or [] if isinstance(f, dict) and isinstance(f.get("file_id"), int)]
        if len(fs) != 1:  # partidos en varios CD: no valen para un solo archivo
            continue
        suyo = _trozos(a.get("release") or fs[0].get("file_name"))
        parecido = round(len(nuestro & suyo) / len(nuestro | suyo), 1) if nuestro and suyo else 0
        out.append(((not a.get("moviehash_match"), str(a.get("language")).lower() == "ea", -parecido,
                     bool(a.get("hearing_impaired")), not a.get("from_trusted"), -(a.get("download_count") or 0)),
                    {"file_id": fs[0]["file_id"], "idioma": "lat" if str(a.get("language")).lower() == "ea" else "es",
                     "exacto": bool(a.get("moviehash_match")), "release": str(a.get("release") or "")[:200]}))
    return min(out, key=lambda x: x[0])[1] if out else None


def a_texto(b: bytes) -> str:
    """Los subtítulos viejos en español vienen en Windows-1252: todo a UTF-8, para que las tildes se vean."""
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return b.decode(enc).replace("\r\n", "\n").replace("\x00", "")
        except UnicodeDecodeError:
            continue
    return ""


class OpenSubtitles:
    def __init__(self, http: httpx.AsyncClient, clave: str, usuario: str = "", contrasena: str = "", clock=time.time):
        self.http, self.clave, self.clock = http, (clave or "").strip(), clock
        self.usuario, self.contrasena = (usuario or "").strip(), contrasena or ""
        self._token, self._hasta, self._base = "", 0.0, API
        self.quedan: int | None = None

    async def _pedir(self, metodo: str, ruta: str, *, params=None, json=None, sesion=False, reintento=False) -> dict:
        h = {"Api-Key": self.clave, "User-Agent": UA, "Accept": "application/json"}
        base = API
        if sesion and self.usuario and self.contrasena:
            await self._entrar()
            h["Authorization"], base = f"Bearer {self._token}", self._base
        try:
            r = await self.http.request(metodo, f"{base}{ruta}", params=params, json=json, headers=h, timeout=20)
        except (httpx.HTTPError, UnicodeError) as e:
            raise SubsError(f"OpenSubtitles no responde ({type(e).__name__})") from None
        try:
            d = r.json()
        except ValueError:
            d = None
        if r.status_code == 200 and isinstance(d, dict):
            return d
        if r.status_code == 401 and "Authorization" in h and not reintento:
            self._token = ""
            return await self._pedir(metodo, ruta, params=params, json=json, sesion=sesion, reintento=True)
        raise self._error(r, d if isinstance(d, dict) else {}, ruta)

    def _error(self, r: httpx.Response, d: dict, ruta: str) -> SubsError:
        ahora = self.clock()
        if r.status_code == 406:
            hasta = ahora + 6 * 3600
            try:
                hasta = datetime.fromisoformat(str(d.get("reset_time_utc")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
            return SubsError("se ha acabado la cuota de descargas de OpenSubtitles", min(max(hasta, ahora + 600), ahora + 86400))
        if r.status_code == 429:
            return SubsError("OpenSubtitles pide ir más despacio", ahora + 600)
        if r.status_code == 401:
            return SubsError("OpenSubtitles no acepta el usuario o la contraseña" if ruta == "/login"
                             else "OpenSubtitles no acepta la sesión")
        if r.status_code == 403:
            return SubsError("OpenSubtitles no acepta la API key")
        return SubsError(f"OpenSubtitles: HTTP {r.status_code}", ahora + 3600 if r.status_code >= 500 else None)

    async def _entrar(self) -> None:
        if self._token and self.clock() < self._hasta:
            return
        d = await self._pedir("POST", "/login", json={"username": self.usuario, "password": self.contrasena})
        if not isinstance(d.get("token"), str):
            raise SubsError("OpenSubtitles ha contestado algo que no se entiende")
        self._token, self._hasta = d["token"], self.clock() + SESION
        # Las cuentas VIP tienen servidor propio. La sesión solo se manda a uno suyo
        host = re.sub(r"^https?://|/.*$", "", str(d.get("base_url") or "").lower())
        self._base = f"https://{host}/api/v1" if HOST.match(host) else API

    async def comprobar(self) -> None:
        """SubsError si la clave o la cuenta no valen. No gasta cuota."""
        await self._pedir("GET", "/subtitles", params={"imdb_id": "63350", "languages": IDIOMAS})
        if self.usuario and self.contrasena:
            self._token = ""
            await self._entrar()

    async def buscar(self, iid: str, temporada: int | None, episodio: int | None, release: str,
                     hash_: str | None = None) -> dict | None:
        num = iid.removeprefix("tt").lstrip("0")
        p = {"ai_translated": "exclude", "languages": IDIOMAS}
        if episodio is None:
            p["imdb_id"] = num
        else:
            p |= {"parent_imdb_id": num, "season_number": temporada, "episode_number": episodio}
        if hash_:
            p["moviehash"] = hash_
        d = await self._pedir("GET", "/subtitles", params={k: str(p[k]) for k in sorted(p)})
        return elegir(d.get("data") if isinstance(d.get("data"), list) else [], release)

    async def bajar(self, file_id: int) -> str:
        d = await self._pedir("POST", "/download", json={"file_id": file_id, "sub_format": "srt"}, sesion=True)
        self.quedan = d["remaining"] if isinstance(d.get("remaining"), int) else None
        link = str(d.get("link") or "")
        if not link.startswith("https://"):
            raise SubsError("OpenSubtitles no ha dado el enlace de descarga")
        try:
            r = await self.http.get(link, headers={"User-Agent": UA}, timeout=30, follow_redirects=True)
        except httpx.HTTPError as e:
            raise SubsError(f"no se han podido bajar los subtítulos ({type(e).__name__})") from None
        t = a_texto(r.content) if r.status_code == 200 and len(r.content) <= MAX_BYTES else ""
        if "-->" not in t:
            raise SubsError("lo que ha dado OpenSubtitles no son subtítulos")
        return t
