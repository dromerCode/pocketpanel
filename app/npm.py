"""Nginx Proxy Manager: la cuenta del panel (una para todos los módulos) y un cliente de su API.

La cuenta (correo y contraseña de NPM) se guarda en data/secrets.json, sección «npm», y nunca sale por la API. Un módulo
puede aportar una de donde ya la tuviera (`sources`, p. ej. Clientes desde el host) y enterarse cuando se cambia
(`on_save`, p. ej. Clientes la copia para sus scripts)."""
import asyncio
import ipaddress
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from .secrets import load_secrets, save_secrets

log = logging.getLogger(__name__)
DEFAULT_API = "http://127.0.0.1:81"

DOMAIN_RE = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
NPM_IMAGE_RE = re.compile(r"nginx-proxy-manager", re.I)
# Lo que se añade a un host nuevo: descargas grandes sin pasar por el disco del proxy
# Lo que lleva el host que crea el panel: la IP del visitante es la de la conexión (NPM, si no, se fía de X-Real-IP si
# llega de la LAN, de Docker o de una CDN, y cualquiera de ahí podría hacerse pasar por otra IP ante el límite de
# intentos de las contraseñas) y descargas grandes sin cortes ni búfer.
ADVANCED = ("set_real_ip_from 127.0.0.1/32;\n"
            "proxy_buffering off;\nproxy_read_timeout 3600s;\nproxy_send_timeout 3600s;")


class NPMError(ValueError):
    """Algo que decirle al usuario (la API contesta 400 con el mensaje)."""


def npm_hint(containers: list) -> dict | None:
    """El contenedor de Nginx Proxy Manager en marcha y la dirección de su API (el puerto de administración, el 81)."""
    for c in containers:
        if c.get("State") != "running" or not NPM_IMAGE_RE.search(c.get("Image") or ""):
            continue
        name = ((c.get("Names") or ["?"])[0]).lstrip("/")
        pub = next((p.get("PublicPort") for p in c.get("Ports") or [] if p.get("PrivatePort") == 81 and p.get("PublicPort")), None)
        if pub:
            return {"name": name, "api": f"http://127.0.0.1:{pub}"}
        ip = next((n.get("IPAddress") for n in ((c.get("NetworkSettings") or {}).get("Networks") or {}).values()
                   if n.get("IPAddress")), "")
        return {"name": name, "api": f"http://{ip}:81" if ip else ""}
    return None


def protected_domain(domains, protected) -> bool:
    return any(d.strip().lower().rstrip(".") in protected for d in domains)


def domain_of(v) -> str:
    d = str(v or "").strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/")
    if not DOMAIN_RE.fullmatch(d):
        raise NPMError("dominio no válido: pon solo el nombre, p. ej. archivos.tudominio.com")
    return d


def api_of(v) -> str:
    try:
        address = str(v or "").strip()
        if any(ord(c) < 33 or c in "\\%?#" for c in address):
            raise ValueError
        u = urlsplit(address)
        if u.scheme not in ("http", "https") or not u.hostname or u.path.strip("/") not in ("", "api") or u.query \
                or u.fragment or "@" in u.netloc or u.port == 0:  # .port falla si no es un puerto
            raise ValueError
    except ValueError:
        raise NPMError("dirección de NPM no válida: p. ej. http://127.0.0.1:81") from None
    return f"{u.scheme}://{u.netloc}/api"


def _expired(c: dict, now: datetime) -> bool:
    try:
        return datetime.strptime(str(c.get("expires_on"))[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc) <= now
    except ValueError:
        return False


def covers(c: dict, domain: str) -> bool:
    names = c.get("domain_names") or []
    return domain in names or f"*.{domain.split('.', 1)[1]}" in names


HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9._-]{0,251}[a-z0-9])?$", re.I)


def parse_forward(v) -> tuple[str, str, int]:
    """El destino de un host: http(s)://host:puerto, con host una IP o el nombre de un contenedor."""
    try:
        u = urlsplit(str(v or "").strip().rstrip("/"))
        host, port = u.hostname, u.port
        if u.scheme not in ("http", "https") or not host or not HOST_RE.match(host) or not port \
                or u.path or u.query or u.fragment or "@" in u.netloc:
            raise ValueError
    except ValueError:
        raise NPMError("destino no válido: p. ej. http://jellyfin:8096 o http://<IP>:8096") from None
    return u.scheme, host, port


def is_managed(h: dict) -> bool:
    """Si el panel puede editarlo: sin access list, sin locations, sin comodines y sin más config avanzada que la suya."""
    adv = (h.get("advanced_config") or "").strip()
    if any("*" in str(d) for d in h.get("domain_names") or []):
        return False
    return not h.get("access_list_id") and not h.get("locations") and adv in ("", ADVANCED.strip())


def _days(expires) -> int | None:
    try:
        exp = datetime.strptime(str(expires)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (exp - datetime.now(timezone.utc)).days


class NPM:
    def __init__(self, api: str, client: httpx.AsyncClient | None = None):
        self.api = api_of(api)
        self.client = client

    async def _req(self, method: str, path: str, token: str | None = None, body=None, timeout: float = 20):
        h = {"Authorization": f"Bearer {token}"} if token else {}
        own = self.client is None
        c = self.client or httpx.AsyncClient(timeout=timeout)
        try:
            r = await c.request(method, self.api + path, json=body, headers=h, timeout=timeout, follow_redirects=False)
        except httpx.TimeoutException:
            raise NPMError("NPM no contesta a tiempo") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise NPMError("no conecta con NPM: revisa la dirección en Conexiones") from None
        finally:
            if own:
                await c.aclose()
        if 300 <= r.status_code < 400:
            raise NPMError("NPM redirige la petición: revisa la dirección en Conexiones")
        if r.status_code == 401:
            raise NPMError("NPM no acepta ese correo y contraseña" if path == "/tokens"
                           else "la sesión de NPM ha caducado: vuelve a conectar")
        if r.status_code >= 400:
            # NPM puede incluir credenciales, rutas o la salida de certbot en el error.
            try:
                msg = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = None
            if r.status_code == 400 and method == "POST":
                for verb in ("enable", "disable"):
                    if path.endswith("/" + verb) and msg == f"Host is already {verb}d":
                        return True
            if msg == "Challenge failed":
                raise NPMError("NPM no pudo validar el dominio: revisa el DNS y el acceso desde internet")
            if msg == "Unsupported provider":
                raise NPMError("NPM no puede renovar este tipo de certificado")
            hint = {
                400: "revisa los datos enviados",
                403: "revisa los permisos de la cuenta",
                404: "no se encontró el recurso: actualiza la lista",
                409: "ya existe: actualiza la lista",
                429: "demasiadas peticiones: espera un poco",
            }.get(r.status_code, "no se pudo completar la operación: revisa el registro de NPM")
            raise NPMError(f"NPM (error {r.status_code}): {hint}")
        try:
            return r.json() if r.content.strip() else None
        except ValueError:
            raise NPMError("eso no parece la API de Nginx Proxy Manager") from None

    async def login(self, email, password) -> str:
        if not isinstance(email, str) or not email.strip() or not isinstance(password, str) or not password:
            raise NPMError("faltan el correo o la contraseña de NPM")
        res = await self._req("POST", "/tokens", body={"identity": email.strip(), "secret": password})
        if not isinstance(res, dict) or not isinstance(res.get("token"), str):
            raise NPMError("eso no parece la API de Nginx Proxy Manager")
        return res["token"]

    async def _host(self, token: str, domain: str) -> dict | None:
        hosts = await self._req("GET", "/nginx/proxy-hosts", token)
        return next((h for h in hosts or [] if domain in (h.get("domain_names") or [])), None)

    async def plan(self, token: str, domain: str) -> dict:
        """Lo que hay ahora en NPM para ese dominio y los certificados que se pueden usar."""
        now = datetime.now(timezone.utc)
        certs = [{"id": c["id"], "name": c.get("nice_name") or ", ".join(c.get("domain_names") or []),
                  "provider": c.get("provider"), "expires": str(c.get("expires_on") or "")[:10], "match": covers(c, domain)}
                 for c in await self._req("GET", "/nginx/certificates", token) or [] if not _expired(c, now)]
        certs.sort(key=lambda c: not c["match"])
        h = await self._host(token, domain)
        host = None
        if h:
            host = {"id": h["id"], "forward": f"{h.get('forward_scheme')}://{h.get('forward_host')}:{h.get('forward_port')}",
                    "others": [d for d in h["domain_names"] if d != domain], "cert": h.get("certificate_id") or 0,
                    "access_list": bool(h.get("access_list_id")), "advanced": bool((h.get("advanced_config") or "").strip()),
                    "enabled": bool(h.get("enabled", True))}
        return {"domain": domain, "certs": certs, "host": host}

    async def apply(self, token: str, domain: str, forward: str, cert, replace=None, protect_ports=()) -> dict:
        """Deja el host de `domain` reenviando a `forward` con HTTPS. cert: id de un certificado o "new" (Let's Encrypt).
        Un host que ya reenvía a otra cosa solo se cambia con replace = su id (lo que se vio en el plan y se confirmó);
        uno que reenvía a un puerto de protect_ports (el del panel), nunca."""
        try:
            u = urlsplit(forward)
            ipaddress.ip_address(u.hostname or "")
            if u.scheme != "http" or not u.port:
                raise ValueError
        except ValueError:
            raise NPMError("primero el paso 1: no sé a qué IP reenviar (pon en «Escuchar en» una IP concreta)") from None
        h = await self._host(token, domain)
        if h and [d for d in h["domain_names"] if d != domain]:
            raise NPMError(f"ese host de NPM también lleva {', '.join(d for d in h['domain_names'] if d != domain)}: "
                           "cambiarlo los rompería; usa otro dominio o sepáralo a mano en NPM")
        if h and h.get("forward_port") in protect_ports:
            raise NPMError(f"{domain} lleva al propio panel: para los enlaces usa otro dominio")
        if h and (h.get("forward_host"), h.get("forward_port")) != (u.hostname, u.port) and replace != h["id"]:
            raise NPMError(f"{domain} ya sirve otra cosa en NPM: pulsa «Comprobar» para ver qué cambiaría y confírmalo")
        if cert == "new":
            c = await self._req("POST", "/nginx/certificates", token, timeout=300, body={
                "provider": "letsencrypt", "nice_name": domain, "domain_names": [domain], "meta": {"dns_challenge": False}})
            cert_id = c["id"]
        elif isinstance(cert, int) and not isinstance(cert, bool) and cert > 0:
            cert_id = cert
        else:
            raise NPMError("elige un certificado")
        body = {"forward_scheme": "http", "forward_host": u.hostname, "forward_port": u.port, "certificate_id": cert_id,
                "ssl_forced": True, "access_list_id": 0, "enabled": True}
        if h:
            await self._req("PUT", f"/nginx/proxy-hosts/{h['id']}", token, body=body)
            return {"id": h["id"], "created": False}
        new = await self._req("POST", "/nginx/proxy-hosts", token, body={
            **body, "domain_names": [domain], "http2_support": True, "block_exploits": True, "allow_websocket_upgrade": False,
            "caching_enabled": False, "hsts_enabled": False, "hsts_subdomains": False, "advanced_config": ADVANCED,
            "meta": {}, "locations": []})
        return {"id": new["id"], "created": True}

    # --- Gestión de hosts y certificados (módulo Dominios) ---

    async def hosts(self, token: str) -> list[dict]:
        return [{"id": h["id"], "domains": list(h.get("domain_names") or []),
                 "forward": f"{h.get('forward_scheme') or 'http'}://{h.get('forward_host')}:{h.get('forward_port')}",
                 "port": h.get("forward_port"), "cert_id": h.get("certificate_id") or 0, "enabled": bool(h.get("enabled")),
                 "websockets": bool(h.get("allow_websocket_upgrade")), "managed": is_managed(h)}
                for h in await self._req("GET", "/nginx/proxy-hosts", token) or []]

    async def _other_cert_users(self, token: str) -> dict[int, list[str]]:
        """Lo que lleva cada certificado además de los proxy hosts: redirecciones, hosts 404 y streams. Borrar uno que
        usa cualquiera de ellos deja a nginx sin su fichero."""
        kinds = ("redirection-hosts", "dead-hosts", "streams")
        redirections, dead, streams = await asyncio.gather(*(self._req("GET", f"/nginx/{k}", token) for k in kinds))
        named = [(h, f"{what} {', '.join(h.get('domain_names') or [])}") for what, hosts in
                 (("la redirección", redirections), ("el host 404", dead)) for h in hosts or []]
        named += [(h, f"el stream del puerto {h.get('incoming_port')}") for h in streams or []]
        out: dict[int, list[str]] = {}
        for h, name in named:
            if h.get("certificate_id"):
                out.setdefault(h["certificate_id"], []).append(name)
        return out

    async def certs(self, token: str, hosts: list[dict]) -> list[dict]:
        """`others`: lo que lo usa sin ser un proxy host; None si la cuenta de NPM no deja verlo."""
        try:
            others = await self._other_cert_users(token)
        except NPMError:
            others = None
        out = []
        for c in await self._req("GET", "/nginx/certificates", token) or []:
            out.append({"id": c["id"], "name": c.get("nice_name") or ", ".join(c.get("domain_names") or []),
                        "domains": list(c.get("domain_names") or []), "provider": c.get("provider"),
                        "expires": str(c.get("expires_on") or "")[:10], "days": _days(c.get("expires_on")),
                        "used_by": [h["id"] for h in hosts if h["cert_id"] == c["id"]],
                        "others": None if others is None else others.get(c["id"], [])})
        out.sort(key=lambda c: (c["days"] is None, c["days"] or 0))
        return out

    async def _raw_host(self, token: str, host_id: int) -> dict:
        h = await self._req("GET", f"/nginx/proxy-hosts/{int(host_id)}", token)
        if not isinstance(h, dict):
            raise NPMError("ese host ya no está en NPM")
        return h

    @staticmethod
    def _domains(domains) -> list[str]:
        if not isinstance(domains, list):
            raise NPMError("pon al menos un dominio")
        out = list(dict.fromkeys(domain_of(d) for d in domains))
        if not out:
            raise NPMError("pon al menos un dominio")
        return out

    async def _check_domains(self, token: str, domains: list[str], skip_id=None) -> None:
        for h in await self._req("GET", "/nginx/proxy-hosts", token) or []:
            if h.get("id") == skip_id:
                continue
            for d in domains:
                if d in (h.get("domain_names") or []):
                    raise NPMError(f"{d} ya está en otro host de NPM")

    async def _cert_id(self, token: str, domains: list[str], cert) -> int:
        if cert == "new":
            c = await self._req("POST", "/nginx/certificates", token, timeout=300, body={
                "provider": "letsencrypt", "nice_name": domains[0], "domain_names": domains, "meta": {"dns_challenge": False}})
            return c["id"]
        if isinstance(cert, int) and not isinstance(cert, bool) and cert >= 0:
            return cert
        raise NPMError("elige un certificado")

    @staticmethod
    def _protect(h: dict, protect_ports, protect_domains) -> None:
        if h.get("forward_port") in protect_ports or protected_domain(h.get("domain_names") or [], protect_domains):
            raise NPMError("ese host lleva al propio panel: no se cambia desde aquí")

    async def create(self, token: str, domains, forward, cert, websockets: bool = False, protect_domains=()) -> dict:
        domains = self._domains(domains)
        if protected_domain(domains, protect_domains):
            raise NPMError("ese dominio está reservado para el panel")
        scheme, fhost, fport = parse_forward(forward)
        if cert != "new" and not (isinstance(cert, int) and not isinstance(cert, bool) and cert >= 0):
            raise NPMError("elige un certificado")
        await self._check_domains(token, domains)
        cert_id = await self._cert_id(token, domains, cert)
        return await self._req("POST", "/nginx/proxy-hosts", token, body={
            "domain_names": domains, "forward_scheme": scheme, "forward_host": fhost, "forward_port": fport,
            "certificate_id": cert_id, "ssl_forced": cert_id > 0, "access_list_id": 0, "enabled": True,
            "http2_support": True, "block_exploits": True, "allow_websocket_upgrade": bool(websockets),
            "caching_enabled": False, "hsts_enabled": False, "hsts_subdomains": False, "advanced_config": ADVANCED,
            "meta": {}, "locations": []})

    async def update(self, token: str, host_id: int, domains, forward, cert, websockets: bool = False,
                     protect_ports=(), protect_domains=()) -> dict:
        h = await self._raw_host(token, host_id)
        self._protect(h, protect_ports, protect_domains)
        if not is_managed(h):
            raise NPMError("ese host tiene opciones que el panel no toca: cámbialo en NPM")
        domains = self._domains(domains)
        if protected_domain(domains, protect_domains):
            raise NPMError("ese dominio está reservado para el panel")
        scheme, fhost, fport = parse_forward(forward)
        if cert != "new" and not (isinstance(cert, int) and not isinstance(cert, bool) and cert >= 0):
            raise NPMError("elige un certificado")
        await self._check_domains(token, domains, skip_id=h["id"])
        cert_id = await self._cert_id(token, domains, cert)
        body = {"domain_names": domains, "forward_scheme": scheme, "forward_host": fhost, "forward_port": fport,
                "certificate_id": cert_id, "allow_websocket_upgrade": bool(websockets)}
        if cert_id != (h.get("certificate_id") or 0):  # con el mismo certificado, «forzar HTTPS» se queda como estuviera
            body["ssl_forced"] = cert_id > 0
        return await self._req("PUT", f"/nginx/proxy-hosts/{h['id']}", token, body=body)

    async def toggle(self, token: str, host_id: int, on: bool, protect_ports=(), protect_domains=()) -> None:
        h = await self._raw_host(token, host_id)
        self._protect(h, protect_ports, protect_domains)
        await self._req("POST", f"/nginx/proxy-hosts/{h['id']}/{'enable' if on else 'disable'}", token)

    async def delete(self, token: str, host_id: int, protect_ports=(), protect_domains=()) -> None:
        h = await self._raw_host(token, host_id)
        self._protect(h, protect_ports, protect_domains)
        await self._req("DELETE", f"/nginx/proxy-hosts/{h['id']}", token)

    async def renew(self, token: str, cert_id: int) -> None:
        await self._req("POST", f"/nginx/certificates/{int(cert_id)}/renew", token, timeout=300)

    async def delete_cert(self, token: str, cert_id: int) -> None:
        cert_id = int(cert_id)
        if any((h.get("certificate_id") or 0) == cert_id for h in await self._req("GET", "/nginx/proxy-hosts", token) or []):
            raise NPMError("ese certificado lo usa algún dominio: quítaselo antes")
        try:
            others = (await self._other_cert_users(token)).get(cert_id)
        except NPMError:
            raise NPMError("no se puede ver si ese certificado lo usa algo más en NPM: bórralo allí") from None
        if others:
            raise NPMError(f"ese certificado lo usa {others[0]}: quítaselo antes en NPM")
        await self._req("DELETE", f"/nginx/certificates/{cert_id}", token)


class NPMAccount:
    """La cuenta de NPM del panel: la usa cualquier módulo que cree hosts en NPM."""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.sources: list = []  # async () -> {"email", "password"} o None: de dónde sacarla si aún no hay
        self.on_save: list = []  # async (email, password): cuando se guarda una nueva
        self.make = NPM  # (api) -> NPM; los tests ponen uno falso

    def saved(self) -> dict | None:
        s = load_secrets(self.data_dir).get("npm")
        if not isinstance(s, dict):
            return None
        return s if isinstance(s.get("email"), str) and isinstance(s.get("password"), str) and s["password"] else None

    def store(self, email: str, password: str, api: str | None = None) -> None:
        """La guarda tal cual (ya comprobada por quien llama). api: None deja la que hubiera; "" vuelve a la de siempre."""
        save_secrets(self.data_dir, "npm", {"email": email, "password": password, "api": api or ""},
                     clear=("api",) if api == "" else ())

    async def get(self) -> dict | None:
        """La guardada; si no hay, la primera que aporte un módulo (y se queda guardada)."""
        if s := self.saved():
            return s
        for src in self.sources:
            try:
                found = await src()
            except Exception as e:  # noqa: BLE001  (un módulo que no puede no impide nada)
                log.warning("cuenta de NPM: no se pudo consultar un módulo (%s)", type(e).__name__)
                continue
            if found and found.get("email") and found.get("password"):
                self.store(found["email"], found["password"])
                return self.saved()
        return None

    async def info(self) -> dict | None:
        """Lo que se puede enseñar: el correo y la dirección, nunca la contraseña."""
        s = await self.get()
        return {"email": s["email"], "api": s.get("api") or ""} if s else None

    async def save(self, email, password, api: str = "") -> list[str]:
        """Comprueba con NPM que vale, la guarda para todo el panel y avisa a los módulos. Devuelve los avisos de los
        módulos que no la han podido recibir (la del panel ya está guardada)."""
        if not isinstance(email, str) or not email.strip() or not isinstance(password, str) or not password \
                or len(email) > 200 or len(password) > 200 or any(c in email + password for c in "\r\n\0"):
            raise NPMError("faltan el correo o la contraseña de NPM")
        api = api_of(api or DEFAULT_API).removesuffix("/api")
        await self.make(api).login(email.strip(), password)
        self.store(email.strip(), password, "" if api == DEFAULT_API else api)
        warnings = []
        for hook in self.on_save:
            try:
                await hook(email.strip(), password)
            except Exception as e:  # noqa: BLE001
                log.warning("cuenta de NPM: no se ha podido pasar a un módulo (%s)", type(e).__name__)
                warnings.append("La cuenta de NPM se ha guardado, pero un módulo no ha podido recibirla.")
        return warnings

    async def session(self) -> tuple["NPM", str]:
        """Un cliente con sesión abierta, siempre contra la dirección guardada con la cuenta (la contraseña no va a
        ninguna otra: para otra dirección, se vuelve a poner la cuenta)."""
        s = await self.get()
        if not s:
            raise NPMError("pon el correo y la contraseña de Nginx Proxy Manager: el panel los necesita para cambiarlo allí")
        npm = self.make(s.get("api") or DEFAULT_API)
        try:
            return npm, await npm.login(s["email"], s["password"])
        except NPMError as e:
            if "correo y contraseña" in str(e):
                raise NPMError("la cuenta de NPM guardada ya no vale (¿cambiaste la contraseña?): "
                               "ponla de nuevo en Ajustes generales → Conexiones") from None
            raise
