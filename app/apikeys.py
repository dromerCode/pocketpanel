"""Claves de API: para que un agente (una IA, un script) use la API del panel sin la cookie del PIN.

Cada clave lleva un nombre (uno por agente), los módulos que puede usar y si solo puede leer o también cambiar cosas.
Se ve una sola vez, al crearla; en data/api_keys.json (0600) solo queda su SHA-256 (es aleatoria y larga: no
hace falta un hash lento como el del PIN, que sí se puede adivinar probando).

Va con `Authorization: Bearer ppk_…` en las mismas rutas que usa la app: `auth.require_auth` acepta la cookie (como
siempre: la cookie puede con todo) o una clave, y con una clave decide por la función de la ruta:

- lo de un módulo (lo monta app/modules/__init__.py) vale si la clave lleva ese módulo y el módulo no ha dicho
  `api_keys=False` en su manifiesto (los que ejecutan órdenes en el host: terminal, acciones, asistente);
- las partes fijas del panel (app/base: Descargas, ntfy, Paquetes, Actualizaciones) van con «estado»;
- una clave con «Todo» (`all`) lleva todos los módulos que admiten claves, también los que se activen después, y puede
  activar y desactivar esos mismos. Configurarlos no: sus opciones llevan rutas, órdenes y direcciones de cuentas;
- lo marcado con `@panel_only` no vale nunca con clave (guardar cuentas o claves, cambiar cómo se publica algo…);
- del núcleo, solo lo marcado con `@scope("estado")` (leer el estado del servidor); el resto (ajustes generales,
  conexiones, claves, avisos push…) no vale nunca con clave. Lo que no está marcado, tampoco: se niega por defecto.
- GET es leer; lo demás (POST, PUT, DELETE…) es cambiar y pide una clave con `write`. Un GET que enseñe algo que sirve
  por sí solo (el código de una invitación, la URL de un enlace) lo calla si `read_only(request)`.
- Los WebSocket (terminal, logs, chat del asistente) siguen siendo solo con cookie.

Por defecto una clave solo vale desde la red privada (localhost, LAN, Docker, Tailscale): si se escapa, desde internet
no sirve. Se puede abrir clave a clave. Cuenta la IP de la conexión (o la que da un proxy de confianza,
PANEL_TRUSTED_PROXIES) y además todas las que digan los proxies (X-Forwarded-For, X-Real-IP, Forwarded): todas
tienen que ser privadas.
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
import weakref
from pathlib import Path

from fastapi import HTTPException, Request

log = logging.getLogger("pocketpanel.apikeys")

FILE = "api_keys.json"
PREFIX = "ppk_"
KEY_RE = re.compile(r"^ppk_([0-9a-f]{8})_([A-Za-z0-9_-]{43})$")
MAX_KEYS = 50
SAVE_EVERY = 60          # s: el último uso se guarda en disco como mucho una vez por minuto y clave
CORE = "estado"          # el «módulo» de lo del núcleo que sí puede leer una clave
MANAGE = "+modulos"      # ver qué módulos hay y activarlos o desactivarlos: solo las claves con «Todo»
ANY = "*"                # rutas que vale cualquier clave (p. ej. /api/agent: quién soy)
SAFE_METHODS = {"GET", "HEAD"}
# La red privada, a mano: is_private también da por privadas las redes de documentación y otras reservadas
PRIVATE = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12",  # localhost, LAN y las redes de Docker
    (0xC0A80000, 16),                               # 192.168/16, la LAN de casa (en número: la cadena no va en el repo)
    "100.64.0.0/10",                                # Tailscale (CGNAT)
    "::1/128", "fc00::/7",                          # localhost y las IPv6 locales (también la de Tailscale)
)]

# Lo que cada ruta deja hacer a una clave, por su función (la misma que FastAPI pone en scope["endpoint"]).
# Débiles: cada create_app crea sus funciones y, al tirarlo (los tests), no se quedan aquí.
_scopes: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_panel_only: "weakref.WeakSet" = weakref.WeakSet()


def scope(name: str):
    """Decorador (debajo del de la ruta): esa ruta la puede usar una clave que lleve `name`."""
    def mark(fn):
        _scopes[fn] = name
        return fn
    return mark


def panel_only(fn):
    """Decorador (debajo del de la ruta): esa ruta no la puede usar ninguna clave, solo el panel con su PIN."""
    _panel_only.add(fn)
    return fn


def mark_module(name: str, router, allowed: bool = True) -> None:
    """Las rutas que ha montado un módulo son suyas (lo llama app/modules/__init__.py al cargarlo)."""
    for route in getattr(router, "routes", []):
        nested = getattr(route, "original_router", None)  # include_router no copia las rutas: cuelga el router entero
        if nested is not None:
            mark_module(name, nested, allowed)
            continue
        fn = getattr(route, "endpoint", None)
        if fn is not None and allowed and fn not in _scopes:
            _scopes[fn] = name


def read_only(request) -> bool:
    """Llama una clave que solo puede leer: que no se lleve códigos ni enlaces con los que se pueda hacer algo."""
    k = getattr(request.state, "api_key", None)
    return k is not None and not k.get("write")


def private_ip(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in PRIVATE if n.version == ip.version)


FORWARDED_FOR = re.compile(r'for="?([^";,]+)', re.I)


def _bare(v: str) -> str:
    """Una IP de una cabecera de proxy, sin puerto ni corchetes: «1.2.3.4:5678» → «1.2.3.4», «[::1]:80» → «::1»."""
    v = v.strip().strip('"')
    if v.startswith("["):
        return v[1:v.find("]")] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def forwarded_ips(headers) -> list[str]:
    """Las IPs que dicen los proxies por los que ha pasado la petición (X-Forwarded-For, X-Real-IP, Forwarded)."""
    out = []
    for v in headers.getlist("x-forwarded-for"):
        out += [_bare(x) for x in v.split(",") if x.strip()]
    out += [_bare(v) for v in headers.getlist("x-real-ip") if v.strip()]
    for v in headers.getlist("forwarded"):
        out += [_bare(x) for x in FORWARDED_FOR.findall(v)]
    return out


def from_private_network(request) -> bool:
    """La conexión viene de la red privada y, si ha pasado por proxies, todos dicen que el origen también. Así una
    petición de internet que entra por un proxy en Docker (172.x) no pasa por privada aunque ese proxy no esté en
    PANEL_TRUSTED_PROXIES; y con él, uvicorn ya ha puesto en client la IP de verdad, que tiene que ser privada."""
    if not private_ip(request.client.host if request.client else None):
        return False
    return all(private_ip(ip) for ip in forwarded_ips(request.headers))


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _clean_name(name) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("ponle un nombre (el del agente que la va a usar)")
    name = name.strip()
    if len(name) > 60 or any(ord(c) < 32 for c in name):
        raise ValueError("nombre no válido (hasta 60 caracteres, sin saltos de línea)")
    return name


def _valid(k) -> bool:
    """Una entrada del fichero con lo que hace falta para usarla (a una mal editada a mano no se le hace caso)."""
    return (isinstance(k, dict) and all(isinstance(k.get(x), str) for x in ("id", "name", "hash"))
            and k["hash"].isascii() and isinstance(k.get("modules"), list))


class ApiKeys:
    """Las claves, en memoria y en data/api_keys.json. `require_auth` es síncrono (va en el threadpool), así que se
    apunta el último uso desde varios hilos mientras se crea o revoca otra: todo lo que escribe va con `_lock`. Y
    `self.keys` no se toca hasta que el fichero está guardado (se cambia por una lista nueva: quien la esté leyendo
    sin el lock sigue con la suya). Así lo que vale ahora y lo que valdrá tras reiniciar es siempre lo mismo."""

    def __init__(self, data_dir: str, clock=time.time, base=()):
        self.base = frozenset(base)  # las partes fijas (app/base): lo que abre además «estado»
        self.path = Path(data_dir) / FILE
        self.clock = clock
        self.keys: list[dict] = []
        self._saved_at: dict[str, float] = {}
        self._lock = threading.Lock()
        try:
            d = json.loads(self.path.read_text())
            keys = d.get("keys")
            self.keys = [k for k in keys if _valid(k)] if isinstance(keys, list) else []
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            log.warning("%s no se puede leer (%s): sin claves de API", self.path, e)

    def _write(self, keys: list[dict]) -> None:
        """Guarda esas claves (con `_lock` cogido). Si falla, el fichero se queda como estaba."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"keys": keys}, fh, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    @staticmethod
    def view(k: dict) -> dict:
        """Lo que se enseña: todo menos el hash."""
        return {x: k.get(x) for x in ("id", "name", "modules", "write", "anywhere", "created", "last_used", "last_ip")} \
            | {"all": k.get("all") is True}

    def list(self) -> list[dict]:
        return [self.view(k) for k in self.keys]

    def create(self, name, modules, write=False, anywhere=False, allowed=(), all_=False) -> tuple[dict, str]:
        """Una clave nueva → (lo que se enseña, la clave entera: no se vuelve a ver nunca)."""
        name = _clean_name(name)
        if not isinstance(all_, bool):
            raise ValueError("all tiene que ser true o false")
        if all_:
            modules = []  # lo lleva todo: no hay lista que se quede vieja
        elif not isinstance(modules, list) or not modules or not all(isinstance(m, str) for m in modules):
            raise ValueError("elige al menos un módulo")
        unknown = [m for m in modules if m not in allowed]
        if unknown:
            raise ValueError(f"una clave no puede usar {', '.join(unknown)} (solo módulos activos que lo permiten)")
        if not isinstance(write, bool) or not isinstance(anywhere, bool):
            raise ValueError("write y anywhere tienen que ser true o false")
        with self._lock:
            if len(self.keys) >= MAX_KEYS:
                raise ValueError(f"hay demasiadas claves ({MAX_KEYS}): quita alguna")
            kid = secrets.token_hex(4)
            while any(k["id"] == kid for k in self.keys):
                kid = secrets.token_hex(4)
            key = f"{PREFIX}{kid}_{secrets.token_urlsafe(32)}"
            entry = {"id": kid, "name": name, "hash": _hash(key), "modules": sorted(set(modules)), "write": write,
                     "all": all_, "anywhere": anywhere, "created": int(self.clock()), "last_used": None, "last_ip": None}
            keys = [*self.keys, entry]
            self._write(keys)
            self.keys = keys
            return self.view(entry), key

    def revoke(self, kid: str) -> None:
        """La quita. Si no se puede guardar (OSError), sigue en la lista y valiendo: que se vea y se pueda reintentar,
        en vez de parecer revocada y volver al reiniciar."""
        with self._lock:
            keys = [k for k in self.keys if k["id"] != kid]
            if len(keys) == len(self.keys):
                raise KeyError(kid)
            self._write(keys)
            self.keys = keys
            self._saved_at.pop(kid, None)

    def find(self, key: str) -> dict | None:
        """La clave guardada que es esa, o None. Compara los hashes en tiempo constante."""
        m = KEY_RE.match(key or "")
        if not m:
            return None
        got = _hash(key)
        found = None
        for k in self.keys:  # todas, aunque ya haya salido: que no se note cuál era por el tiempo
            if hmac.compare_digest(k["hash"], got) and k["id"] == m.group(1):
                found = k
        return found

    def covers(self, k: dict, need: str) -> bool:
        """¿Lleva la clave ese permiso? «Todo» los lleva todos y «estado», además, las partes fijas del panel."""
        if need == ANY or k.get("all") is True:
            return True
        return need != MANAGE and (need in k["modules"] or (need in self.base and CORE in k["modules"]))

    def used(self, k: dict, ip: str | None) -> None:
        with self._lock:
            if not any(x is k for x in self.keys):  # la acaban de revocar: nada que apuntar
                return
            now = self.clock()
            k["last_used"], k["last_ip"] = int(now), ip
            if now - self._saved_at.get(k["id"], -1e9) >= SAVE_EVERY:
                self._saved_at[k["id"]] = now
                try:
                    self._write(self.keys)
                except OSError as e:  # apuntarlo es lo de menos: la petición sigue
                    log.warning("claves de API: no se puede guardar el último uso: %s", e)

    def authorize(self, request: Request) -> dict:
        """La clave de `Authorization: Bearer` si vale para esta ruta; si no, 401 (no vale) o 403 (no le toca)."""
        h = request.headers.get("authorization", "")
        if h[:7].lower() != "bearer ":
            raise HTTPException(401, "no autenticado")
        k = self.find(h[7:].strip())
        if not k:
            raise HTTPException(401, "clave de API no válida o revocada")
        ip = request.client.host if request.client else None
        if not k.get("anywhere") and not from_private_network(request):
            raise HTTPException(403, "esta clave de API solo vale desde la red privada (o Tailscale)")
        fn = request.scope.get("endpoint")
        if fn is None or fn in _panel_only:
            raise HTTPException(403, "esto solo se puede hacer desde el panel, no con una clave de API")
        need = _scopes.get(fn)
        if need is None or not self.covers(k, need):
            raise HTTPException(403, f"la clave «{k['name']}» no tiene permiso para esto")
        if request.method not in SAFE_METHODS and need != ANY and not k.get("write"):
            raise HTTPException(403, f"la clave «{k['name']}» solo puede leer")
        self.used(k, ip)
        return k
