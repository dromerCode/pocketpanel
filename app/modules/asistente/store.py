"""Las conversaciones que pasan por el panel, una por fichero: data/asistente/chats/<id>.json."""
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from ...core import UUID_RE

ATTACH_MARK = "[Archivos adjuntos:"
KEEP = {"user", "text", "tool", "tool_result", "error", "stopped"}


def title_from(text: str) -> str:
    text = text.split(ATTACH_MARK, 1)[0]
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    return first[:60] or "Archivos"


class ChatStore:
    def __init__(self, folder: str):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, cid: str) -> Path | None:
        return self.dir / f"{cid}.json" if isinstance(cid, str) and UUID_RE.match(cid) else None

    def _write(self, rec: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(tmp, self.dir / f"{rec['id']}.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def create(self, engine: str, model: str, effort: str, level: str, title: str = "", kind: str = "chat") -> dict:
        now = int(time.time())
        rec = {"id": str(uuid.uuid4()), "engine": engine, "model": model, "effort": effort, "level": level,
               "session": None, "title": title or "Nueva conversación", "kind": kind, "created": now,
               "updated": now, "messages": []}
        self._write(rec)
        return dict(rec)

    def get(self, cid: str) -> dict | None:
        p = self._path(cid)
        try:
            return json.loads(p.read_text()) if p else None
        except (OSError, ValueError):
            return None

    def list(self) -> list:
        out = []
        for p in self.dir.glob("*.json"):
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            rec.pop("messages", None)
            out.append(rec)
        return sorted(out, key=lambda r: r.get("updated", 0), reverse=True)

    def append(self, rec: dict, ev: dict) -> None:
        t, msgs = ev.get("t"), rec["messages"]
        if t == "text":
            if msgs and msgs[-1]["t"] == "text":
                msgs[-1]["d"] += ev["d"]
            else:
                msgs.append({"t": "text", "d": ev["d"]})
        elif t == "done":
            if ev.get("error"):
                msgs.append({"t": "done", "error": ev["error"]})
        elif t in KEEP:
            msgs.append({k: v for k, v in ev.items() if k not in ("chat", "turn", "n", "replay")})

    def save(self, rec: dict) -> None:
        rec["updated"] = int(time.time())
        self._write(rec)

    def rename(self, cid: str, title: str) -> dict | None:
        rec = self.get(cid)
        if rec is None:
            return None
        rec["title"] = " ".join(str(title).split())[:80] or rec["title"]
        self._write(rec)
        return rec

    def delete(self, cid: str) -> bool:
        p = self._path(cid)
        if not p or not p.exists():
            return False
        p.unlink()
        return True
