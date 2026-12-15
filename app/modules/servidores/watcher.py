"""Consulta a todos los servidores conectados, guarda lo último de cada uno y avisa de caídas (como el widget Webs)."""
import asyncio
import time

from .client import NodeError
from .totals import totals

DOWN_AFTER = 2  # fallos seguidos antes de avisar (un fallo suelto no es una caída)
URL = "/#servidores"


class Watcher:
    def __init__(self, remotes, client, local_summary, local_name, clock=time.time):
        self.remotes, self.client, self.local_summary, self.local_name = remotes, client, local_summary, local_name
        self.clock = clock
        self.state: dict[str, dict] = {}
        self._fails: dict[str, int] = {}
        self._down: set[str] = set()
        self._lock = asyncio.Lock()
        self._at = -1e9

    async def _one(self, rid: str, fetch, name: str) -> list:
        st = self.state.setdefault(rid, {})
        notes = []
        try:
            summary = await fetch()
            st.update(ok=True, error=None, kind=None, summary=summary, seen=self.clock())
            self._fails[rid] = 0
            if rid in self._down:
                self._down.discard(rid)
                notes.append((f"{name} vuelve a estar en marcha", URL))
        except NodeError as e:
            st.update(ok=False, error=str(e), kind=e.kind)
            self._fails[rid] = self._fails.get(rid, 0) + 1
            if self._fails[rid] >= DOWN_AFTER and rid not in self._down:
                self._down.add(rid)
                notes.append((f"{name} no responde ({e})", URL))
        except Exception as e:  # el propio panel: SSH o Docker caídos
            st.update(ok=False, error=str(e) or type(e).__name__, kind="error")
        st["checked"] = self.clock()
        return notes

    async def refresh(self, max_age: float = 4) -> list:
        """Pregunta a todos a la vez. Con un dato de hace menos de `max_age` s no pregunta (varias pantallas)."""
        # Con un dato reciente, o con otra consulta ya en marcha, se devuelve lo que hay sin esperar: un servidor
        # apagado tarda el timeout entero y no debe frenar la tarjeta de Estado ni la vista
        if self.clock() - self._at < max_age or (max_age > 0 and self._lock.locked()):
            return []
        async with self._lock:
            if self.clock() - self._at < max_age:
                return []
            jobs = [self._one("local", self.local_summary, self.local_name())]
            jobs += [self._one(r["id"], (lambda r=r: self.client.summary(r)), r["name"]) for r in self.remotes.all()]
            out = await asyncio.gather(*jobs)
            self._at = self.clock()
            # Se vuelve a leer la lista: uno que se quitó mientras se le preguntaba no debe volver a salir
            alive = {"local", *(r["id"] for r in self.remotes.all())}
            for gone in set(self.state) - alive:
                self.state.pop(gone, None)
                self._fails.pop(gone, None)
                self._down.discard(gone)
            return [n for notes in out for n in notes]

    async def refresh_one(self, rid: str) -> list:
        """Solo ese servidor (tras tocar uno de sus contenedores): los demás no tienen por qué esperar."""
        if rid == "local":
            return await self._one("local", self.local_summary, self.local_name())
        r = next((x for x in self.remotes.all() if x["id"] == rid), None)
        return await self._one(rid, lambda: self.client.summary(r), r["name"]) if r else []

    async def tick(self, n: int, now: float) -> list:
        return await self.refresh(0)

    @staticmethod
    def _can_touch(st: dict):
        """Lo dice el propio secundario (el permiso de la clave); un 403 al tocar también lo deja claro."""
        if st.get("can_touch") is False:
            return False
        perm = (st.get("summary") or {}).get("perm")
        return None if perm is None else perm == "tocar"

    def _row(self, rid: str, name: str, open_url, local: bool) -> dict:
        st = self.state.get(rid, {})
        return {"id": rid, "name": name, "open_url": open_url, "local": local, "ok": st.get("ok"),
                "error": st.get("error"), "kind": st.get("kind"), "seen": st.get("seen"),
                "checked": st.get("checked"), "summary": st.get("summary"),
                "can_touch": True if local else self._can_touch(st)}

    def view(self) -> dict:
        rows = [self._row("local", self.local_name(), None, True)]
        rows += [self._row(r["id"], r["name"], r.get("open_url") or r["url"], False) for r in self.remotes.all()]
        return {"totals": totals(rows, self.clock()), "servers": rows}
