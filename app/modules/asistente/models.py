"""Modelos de cada motor, guardados 24 h (pedirlos tarda y a veces gasta)."""
import json
import time
from pathlib import Path


class ModelCache:
    def __init__(self, path: str, ttl: int = 86400):
        self.path, self.ttl = Path(path), ttl

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    async def get(self, eid: str, fetch, refresh: bool = False) -> dict:
        data = self._load()
        hit = data.get(eid)
        if hit and hit.get("models") and not refresh and time.time() - hit.get("at", 0) < self.ttl:
            return {"models": hit["models"], "error": None}
        try:
            models = await fetch()
        except Exception as e:  # noqa: BLE001
            return {"models": (hit or {}).get("models", []), "error": f"{type(e).__name__}: {e}"}
        if not models:  # sin sesión o sin red sale vacía: no se guarda, para que la próxima vez se pida de nuevo
            return {"models": (hit or {}).get("models", []), "error": None}
        data[eid] = {"at": time.time(), "models": models}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False))
        return {"models": models, "error": None}

    def forget(self, eid: str) -> None:
        data = self._load()
        if data.pop(eid, None) is not None:
            self.path.write_text(json.dumps(data, ensure_ascii=False))
