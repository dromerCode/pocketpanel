"""Los otros pocketpanel que ve este (lado principal). La clave de cada uno nunca sale por la API."""
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from .store import read_json, write_json

MAX_REMOTES = 20


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("la URL tiene que empezar por http:// o https:// y llevar el servidor")
    if u.username or u.password or u.query or u.fragment:
        raise ValueError("la URL no puede llevar usuario, contraseña, ? ni #")
    return f"{u.scheme}://{u.netloc}{u.path.rstrip('/')}"


def _name(name: str) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 40:
        raise ValueError("ponle un nombre de 1 a 40 caracteres")
    return name


def _open_url(url: str) -> str:
    return normalize_url(url) if (url or "").strip() else ""


class Remotes:
    def __init__(self, data_dir: str):
        self.path = Path(data_dir) / "servidores" / "remotes.json"

    def all(self) -> list:
        return read_json(self.path, [])

    def _save(self, items: list) -> None:
        write_json(self.path, items)

    @staticmethod
    def _public(r: dict) -> dict:
        return {**{k: v for k, v in r.items() if k != "key"}, "has_key": bool(r.get("key"))}

    def public(self) -> list:
        return [self._public(r) for r in self.all()]

    def get(self, rid: str) -> dict | None:
        return next((r for r in self.all() if r["id"] == rid), None)

    def add(self, name: str, url: str, key: str, open_url: str = "", insecure: bool = False) -> dict:
        items = self.all()
        if len(items) >= MAX_REMOTES:
            raise ValueError(f"como mucho {MAX_REMOTES} servidores")
        if not (key or "").strip():
            raise ValueError("falta la clave de enlace")
        r = {"id": secrets.token_hex(6), "name": _name(name), "url": normalize_url(url), "key": key.strip(),
             "open_url": _open_url(open_url), "insecure": bool(insecure)}
        self._save([*items, r])
        return self._public(r)

    def update(self, rid: str, **f) -> dict:
        items = self.all()
        r = next((x for x in items if x["id"] == rid), None)
        if r is None:
            raise KeyError(rid)
        if "name" in f:
            r["name"] = _name(f["name"])
        if "url" in f:
            r["url"] = normalize_url(f["url"])
        if "open_url" in f:
            r["open_url"] = _open_url(f["open_url"])
        if "insecure" in f:
            r["insecure"] = bool(f["insecure"])
        if (f.get("key") or "").strip():
            r["key"] = f["key"].strip()
        self._save(items)
        return self._public(r)

    def remove(self, rid: str) -> bool:
        items = self.all()
        left = [x for x in items if x["id"] != rid]
        if len(left) != len(items):
            self._save(left)
        return len(left) != len(items)

    def move(self, rid: str, delta: int) -> None:
        items = self.all()
        i = next((n for n, x in enumerate(items) if x["id"] == rid), None)
        if i is None:
            raise KeyError(rid)
        j = max(0, min(len(items) - 1, i + delta))
        items.insert(j, items.pop(i))
        self._save(items)
