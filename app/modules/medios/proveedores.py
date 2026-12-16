"""Los proveedores que ha dado de alta el usuario: data/medios/proveedores.json.

Todos hablan el protocolo de addons de Stremio: {base}/{config}/stream/{movie|series}/{id}.json. El segmento de
configuración puede llevar claves (de debrid, de un indexador…), así que va siempre a data/secrets.json y no sale
nunca por la API ni en un mensaje de error: de él solo se dice si lo hay."""
import copy
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from ...secrets import load_secrets, save_secrets

MODULO = "medios"
MAX = 30

# Para añadir con un toque. Ninguno viene dado de alta. `config` dice si sin ella no sirve
PLANTILLAS = [
    {"id": "torrentio", "nombre": "Torrentio", "formato": "torrentio", "base": "https://torrentio.strem.fun",
     "config": False, "notas": "Instancia pública. Incluye webs en castellano y latino.",
     "alojar": "Solo en su instancia pública: el addon es abierto, pero ni su rastreador ni su base de datos (millones de "
               "torrents) se publican, y sin ella no encuentra nada."},
    {"id": "peerflix", "nombre": "Peerflix", "formato": "peerflix", "base": "https://addon.peerflix.mov",
     "config": False, "notas": "Instancia pública, especializada en castellano.",
     "alojar": "Solo en su instancia pública: no publica su código."},
    {"id": "torrentclaw", "nombre": "TorrentClaw", "formato": "torrentclaw",
     "base": "https://torrentclaw.com/api/stremio", "config": False,
     "notas": "Instancia pública. Gratis da hasta 15 resultados por título.",
     "alojar": "Solo en su instancia pública: no publica su código."},
    {"id": "comet", "nombre": "Comet", "formato": "comet", "base": "https://comet.feels.legal",
     "config": False, "notas": "Instancia pública que da torrents sin debrid. Otras, como la de ElfHosted, no."},
    {"id": "mediafusion", "nombre": "MediaFusion", "formato": "mediafusion",
     "base": "https://mediafusion.elfhosted.com", "config": True,
     "notas": "Sin configurar no da resultados: configúralo en su web y pega aquí la URL de su manifest.",
     "alojar": "El panel no lo aloja: necesita tres contenedores (el suyo, PostgreSQL y Redis). Si lo montas tú, pega su dirección."},
    {"id": "magnetio", "nombre": "Magnetio", "formato": "magnetio", "base": "https://magnetio.peterdsp.dev",
     "config": True, "notas": "Necesita la URL que te da su página de configuración, también si lo alojas tú.",
     "alojar": "El panel no lo aloja: no publica imágenes, hay que construirlas. Si lo montas tú, pega su dirección."},
]
CONFIG_RE = re.compile(r"^[A-Za-z0-9._~%!$&'()*+,;=:@|{}\"\[\]/-]{1,8000}\Z")


class ProveedorError(ValueError):
    pass


def separar_url(url: str) -> tuple[str, str]:
    """La URL que se pega (la del manifest, la de /configure o la base) → (base, segmento de config)."""
    url = (url or "").strip()
    if url.startswith("stremio://"):
        url = "https://" + url[len("stremio://"):]
    try:
        u = urlsplit(url)
        host, _ = u.hostname, u.port
    except ValueError:
        raise ProveedorError("esa dirección no es válida") from None
    if u.scheme not in ("http", "https") or not host:
        raise ProveedorError("la dirección tiene que empezar por http:// o https://")
    if u.username or u.password or u.query or u.fragment:
        raise ProveedorError("la dirección no puede llevar usuario, parámetros ni «#»")
    path = re.sub(r"/(manifest\.json|configure/?)$", "", u.path).strip("/")
    origen = f"{u.scheme}://{u.netloc}"
    for p in PLANTILLAS:  # las conocidas que viven bajo una ruta: esa parte no es config
        b = urlsplit(p["base"])
        fija = b.path.strip("/")
        if fija and b.netloc == u.netloc and (path + "/").startswith(fija + "/"):
            return f"{origen}/{fija}", _config(path[len(fija):].strip("/"))
    return origen, _config(path)


def _config(v: str) -> str:
    if v and (not CONFIG_RE.match(v) or ".." in v.split("/")):
        raise ProveedorError("el segmento de configuración tiene caracteres raros")
    return v


class Proveedores:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.path = Path(data_dir) / MODULO / "proveedores.json"
        try:
            d = json.loads(self.path.read_text())
            self.lista = [p for p in d if isinstance(p, dict) and p.get("id") and p.get("base")]
        except (OSError, ValueError, TypeError):
            self.lista = []
        self._cfg = {k[4:]: v for k, v in load_secrets(data_dir).get(MODULO, {}).items() if k.startswith("cfg:")}

    def guardar(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.lista, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def get(self, pid: str) -> dict | None:
        return next((p for p in self.lista if p["id"] == pid), None)

    def activos(self) -> list[dict]:
        return sorted((p for p in self.lista if p["activo"]), key=lambda p: (p["prioridad"], p["nombre"].lower()))

    def url(self, p: dict, ruta: str) -> str:
        """La dirección completa: lleva la config, así que no se enseña ni se escribe en ningún registro."""
        cfg = self._cfg.get(p["id"], "")
        return f"{p['base']}{'/' + cfg if cfg else ''}/{ruta}"

    def vista(self, p: dict) -> dict:
        return {**copy.deepcopy(p), "config": bool(self._cfg.get(p["id"]))}

    def _config_de(self, pid: str, cfg: str) -> None:
        if cfg:
            save_secrets(self.data_dir, MODULO, {f"cfg:{pid}": cfg})
            self._cfg[pid] = cfg
        elif self._cfg.pop(pid, None) is not None:
            save_secrets(self.data_dir, MODULO, {}, clear=[f"cfg:{pid}"])

    @staticmethod
    def _campos(b: dict, formatos) -> dict:
        out = {}
        if "nombre" in b:
            n = b["nombre"].strip() if isinstance(b["nombre"], str) else ""
            if not 1 <= len(n) <= 40 or any(ord(c) < 32 for c in n):
                raise ProveedorError("ponle un nombre de 1 a 40 caracteres")
            out["nombre"] = n
        if "timeout" in b:
            if b["timeout"] is not None and (type(b["timeout"]) is not int or not 2 <= b["timeout"] <= 60):
                raise ProveedorError("la espera tiene que estar entre 2 y 60 segundos")
            out["timeout"] = b["timeout"]
        if "prioridad" in b:
            if type(b["prioridad"]) is not int or not 0 <= b["prioridad"] <= 999:
                raise ProveedorError("la prioridad va de 0 (primero) a 999")
            out["prioridad"] = b["prioridad"]
        if "formato" in b:
            if b["formato"] not in formatos:
                raise ProveedorError("formato desconocido")
            out["formato"] = b["formato"]
        if "activo" in b:
            if not isinstance(b["activo"], bool):
                raise ProveedorError("activo tiene que ser true o false")
            out["activo"] = b["activo"]
        return out

    def crear(self, b: dict, formatos) -> dict:
        """De una plantilla (`plantilla`) y/o de una URL pegada. Nace apagado: lo enciende el usuario."""
        if len(self.lista) >= MAX:
            raise ProveedorError(f"hay demasiados proveedores ({MAX})")
        t = next((x for x in PLANTILLAS if x["id"] == b.get("plantilla")), None)
        if b.get("plantilla") and not t:
            raise ProveedorError("esa plantilla no existe")
        url = b.get("url") if isinstance(b.get("url"), str) else ""
        if not t and not url.strip():
            raise ProveedorError("pega la dirección del addon")
        base, cfg = separar_url(url) if url.strip() else (t["base"], "")
        campos = self._campos({k: b[k] for k in ("nombre", "timeout", "prioridad", "formato") if b.get(k) is not None},
                              formatos)
        p = {"id": secrets.token_hex(4), "nombre": t["nombre"] if t else urlsplit(base).hostname[:40], "tipo": "publico",
             "formato": t["formato"] if t else "generico", "base": base, "timeout": None, "prioridad": 50,
             "activo": False, "plantilla": t["id"] if t else None, **campos}
        self.lista.append(p)
        self._config_de(p["id"], cfg)
        self.guardar()
        return p

    def crear_local(self, plantilla: dict, puerto: int, opciones: dict) -> dict:
        p = {"id": secrets.token_hex(4), "nombre": plantilla["nombre"], "tipo": "local",
             "formato": plantilla["formato"], "base": f"http://127.0.0.1:{puerto}", "timeout": plantilla["timeout"],
             "prioridad": 50, "activo": False, "local": {"plantilla": plantilla["id"], "puerto": puerto, **opciones}}
        self.lista.append(p)
        self.guardar()
        return p

    def publico(self, plantilla: str) -> dict | None:
        """El que se dio de alta con esa plantilla."""
        return next((p for p in self.lista if p["tipo"] == "publico" and p.get("plantilla") == plantilla), None)

    def local(self, plantilla: str) -> dict | None:
        return next((p for p in self.lista if p["tipo"] == "local" and p["local"]["plantilla"] == plantilla), None)

    def editar(self, pid: str, b: dict, formatos) -> dict:
        p = self.get(pid)
        if not p:
            raise KeyError(pid)
        campos = self._campos(b, formatos)
        url = b.get("url")
        if isinstance(url, str) and url.strip():
            if p["tipo"] == "local":
                raise ProveedorError("la dirección de un proveedor local la pone el panel")
            campos["base"], cfg = separar_url(url)
            self._config_de(pid, cfg)
        p.update(campos)
        self.guardar()
        return p

    def quitar(self, pid: str) -> None:
        self.lista = [p for p in self.lista if p["id"] != pid]
        self._config_de(pid, "")
        self.guardar()
