"""Turnos de los motores: uno por conversación y tantas conversaciones a la vez como hagan falta."""
import asyncio
import json
import logging

from . import NAME_RE
from .engines.base import for_record
from .store import title_from

log = logging.getLogger("pocketpanel.asistente")


def last_text(events) -> str:
    last = ""
    for e in events:
        if e["t"] == "text":
            last += e["d"]
        elif e["t"] in ("tool", "user"):
            last = ""
    return last


def summary(events) -> str:
    """Último bloque de texto (o el error) para la notificación."""
    for e in events:
        if e["t"] == "error" or (e["t"] == "done" and e.get("error")):
            return f"Error: {e.get('msg') or e.get('error')}"
        if e["t"] == "stopped":
            return "Parado"
    last = " ".join(last_text(events).split())
    return (last[:140] + "…") if len(last) > 140 else (last or "Listo")


class Turn:
    def __init__(self, n: int, base: int):
        self.n, self.base = n, base  # base: mensajes guardados antes de este turno
        self.events: list = []
        self.proc = None
        self.task = None
        self.stopping = False
        self.rec = None  # el registro vivo que se guardará al acabar
        self.killer = None  # la parada pedida mientras se lanzaba


class Chats:
    def __init__(self, store, spawn, engine_for, paths_for, secrets_for=lambda eid: {}):
        self.store, self.spawn = store, spawn
        self.engine_for, self.paths_for, self.secrets_for = engine_for, paths_for, secrets_for
        self.running: dict[str, Turn] = {}
        self.subs: set = set()
        self.turns = 0
        self.on_finish = None  # callback(registro, eventos del turno)

    # --- suscriptores (los WS) ---
    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue()
        self.subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subs.discard(q)

    def state(self) -> dict:
        return {"t": "state", "running": list(self.running)}

    def busy(self) -> int:
        return len(self.running)

    def snapshot(self, cid: str) -> list:
        t = self.running.get(cid)
        return list(t.events) if t else []

    def history(self, cid: str) -> dict | None:
        rec = self.store.get(cid)
        t = self.running.get(cid)
        if rec and t:
            rec["messages"] = rec["messages"][:t.base]
        return rec

    def _emit(self, cid: str, turn: Turn | None, ev: dict, keep: bool = True) -> None:
        ev = {**ev, "chat": cid, "turn": turn.n if turn else None}
        if keep and turn:
            ev["n"] = len(turn.events)
            turn.events.append(ev)
        for q in self.subs:
            q.put_nowait(ev)

    # --- lanzar, parar ---
    async def start(self, text: str, chat: str | None = None, new: dict | None = None, level: str | None = None,
                    kind: str = "chat", title: str | None = None, nonce: str | None = None) -> str:
        if not str(text).strip():
            raise ValueError("el mensaje está vacío")
        reserved = None
        if chat:
            rec = self.store.get(chat)
            if rec is None:
                raise ValueError("esa conversación ya no existe")
            if chat in self.running:
                raise RuntimeError("ya está trabajando en esta conversación")
            engine, opts = self.engine_for(rec["engine"])
            # Se reserva antes del primer await: si llega otro envío a la vez (otro móvil), ya la ve ocupada
            self.turns += 1
            reserved = self.running[chat] = Turn(self.turns, len(rec["messages"]))
        else:
            new = new or {}
            if not NAME_RE.match(str(new.get("model") or "")):
                raise ValueError("modelo no válido")
            if not NAME_RE.match(str(new.get("effort") or "")):
                raise ValueError("esfuerzo no válido")
            engine, opts = self.engine_for(str(new.get("engine") or ""))
            rec = None
        try:
            lvl = "read" if (rec or {}).get("kind", kind) == "report" else (level or opts["level"])
            # La carpeta y el HOME son los de cuando se creó: el CLI guarda la sesión según la carpeta
            paths = for_record(await self.paths_for(engine, opts), rec)
            secrets = self.secrets_for(engine.id)
            model = rec["model"] if rec else str(new.get("model") or "")
            effort = rec["effort"] if rec else str(new.get("effort") or "")
            cmd = engine.build_cmd(text, rec["session"] if rec else None, model, effort, lvl, paths, secrets)
        except BaseException:
            if reserved:
                self.running.pop(chat, None)
            raise
        try:
            if rec is None:
                rec = self.store.create(engine.id, model, effort, lvl, title=title or title_from(text), kind=kind)
                rec["cwd"], rec["home"] = paths.cwd, paths.home
                self._emit(rec["id"], None, {"t": "chat", "nonce": nonce,
                                             "meta": {k: v for k, v in rec.items() if k != "messages"}}, keep=False)
            cid = rec["id"]
            rec["level"] = lvl
            if reserved:
                turn = reserved
            else:
                self.turns += 1
                turn = self.running[cid] = Turn(self.turns, len(rec["messages"]))
            turn.rec = rec
            self.store.append(rec, {"t": "user", "d": text})
            self.store.save(rec)
        except BaseException as e:
            self.running.pop(rec["id"] if rec else "", None)
            if isinstance(e, OSError):
                raise RuntimeError(f"no se pudo guardar la conversación: {e}") from e
            raise
        self._emit(cid, turn, {"t": "user", "d": text})
        stdin = "".join(f"{v}\n" for v in secrets.values()) or None
        try:  # se lanza ya aquí: así el proceso existe cuando start() devuelve
            try:
                turn.proc = await self.spawn(cmd, stdin)
                failed = None
            except Exception as e:  # noqa: BLE001
                failed = e
            turn.task = asyncio.create_task(self._run(rec, turn, engine, failed))
            if turn.stopping and turn.proc is not None:  # le dieron a parar mientras se lanzaba
                turn.killer = asyncio.create_task(self._kill(turn))
        except BaseException:  # p. ej. CancelledError durante el spawn
            self.running.pop(cid, None)
            await self._kill(turn)
            raise
        return cid

    async def _kill(self, turn: Turn) -> None:
        if turn.proc is not None:
            try:
                await turn.proc.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("no se pudo parar el proceso: %s", e)

    async def _run(self, rec: dict, turn: Turn, engine, failed: Exception | None = None) -> None:
        cid, done, seen, known, ended = rec["id"], False, 0, 0, False
        try:
            if failed:
                raise failed
            async for line in turn.proc.lines():
                line = line.strip()
                if not line:
                    continue
                seen += 1
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                for ev in engine.parse(obj) if isinstance(obj, dict) else []:
                    known += 1
                    if ev["t"] == "done" and turn.stopping:
                        ev = {"t": "stopped"}
                    if ev["t"] == "session":
                        rec["session"] = ev["id"]
                    done = done or ev["t"] in ("done", "stopped")
                    self.store.append(rec, ev)
                    if ev["t"] != "text":
                        self.store.save(rec)
                    self._emit(cid, turn, ev)
            code, err = await turn.proc.wait()
            ended = True
            if not done and not (code == 0 and known and not turn.stopping):  # salida limpia con texto: vale
                if turn.stopping:
                    ev = {"t": "stopped"}
                elif seen and not known:
                    ev = {"t": "error", "msg": f"La salida de {engine.label} no se entiende: ¿es una versión nueva?"}
                else:
                    ev = {"t": "error", "msg": (err or "").strip()[-1500:] or f"{engine.label} terminó con código {code}"}
                self.store.append(rec, ev)
                self._emit(cid, turn, ev)
        except Exception as e:  # noqa: BLE001
            log.warning("turno de %s: %s", engine.id, e)
            ev = {"t": "error", "msg": f"{type(e).__name__}: {e}"}
            self.store.append(rec, ev)
            self._emit(cid, turn, ev)
            if not ended:
                await self._kill(turn)
        finally:
            self.running.pop(cid, None)
            try:
                self.store.save(rec)
            except Exception as e:  # noqa: BLE001
                log.warning("no se pudo guardar al acabar el turno: %s", e)
            self._emit(cid, None, {"t": "idle"}, keep=False)
            if self.on_finish:
                try:
                    self.on_finish(rec, turn.events)
                except Exception as e:  # noqa: BLE001
                    log.warning("al acabar el turno: %s", e)

    def rename(self, cid: str, title: str) -> dict | None:
        """Renombra; si hay un turno en marcha, también su registro vivo (si no, el guardado final lo desharía)."""
        t = self.running.get(cid)
        if t and t.rec is not None:
            clean = " ".join(str(title).split())[:80]
            if clean:
                t.rec["title"] = clean
        return self.store.rename(cid, title)

    async def stop(self, cid: str) -> None:
        t = self.running.get(cid)
        if not t:
            return
        t.stopping = True  # si aún se está lanzando, start() lo para en cuanto exista el proceso
        await self._kill(t)
