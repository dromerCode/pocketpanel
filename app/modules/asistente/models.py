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
        if hit and not refresh and time.time() - hit.get("at", 0) < self.ttl:
            return {"models": hit["models"], "error": None}
        try:
            models = await fetch()
        except Exception as e:  # noqa: BLE001
            return {"models": (hit or {}).get("models", []), "error": f"{type(e).__name__}: {e}"}
        data[eid] = {"at": time.time(), "models": models}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False))
        return {"models": models, "error": None}
