import asyncio
import logging
import shlex
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect

from ... import auth
from ...config import ConfigError, load_config
from ...config_writer import apply_changes
from ...core import json_body
from ...monitor import due_daily
from ...secrets import load_secrets, save_secrets
from ...ssh import RemoteProc, SSHError
from . import CHECKS, ENGINE_DEFAULT, LEVELS, READY, ollama
from .chat import Chats, summary
from .login import LoginSession
from .engines import ENGINES
from .engines.base import Resolver, for_record, parse_status
from .models import ModelCache
from .report import Report
from .store import ChatStore
from .uploads import MAX_BYTES, clean_old, safe_name

log = logging.getLogger("pocketpanel.asistente")
LOGIN_WAIT = 45  # segundos que espera cada petición del login por código de dispositivo

DIAGNOSIS = """Diagnóstico completo del servidor

Comprueba que todo funciona. NO cambies nada sin preguntarme: si algo está roto, explícame qué pasa y propón el arreglo.

Revisa, por este orden:
1. Contenedores: que estén todos en marcha, reinicios recientes (RestartCount), healthchecks y errores en los últimos logs.
2. Que cada servicio web responde: curl a http://127.0.0.1:<puerto> de cada puerto publicado.
3. Discos: espacio, SMART si está disponible y RAID si lo hay.
4. Backups y montajes de red, si los hay.
5. Red: DNS, Tailscale y salida a internet.

Termina con una tabla ✅/⚠️/❌ por apartado y una lista corta de lo que recomiendas arreglar, de más a menos urgente."""


def error_text(e: Exception) -> str:
    """Los errores previstos tal cual; los demás, con su tipo (para saber qué ha pasado)."""
    return str(e) if isinstance(e, (ValueError, RuntimeError, SSHError)) else f"{type(e).__name__}: {e}"


class Asistente:
    """Lo que el módulo deja en ctx.asistente (la Terminal lo usa para tmux, continuar y login)."""

    def __init__(self, ctx):
        self.ctx = ctx
        cfg = ctx.cfg
        data = Path(cfg.data_dir) / "asistente"
        self.store = ChatStore(str(data / "chats"))
        self.models = ModelCache(str(data / "models.json"))
        self.resolver = Resolver(ctx.ssh.run, env_home=cfg.claude_home, env_cwd=cfg.claude_cwd)
        self.chats = Chats(self.store, lambda cmd, inp: RemoteProc.spawn(ctx.ssh, cmd, inp),
                           self.engine, self.paths, self.secrets)
        self.report = Report(ctx, self.chats, lambda: self.opts()["report"])
        self.logins: dict = {}  # motor → LoginSession en marcha

    def opts(self) -> dict:
        return self.ctx.cfg.mod("asistente")

    def engine(self, eid: str, need_enabled: bool = True):
        if eid not in ENGINES:
            raise ValueError(f"motor desconocido: {eid}")
        o = self.opts()["engines"][eid]
        if need_enabled and not o["enabled"]:
            raise ValueError(f"{ENGINES[eid].label} está desactivado en ⚙")
        if eid != "claude":  # sin HOME ni carpeta propios: los de Claude (en el servidor suelen ir juntos)
            c = self.opts()["engines"].get("claude") or {}
            o = {**o, "home": o.get("home") or c.get("home") or "", "cwd": o.get("cwd") or c.get("cwd") or ""}
        return ENGINES[eid](), o

    async def paths(self, engine, opts):
        return await self.resolver.paths(engine, opts)

    def secrets(self, eid: str) -> dict:
        e = ENGINES.get(eid)
        if not e or not e.key_env:
            return {}
        k = load_secrets(self.ctx.cfg.data_dir).get("asistente", {}).get(f"{eid}_api_key")
        return {e.key_env: k} if k else {}

    async def status(self, eid: str) -> dict:
        engine, o = self.engine(eid, need_enabled=False)
        try:
            p = await self.paths(engine, o)
            out = await self.ctx.ssh.run(engine.status_script(p), timeout=20)
        except SSHError as e:
            return {"installed": False, "version": "", "logged_in": False, "detail": str(e)}
        return {**parse_status(out, has_key=bool(self.secrets(eid))), "bin": p.bin, "home": p.home, "cwd": p.cwd,
                "detail": ""}

    async def terminal(self, mode: str, arg: str | None):
        """(sesión de tmux, carpeta, orden) para la pestaña Terminal."""
        if mode == "tmux":
            engine, o = self.engine("claude")
            p = await self.paths(engine, o)
            return "claude", p.cwd, f"HOME={shlex.quote(p.home)} {shlex.quote(p.bin)}"
        if mode == "resume":
            rec = self.store.get(arg or "")
            if not rec or not rec.get("session"):
                raise ValueError("esa conversación aún no tiene sesión en el CLI")
            engine, o = self.engine(rec["engine"], need_enabled=False)
            p = for_record(await self.paths(engine, o), rec)
            return f"r-{rec['id'][:8]}", p.cwd, engine.resume_cmd(p, rec["session"])
        if mode == "login":
            engine, o = self.engine(arg or "", need_enabled=False)
            p = await self.paths(engine, o)
            return f"login-{engine.id}", p.cwd, engine.login_cmd(p)
        raise ValueError("modo no válido")

    async def login_start(self, eid: str) -> dict:
        """Arranca el login guiado y espera al enlace."""
        self.login_stop(eid)
        engine, o = self.engine(eid, need_enabled=False)
        p = await self.paths(engine, o)
        proc = await self.ctx.ssh.process(engine.login_cmd(p), term_type="xterm-256color", term_size=(1000, 100))

        async def check() -> bool:
            try:
                out = await self.ctx.ssh.run(f"if {engine.login_check(p)} >/dev/null 2>&1; then echo login:yes; fi")
            except SSHError:
                return False
            return "login:yes" in out

        s = self.logins[eid] = LoginSession(engine, proc, check)
        asyncio.get_running_loop().call_later(600, lambda: self.logins.get(eid) is s and self.login_stop(eid))
        url = await s.wait_url(25)
        if not url:
            self.login_stop(eid)
            raise ValueError("No ha salido el enlace para iniciar sesión" + (f":\n{s.tail()}" if s.tail() else "."))
        return {"url": url, "site": engine.login_site, "code": s.code}

    async def login_code(self, eid: str, code: str) -> dict:
        s = self.logins.get(eid)
        if not s:
            raise ValueError("El inicio de sesión ha caducado: vuelve a empezar.")
        if not code.strip() or len(code) > 2000:
            raise ValueError("Pega el código que te ha dado la página.")
        ok, msg = await s.send_code(code)
        if ok or s.ended.is_set():
            self.logins.pop(eid, None)
        return {"ok": ok, "msg": msg, "retry": not ok and not s.ended.is_set()}

    async def login_wait(self, eid: str) -> dict:
        """Login por código de dispositivo: espera un rato a que el usuario acabe en la página (el móvil repite)."""
        s = self.logins.get(eid)
        if not s:
            raise ValueError("El inicio de sesión ha caducado: vuelve a empezar.")
        ok, msg = await s.wait_login(LOGIN_WAIT)
        if ok or s.ended.is_set():
            self.logins.pop(eid, None)
        return {"ok": ok, "msg": msg, "retry": not ok and not s.ended.is_set()}

    def login_stop(self, eid: str) -> None:
        s = self.logins.pop(eid, None)
        if s:
            s.close()

    def reload(self) -> None:
        cfg = self.ctx.cfg
        cfg.modules["asistente"] = load_config(cfg.config_path, {"PANEL_DATA": cfg.data_dir}).mod("asistente")
        self.resolver.clear()

    def config_view(self) -> dict:
        o = self.opts()
        keys = load_secrets(self.ctx.cfg.data_dir).get("asistente", {})
        engines = {}
        for eid, e in o["engines"].items():
            info = ENGINES[eid]().info() if eid in ENGINES else {"id": eid, "label": eid}
            engines[eid] = {**e, **info, "ready": eid in READY, "key_set": bool(keys.get(f"{eid}_api_key"))}
        return {"default_engine": o["default_engine"], "engines": engines, "report": o["report"],
                "checks": list(CHECKS), "levels": list(LEVELS), "ready": list(READY)}


class Hook:
    def __init__(self, ctx, a: Asistente, uploads_dir: str):
        self.ctx, self.a, self.uploads_dir = ctx, a, uploads_dir
        self._task = None

    async def _run_report(self):
        try:
            await self.a.report.run(scheduled=True)
        except Exception as e:  # noqa: BLE001 — cualquier fallo: se avisa una vez y hasta mañana
            log.warning("resumen diario: %s", e)
            try:
                await self.a.report.failed(error_text(e))
            except Exception as e2:  # noqa: BLE001
                log.warning("no se pudo avisar del fallo del resumen: %s", e2)

    async def tick(self, n, now):
        from datetime import datetime
        at = self.a.opts()["report"]["at"]
        st = self.a.report.state()
        if due_daily(datetime.now(self.ctx.tz), at, st.get("day")) and not (self._task and not self._task.done()):
            self._task = asyncio.create_task(self._run_report())
        if n % 120 == 0:
            clean_old(self.uploads_dir)
        return []


def setup(ctx) -> APIRouter:
    cfg = ctx.cfg
    Path(cfg.uploads_dir).mkdir(parents=True, exist_ok=True)
    a = ctx.asistente = Asistente(ctx)
    ctx.hooks.append(Hook(ctx, a, cfg.uploads_dir))
    ctx.busy_checks.append(lambda: (f"El asistente está trabajando en {a.chats.busy()} "
                                    f"conversación{'es' if a.chats.busy() > 1 else ''}") if a.chats.busy() else None)
    ctx.info["asistente"] = {"diagnosis": a.opts()["diagnosis"] or DIAGNOSIS,
                             "report": a.opts()["report"]["at"] is not None}

    def finished(rec, events):
        if a.report.is_report(rec):  # el resumen se avisa siempre
            asyncio.create_task(a.report.finished(rec, events))
        elif not any(ctx.visible.values()):  # solo si nadie está mirando la app
            label = ENGINES[rec["engine"]].label if rec["engine"] in ENGINES else "El asistente"
            asyncio.create_task(ctx.push.send(f"{label} ha terminado", summary(events), f"/#asistente/{rec['id']}"))

    a.chats.on_finish = finished
    authed = [Depends(auth.require_auth)]
    r = APIRouter()

    def known(eid: str):
        if eid not in ENGINES or eid not in READY:
            raise HTTPException(404, "motor desconocido")

    @r.get("/api/asistente/engines", dependencies=authed)
    async def engines():
        o = a.opts()
        ids = [e for e in READY if e in ENGINES]
        st = await asyncio.gather(*[a.status(e) if o["engines"][e]["enabled"] else asyncio.sleep(0, None) for e in ids])
        return [{**ENGINES[e]().info(), **{k: o["engines"][e][k] for k in ("enabled", "level", "model", "effort")},
                 "default": e == o["default_engine"], "status": s} for e, s in zip(ids, st)]

    @r.get("/api/asistente/engines/{eid}/status", dependencies=authed)
    async def engine_status(eid: str):
        known(eid)
        return await a.status(eid)

    async def cfg_run(cmd, timeout=15, input=None):
        return await ctx.ssh.run(cmd, timeout=timeout, input=input)

    @r.get("/api/asistente/engines/{eid}/models", dependencies=authed)
    async def engine_models(eid: str, refresh: int = 0):
        known(eid)
        engine, o = a.engine(eid, need_enabled=False)

        async def fetch():
            return await engine.models(cfg_run, await a.paths(engine, o))

        return await a.models.get(eid, fetch, refresh=bool(refresh))

    @r.get("/api/asistente/engines/{eid}/login", dependencies=authed)
    async def engine_login(eid: str):
        known(eid)
        engine, o = a.engine(eid, need_enabled=False)
        try:
            cmd = engine.login_cmd(await a.paths(engine, o))
        except SSHError as e:
            raise HTTPException(503, str(e))
        return {"cmd": cmd, "steps": list(engine.login_steps), "terminal": f"#terminal/login/{eid}",
                "key": bool(engine.key_env), "key_help": engine.key_help}

    @r.post("/api/asistente/engines/{eid}/login", dependencies=authed)
    async def login_start(eid: str):
        known(eid)
        try:
            return await a.login_start(eid)
        except (ValueError, SSHError) as e:
            raise HTTPException(400, str(e))

    @r.post("/api/asistente/engines/{eid}/login/code", dependencies=authed)
    async def login_code(eid: str, request: Request):
        known(eid)
        try:
            return await a.login_code(eid, str((await json_body(request)).get("code") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @r.post("/api/asistente/engines/{eid}/login/wait", dependencies=authed)
    async def login_wait(eid: str):
        known(eid)
        try:
            return await a.login_wait(eid)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @r.delete("/api/asistente/engines/{eid}/login", dependencies=authed)
    async def login_stop(eid: str):
        known(eid)
        a.login_stop(eid)
        return {"stopped": True}

    async def ollama_ctx(url: str | None):
        try:
            u = ollama.clean_url(url or ollama.DEFAULT_URL)
        except ValueError as e:
            raise HTTPException(400, str(e))
        engine, o = a.engine("opencode", need_enabled=False)
        try:
            p = await a.paths(engine, o)
            found = ollama.parse_tags(await ctx.ssh.run(ollama.tags_script(u), timeout=20))
            path, text = ollama.parse_read(await ctx.ssh.run(ollama.read_script(p.home), timeout=15))
        except (SSHError, ValueError) as e:
            raise HTTPException(503, str(e))
        return u, found, path, text

    @r.get("/api/asistente/engines/opencode/ollama", dependencies=authed)
    async def ollama_get(url: str = ""):
        u, found, path, text = await ollama_ctx(url)
        names = found or []
        return {"url": u, "found": found is not None, "models": names, "added": ollama.present(text),
                "config": path, "snippet": ollama.snippet(u, names or ["nombre-del-modelo"])}

    @r.post("/api/asistente/engines/opencode/ollama", dependencies=authed)
    async def ollama_add(request: Request):
        b = await json_body(request)
        u, found, path, text = await ollama_ctx(str(b.get("url") or ""))
        if found is None:
            raise HTTPException(400, f"Ollama no contesta en {u}")
        want = b.get("models") if isinstance(b.get("models"), list) else found
        if not want or any(m not in found for m in want):
            raise HTTPException(400, "elige modelos que tenga Ollama")
        try:
            new, added = ollama.merge(text, u, want)
            await ctx.ssh.run(ollama.write_script(path), timeout=15, input=new)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except SSHError as e:
            raise HTTPException(503, str(e))
        a.models.forget("opencode")
        return {"ok": True, "added": added, "config": path, "backup": f"{path}.bak-pocketpanel" if text.strip() else None}

    @r.get("/api/asistente/config", dependencies=authed)
    async def get_config():
        return a.config_view()

    @r.put("/api/asistente/config", dependencies=authed)
    async def put_config(request: Request):
        # Solo cambia lo que llega (un campo suelto vale): lo demás se queda como está ahora en config.yml, así una
        # página abierta desde hace rato no pisa lo que se cambió desde otro sitio
        b = await json_body(request)
        o = a.opts()
        values = {}
        if "default_engine" in b:
            values["default_engine"] = b["default_engine"]
        if isinstance(b.get("engines"), dict):
            values["engines"] = {eid: {k: v for k, v in e.items() if k in ENGINE_DEFAULT} for eid, e in o["engines"].items()}
            for eid, e in b["engines"].items():
                if not isinstance(e, dict):
                    raise HTTPException(400, f"engines.{eid}: tiene que ser un diccionario")
                values["engines"].setdefault(eid, {}).update({k: v for k, v in e.items() if k in ENGINE_DEFAULT})
        if isinstance(b.get("report"), dict):
            values["report"] = {**o["report"], **b["report"]}
        try:
            apply_changes(cfg.config_path, {"PANEL_DATA": cfg.data_dir}, module="asistente", values=values)
        except ConfigError as e:
            raise HTTPException(400, str(e))
        given = {eid: v for eid, v in (b["keys"] if isinstance(b.get("keys"), dict) else {}).items()
                 if eid in ENGINES and ENGINES[eid].key_env}
        keys = {f"{eid}_api_key": str(v).strip() for eid, v in given.items() if str(v or "").strip()}
        clear = [f"{eid}_api_key" for eid, v in given.items() if v is None]  # null = quitar la clave
        if keys or clear:
            save_secrets(cfg.data_dir, "asistente", keys, clear=clear)
        a.reload()
        ctx.info["asistente"]["report"] = a.opts()["report"]["at"] is not None
        return a.config_view()

    @r.get("/api/asistente/chats", dependencies=authed)
    async def chats():
        return [{**c, "running": c["id"] in a.chats.running} for c in a.store.list()]

    @r.get("/api/asistente/chats/{cid}", dependencies=authed)
    async def chat(cid: str):
        rec = a.chats.history(cid)
        if rec is None:
            raise HTTPException(404, "no existe")
        return rec

    @r.patch("/api/asistente/chats/{cid}", dependencies=authed)
    async def rename(cid: str, request: Request):
        rec = a.chats.rename(cid, str((await json_body(request)).get("title") or ""))
        if rec is None:
            raise HTTPException(404, "no existe")
        rec.pop("messages", None)
        return rec

    @r.delete("/api/asistente/chats/{cid}", dependencies=authed)
    async def delete(cid: str):
        rec = a.store.get(cid)
        if rec is None:
            raise HTTPException(404, "no existe")
        if cid in a.chats.running:
            raise HTTPException(409, "está trabajando: páralo primero")
        warning = None
        if rec.get("session") and rec["engine"] in ENGINES:
            try:
                engine, o = a.engine(rec["engine"], need_enabled=False)
                await ctx.ssh.run(engine.delete_script(for_record(await a.paths(engine, o), rec), rec["session"]))
            except (SSHError, ValueError) as e:
                warning = f"Borrada del panel, pero no del CLI: {e}"
        a.store.delete(cid)
        return {"deleted": True, "warning": warning}

    @r.post("/api/asistente/upload", dependencies=authed)
    async def upload(file: UploadFile):
        name = safe_name(file.filename)
        dest = Path(cfg.uploads_dir) / name
        size = 0
        with dest.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    f.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, "máximo 25 MB por archivo")
                f.write(chunk)
        return {"name": file.filename, "path": f"{cfg.host_dir}/uploads/{name}"}

    @r.get("/api/report", dependencies=authed)
    async def report_state():
        return a.report.state()

    @r.post("/api/report", dependencies=authed)
    async def report_now():
        try:
            started = await a.report.run()
        except (ValueError, RuntimeError, SSHError) as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # noqa: BLE001
            log.warning("resumen manual: %s", e)
            raise HTTPException(500, f"no se pudo lanzar el resumen: {error_text(e)}")
        if not started:
            raise HTTPException(409, "el resumen anterior sigue en marcha; prueba en un rato")
        return {"started": True}

    async def stop_quietly(cid: str) -> None:
        try:
            await a.chats.stop(cid)
        except Exception as e:  # noqa: BLE001
            log.warning("no se pudo parar %s: %s", cid, e)

    @r.websocket("/ws/asistente")
    async def ws_asistente(ws: WebSocket):
        if not await auth.ws_authed(ws):
            return
        await ws.accept()
        q = a.chats.subscribe()
        ctx.visible[id(ws)] = True

        async def push():
            while True:
                await ws.send_json(await q.get())

        pusher = asyncio.create_task(push())
        stops: set = set()  # parar tarda (espera en el host): va aparte para no bloquear el resto de mensajes
        try:
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                if "attach" in msg:
                    # Por la misma cola y sin await de por medio: el orden con el directo queda garantizado
                    q.put_nowait(a.chats.state())
                    for ev in a.chats.snapshot(str(msg["attach"] or "")):
                        q.put_nowait({**ev, "replay": True})
                elif "send" in msg:
                    chat = str(msg["chat"]) if msg.get("chat") else None
                    try:
                        new = msg.get("new") if isinstance(msg.get("new"), dict) else None
                        await a.chats.start(str(msg["send"]), chat=None if new else chat, new=new,
                                            nonce=msg.get("nonce"))
                    except Exception as e:  # noqa: BLE001 — un envío que falla no cierra el socket
                        if not isinstance(e, (RuntimeError, ValueError, SSHError)):
                            log.warning("envío al asistente: %s", e)
                        q.put_nowait({"t": "error", "msg": str(e) or type(e).__name__, "chat": chat,
                                      "nonce": msg.get("nonce")})
                elif msg.get("stop"):
                    t = asyncio.create_task(stop_quietly(str(msg["stop"])))
                    stops.add(t)
                    t.add_done_callback(stops.discard)
                elif "visible" in msg:
                    ctx.visible[id(ws)] = bool(msg["visible"])
        except (WebSocketDisconnect, RuntimeError, ValueError):
            pass
        finally:
            a.chats.unsubscribe(q)
            ctx.visible.pop(id(ws), None)
            pusher.cancel()

    return r
