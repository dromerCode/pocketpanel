"""Claves de enlace de ESTE panel: con una, otro pocketpanel ve (y si es de «tocar», gestiona) este servidor.

Se guarda solo el sha256: la clave es aleatoria de 256 bits, no una contraseña, así que no hace falta más."""
import hashlib
import hmac
import secrets
import time
from pathlib import Path

from .store import read_json, write_json

PERMS = ("ver", "tocar")
TOUCH_EVERY = 60  # s: last_used se apunta como mucho una vez por minuto


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class KeyStore:
    def __init__(self, data_dir: str, clock=time.time):
        self.path = Path(data_dir) / "servidores" / "keys.json"
        self.clock = clock

    def _all(self) -> list:
        return read_json(self.path, [])

    def list(self) -> list:
        return [{k: v for k, v in e.items() if k != "hash"} for e in self._all()]

    def create(self, name: str, perm: str) -> tuple[dict, str]:
        name = (name or "").strip()
        if not 1 <= len(name) <= 40:
            raise ValueError("ponle un nombre de 1 a 40 caracteres")
        if perm not in PERMS:
            raise ValueError("permiso no válido")
        token = "pp_" + secrets.token_urlsafe(32)
        entry = {"id": secrets.token_hex(6), "name": name, "perm": perm, "created": self.clock(), "last_used": None}
        write_json(self.path, [*self._all(), {**entry, "hash": _hash(token)}])
        return entry, token

    def check(self, token: str) -> dict | None:
        if not token:
            return None
        h, keys = _hash(token), self._all()
        for e in keys:
            if hmac.compare_digest(e["hash"], h):
                now = self.clock()
                if e["last_used"] is None or now - e["last_used"] >= TOUCH_EVERY:
                    e["last_used"] = now
                    write_json(self.path, keys)
                return {k: v for k, v in e.items() if k != "hash"}
        return None

    def revoke(self, key_id: str) -> bool:
        keys = self._all()
        left = [e for e in keys if e["id"] != key_id]
        if len(left) == len(keys):
            return False
        write_json(self.path, left)
        return True
