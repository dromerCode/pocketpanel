"""Comprueba que unas webs responden y cuánto le queda a su certificado, y avisa de los cambios."""
import asyncio
import copy
import json
import logging
import os
import socket
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography import x509

from .npm import HOST_RE

DOWN_AFTER = 2  # fallos seguidos antes de avisar (un fallo suelto no es una caída)
ANSWERS = (401, 403, 404)  # la web está en marcha: pide contraseña, no deja pasar o no tiene portada


log = logging.getLogger(__name__)
FILE = "webs.json"
# muted: webs que se vigilan pero no avisan; strict_http: que ANSWERS cuente como caída
DEFAULTS = {"extra": [], "interval": 5, "cert_warn_days": 14, "muted": [], "strict_http": False}
MAX_EXTRA = 100
MAX_MUTED = 500
MAX_REDIRECTS = 10
NPM_TIMEOUT = 30  # login + lista de hosts; si tarda más, se sigue con la última lista buena


class WebsError(ValueError):
    pass


def _clean(data) -> dict:
    if not isinstance(data, dict):
        raise WebsError("ajustes no válidos")
    out = {k: data.get(k, default) for k, default in DEFAULTS.items()}
    extra = out["extra"]
    if not isinstance(extra, list) or len(extra) > MAX_EXTRA:
        raise WebsError(f"las webs extra tienen que ser una lista de como mucho {MAX_EXTRA}")
    urls = []
    for value in extra:
        url = value.strip().rstrip("/") if isinstance(value, str) else ""
        try:
            p = urlsplit(url)
            if "@" in p.netloc:  # saldría en la ficha, en los avisos y en los registros; tampoco se repite aquí
                raise WebsError("una dirección no puede llevar usuario ni contraseña (lo de antes de la @)")
            if p.scheme not in ("http", "https") or not p.hostname or p.port == 0:
                raise ValueError
            httpx.URL(url)
        except WebsError:
            raise
        except (ValueError, httpx.InvalidURL) as e:
            raise WebsError(f"URL no válida: {url or '(vacía)'}") from e
        if url not in urls:
            urls.append(url)
    for k, lo, hi in (("interval", 1, 1440), ("cert_warn_days", 1, 90)):
        v = out[k]
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise WebsError(f"{k}: tiene que ser un número entre {lo} y {hi}")
    out["extra"] = urls
    muted = out["muted"]
    if not isinstance(muted, list) or not all(isinstance(u, str) for u in muted):
        raise WebsError("las webs silenciadas tienen que ser una lista de direcciones")
    out["muted"] = list(dict.fromkeys(muted))
    if len(out["muted"]) > MAX_MUTED:
        raise WebsError(f"no se pueden silenciar más de {MAX_MUTED} webs")
    if not isinstance(out["strict_http"], bool):
        raise WebsError("strict_http: tiene que ser sí o no")
    return out


def _usable(urls: list) -> list:
    """Sin las que ya no valen: una mala no se lleva por delante a las demás."""
    out = []
    for url in urls:
        try:
            out += _clean({"extra": [url]})["extra"]
        except WebsError as e:
            log.warning("webs: se deja de vigilar una web de %s (%s)", FILE, e)
    return out


def load_webs(data_dir: str) -> dict:
    """Lo guardado. Lo que falte (un archivo de antes de existir ese ajuste) o no valga
    queda por defecto, sin perder el resto."""
    out = copy.deepcopy(DEFAULTS)
    try:
        data = json.loads((Path(data_dir) / FILE).read_text())
    except (OSError, ValueError, RecursionError):
        return out
    for key in DEFAULTS.keys() & data.keys() if isinstance(data, dict) else ():
        try:
            if key == "extra" and isinstance(data[key], list):
                data[key] = _usable(data[key])
            out[key] = _clean({key: data[key]})[key]
        except WebsError as e:
            log.warning("webs: ajuste no válido en %s (%s); se usa el de por defecto", FILE, e)
    return out


def save_webs(data_dir: str, data) -> dict:
    clean = _clean(data)
    path = Path(data_dir)
    path.mkdir(parents=True, exist_ok=True)
    tmp = path / f".{FILE}.tmp"
    tmp.write_text(json.dumps(clean))
    os.replace(tmp, path / FILE)
    return clean


def migrate_sites(data_dir: str, legacy: dict | None) -> bool:
    """Pasa las URLs de «Webs y certificados» al widget Webs una sola vez."""
    if not isinstance(legacy, dict) or (Path(data_dir) / FILE).exists():
        return False
    data = {"extra": []}
    urls = legacy.get("urls")
    if isinstance(urls, list):
        for url in urls:
            if not isinstance(url, str):
                continue
            try:
                clean = _clean({"extra": [url]})["extra"][0]
            except WebsError:
                log.warning("webs: se omite una URL no válida del módulo antiguo")
                continue
            if clean not in data["extra"]:
                if len(data["extra"]) >= MAX_EXTRA:
                    log.warning("webs: se ha alcanzado el límite de %s webs extra", MAX_EXTRA)
                    break
                data["extra"].append(clean)
    for key in ("interval", "cert_warn_days"):
        try:
            data[key] = _clean({key: legacy.get(key, DEFAULTS[key])})[key]
        except WebsError as e:
            log.warning("webs: ajuste no válido del módulo antiguo (%s); se usa %s", e, DEFAULTS[key])
    save_webs(data_dir, data)
    log.info("webs: las URLs del módulo «Webs y certificados» pasan al widget Webs; modules.sites de config.yml ya no se usa")
    return True


def npm_hosts_urls(hosts: list[dict]) -> list[str]:
    out = []
    for host in hosts or []:
        if host.get("enabled"):
            scheme = "https" if host.get("certificate_id") else "http"
            out.extend(f"{scheme}://{d}" for d in host.get("domain_names") or [] if isinstance(d, str) and HOST_RE.fullmatch(d))
    return out


def label(url: str) -> str:
    u = urlsplit(url)
    return (u.netloc.rpartition("@")[2] + u.path).rstrip("/")


def for_agents(state: dict) -> dict:
    """Lo que ve una clave de agente: sin los parámetros de las direcciones, donde puede ir un token."""
    return {**state, "sites": [{**s, "url": urlsplit(s["url"])._replace(query="", fragment="").geturl()} for s in state["sites"]],
            "settings": {k: v for k, v in state["settings"].items() if k not in ("extra", "muted")}}


def verdict(status: int, strict: bool = False) -> dict:
    """Si ese código cuenta como que la web responde."""
    ok = status < 400 or (status in ANSWERS and not strict)
    return {"ok": ok, "error": None if ok else f"HTTP {status}"}


async def _status(http: httpx.AsyncClient, url: str, timeout: float) -> int:
    """El código final, sin leer ningún cuerpo. Las redirecciones van a mano porque httpx se baja el de cada una."""
    req = http.build_request("GET", url, timeout=timeout)
    for _ in range(MAX_REDIRECTS + 1):
        r = await http.send(req, stream=True, follow_redirects=False)
        await r.aclose()
        if r.next_request is None:
            return r.status_code
        req = r.next_request
    raise httpx.TooManyRedirects("demasiadas redirecciones", request=req)


async def check_site(http: httpx.AsyncClient, url: str, timeout: float = 10, strict: bool = False) -> dict:
    t0 = time.monotonic()
    try:
        async with asyncio.timeout(timeout):  # el de httpx es por lectura: a trocitos no saltaría nunca
            code = await _status(http, url, timeout)
        return {"status": code, "ms": round((time.monotonic() - t0) * 1000), **verdict(code, strict)}
    except TimeoutError:
        return {"ok": False, "status": None, "ms": None, "error": f"no contesta en {timeout:g} s"}
    except httpx.HTTPError as e:
        return {"ok": False, "status": None, "ms": None, "error": str(e) or type(e).__name__}


def _cert_days_sync(host: str, port: int) -> int | None:
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # queremos la fecha aunque esté caducado
    with socket.create_connection((host, port), timeout=8) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as s:
            der = s.getpeercert(binary_form=True)
    if not der:
        return None
    exp = x509.load_der_x509_certificate(der).not_valid_after_utc
    return (exp - datetime.now(timezone.utc)).days


async def cert_days(url: str) -> int | None:
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        return None
    try:
        return await asyncio.to_thread(_cert_days_sync, u.hostname, u.port or 443)
    except (OSError, ssl.SSLError, ValueError, KeyError):
        return None


class SiteMonitor:
    def __init__(self, data_dir, npm_urls, http: httpx.AsyncClient | None = None, cert_days=cert_days, today=None):
        self.data_dir = data_dir
        self.npm_urls = npm_urls
        self.settings = load_webs(data_dir)
        self._npm: list[str] = []
        self.http = http or httpx.AsyncClient(verify=False)  # la caducidad la miramos aparte
        self.cert_days = cert_days
        self.today = today or (lambda: time.strftime("%Y-%m-%d"))
        self.results: dict[str, dict] = {}
        self._fails: dict[str, int] = {}
        self._down: set[str] = set()
        self._cert_warned: dict[str, str] = {}

    def set_settings(self, data) -> dict:
        """Lo que no venga se queda como está: un formulario sin las silenciadas no las borra."""
        strict = self.settings["strict_http"]
        self.settings = save_webs(self.data_dir, {**self.settings, **data} if isinstance(data, dict) else data)
        if self.settings["strict_http"] != strict:
            self._rejudge()
        return self.settings

    def _rejudge(self) -> None:
        """Al cambiar qué cuenta como caída: lo ya visto se mira con la regla nueva, sin avisar de una
        recuperación falsa."""
        for url, r in self.results.items():
            if r["status"] in ANSWERS:
                r.update(verdict(r["status"], self.settings["strict_http"]))
                self._fails[url] = 0
                self._down.discard(url)

    def set_muted(self, url, muted) -> dict:
        if not isinstance(url, str) or not isinstance(muted, bool):
            raise WebsError("falta la web o si se silencia")
        if muted and url not in self.urls():
            raise WebsError("esa web ya no se vigila")
        rest = [u for u in self.settings["muted"] if u != url]
        return self.set_settings({"muted": [*rest, url] if muted else rest})

    def urls(self) -> list[str]:
        return sorted(dict.fromkeys(self._npm + self.settings["extra"]),
                      key=lambda u: (urlsplit(u).hostname or "").removeprefix("www."))

    async def _one(self, url: str) -> list:
        r, days = await asyncio.gather(check_site(self.http, url, strict=self.settings["strict_http"]), self.cert_days(url))
        r.update(url=url, name=label(url), cert_days=days, checked=int(time.time()))
        self.results[url] = r
        notes, name = [], r["name"]
        muted = url in self.settings["muted"]
        # Silenciada se sigue contando, pero no se da nada por avisado: si al quitarle el silencio sigue mal, avisa
        if r["ok"]:
            self._fails[url] = 0
            if url in self._down:
                self._down.discard(url)
                if not muted:
                    notes.append((f"{name} vuelve a funcionar", "/#status"))
        else:
            self._fails[url] = self._fails.get(url, 0) + 1
            if self._fails[url] >= DOWN_AFTER and url not in self._down and not muted:
                self._down.add(url)
                notes.append((f"{name} no responde ({r['error']})", "/#status"))
        warn = self.settings["cert_warn_days"]
        if not muted and days is not None and days <= warn and self._cert_warned.get(url) != self.today():
            self._cert_warned[url] = self.today()
            notes.append((f"El certificado de {name} caduca en {days} días" if days >= 0
                          else f"El certificado de {name} ha caducado", "/#status"))
        return notes

    async def check_all(self) -> list:
        try:
            async with asyncio.timeout(NPM_TIMEOUT):
                self._npm = list(await self.npm_urls())
        except Exception as e:
            log.warning("No se han podido actualizar las webs de NPM (%s)", type(e).__name__)
        urls = self.urls()
        for gone in set(self.results) - set(urls):
            self.results.pop(gone)
            self._fails.pop(gone, None)
            self._down.discard(gone)
            self._cert_warned.pop(gone, None)
        out = await asyncio.gather(*(self._one(u) for u in urls))
        return [n for notes in out for n in notes]

    async def tick(self, n: int, now: float) -> list:
        every = self.settings["interval"] * 2  # vueltas de 30 s
        return await self.check_all() if n % every == 0 else []

    def view(self) -> list:
        rows = []
        for url in self.urls():
            row = self.results.get(url) or {
                "url": url, "name": label(url), "ok": None, "status": None, "ms": None,
                "error": None, "cert_days": None, "checked": None,
            }
            rows.append({**row, "source": "npm" if url in self._npm else "extra",
                         "muted": url in self.settings["muted"]})
        return rows
