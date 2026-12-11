import asyncio
import json

import pytest
from tests.test_modules import client

SID = "7f0c498a-d4fb-4620-87f7-16553d8453f6"
CONFIG = """name: prueba
modules:
  asistente:
    enabled: true
    engines:
      agy: {enabled: true}
"""


class FakeProc:
    def __init__(self, lines, code=0):
        self._lines, self.code, self.pid = lines, code, None

    async def lines(self):
        for l in self._lines:
            await asyncio.sleep(0)
            yield l

    async def wait(self):
        return self.code, ""

    async def stop(self):
        pass


@pytest.fixture
def app_(tmp_path, monkeypatch):
    """La app entera con este config.yml y el SSH falso: run() contesta según la orden, spawn() da un CLI falso y
    process() (la Terminal) apunta la orden y cierra enseguida."""
    ran, spawned, processes = [], [], []

    async def run(self, cmd, timeout=15, input=None):
        ran.append(cmd)
        if "command -v" in cmd:
            return "/home/u\n/home/u/.local/bin/" + ("agy" if "command -v agy" in cmd else "claude") + "\n"
        if "auth status" in cmd or "antigravity-oauth-token" in cmd:
            return "version:9.9\nlogin:yes\n"
        if cmd.endswith("models </dev/null"):
            return "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        return ""

    async def spawn(cls, ssh, cmd, input=None):
        spawned.append((cmd, input))
        return FakeProc([json.dumps({"event": "init", "conversation_id": SID}),
                         json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "hola"}}),
                         json.dumps({"event": "result", "result": {"status": "SUCCESS"}})])

    async def process(self, cmd, **kw):
        processes.append(cmd)
        return DeadPty()

    from app import ssh as ssh_mod
    monkeypatch.setattr(ssh_mod.SSH, "run", run)
    monkeypatch.setattr(ssh_mod.SSH, "process", process)
    monkeypatch.setattr(ssh_mod.RemoteProc, "spawn", classmethod(spawn))
    c = client(tmp_path, CONFIG)  # el de tests/test_modules.py: carga el config, crea la app y entra con el PIN
    c.ran, c.spawned, c.processes, c.cfgf = ran, spawned, processes, tmp_path / "config.yml"
    return c


class DeadPty:
    """Una PTY que se cierra nada más abrirse (para ver qué orden lanza la Terminal)."""
    def __init__(self):
        self.stdout, self.stdin = self, self

    async def read(self, n):
        return b""

    def write(self, b):
        pass

    def change_terminal_size(self, c, r):
        pass

    def close(self):
        pass


def test_engines_list_with_status(app_):
    r = app_.get("/api/asistente/engines").json()
    assert [e["id"] for e in r] == ["claude", "agy", "opencode", "codex"]
    agy = r[1]
    assert agy["enabled"] and agy["status"]["logged_in"] and agy["level"] == "read" and agy["efforts"] == []
    assert r[0]["default"] is True
    assert r[2]["enabled"] is False and r[2]["status"] is None and r[2]["login_optional"] is True


def test_models_and_login(app_):
    m = app_.get("/api/asistente/engines/agy/models").json()
    assert m["models"][0]["id"] == "gemini-4-neon-high"
    lg = app_.get("/api/asistente/engines/agy/login").json()
    assert lg["terminal"] == "#terminal/login/agy" and lg["key"] is True and lg["steps"]
    assert app_.get("/api/asistente/engines/nope/login").status_code == 404


def test_chat_over_ws_saves_and_lists(app_):
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"attach": None})
        assert ws.receive_json()["t"] == "state"
        ws.send_json({"send": "hola agy", "new": {"engine": "agy", "model": "gemini-4-neon-high", "effort": ""},
                      "nonce": "n1"})
        evs = []
        while not evs or evs[-1]["t"] != "idle":
            evs.append(ws.receive_json())
    assert evs[0]["t"] == "chat" and evs[0]["nonce"] == "n1"
    cid = evs[0]["chat"]
    assert [e["t"] for e in evs[1:]] == ["user", "session", "text", "done", "idle"]
    cmd, stdin = app_.spawned[0]
    assert "--mode plan" in cmd and stdin is None
    lst = app_.get("/api/asistente/chats").json()
    assert lst[0]["id"] == cid and lst[0]["title"] == "hola agy" and lst[0]["running"] is False
    full = app_.get(f"/api/asistente/chats/{cid}").json()
    assert [m["t"] for m in full["messages"]] == ["user", "text"] and full["session"] == SID


def test_ws_errors_dont_kill_the_socket(app_):
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"send": "x", "new": {"engine": "codex", "model": "", "effort": ""}, "nonce": "z"})
        e = ws.receive_json()
        assert e["t"] == "error" and e["nonce"] == "z"
        ws.send_json({"send": "x", "chat": "11111111-1111-4111-8111-111111111111"})
        assert "ya no existe" in ws.receive_json()["msg"]
        ws.send_json({"attach": None})
        assert ws.receive_json()["t"] == "state"


def test_rename_delete_and_cli_cleanup(app_):
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"send": "borra", "new": {"engine": "agy", "model": "", "effort": ""}, "nonce": "n"})
        while (e := ws.receive_json())["t"] != "idle":
            cid = e["chat"]
    assert app_.patch(f"/api/asistente/chats/{cid}", json={"title": "Otro"}).json()["title"] == "Otro"
    r = app_.delete(f"/api/asistente/chats/{cid}").json()
    assert r == {"deleted": True, "warning": None}
    assert any(f"conversations/{SID}.db" in c for c in app_.ran)
    assert app_.get(f"/api/asistente/chats/{cid}").status_code == 404
    assert app_.delete(f"/api/asistente/chats/{cid}").status_code == 404


def test_config_get_put_live_and_key_secret(app_, tmp_path):
    c = app_.get("/api/asistente/config").json()
    assert c["engines"]["agy"]["enabled"] and c["engines"]["agy"]["key_set"] is False and c["levels"] == ["read", "edit", "all"]
    body = {"default_engine": "agy", "engines": {**c["engines"]}, "report": {**c["report"], "engine": "agy"},
            "keys": {"agy": "AIza-secreta"}}
    body["engines"]["agy"] = {k: c["engines"]["agy"][k] for k in ("enabled", "bin", "home", "cwd", "level", "model", "effort")}
    body["engines"]["agy"]["level"] = "edit"
    body["engines"]["claude"] = {k: c["engines"]["claude"][k] for k in ("enabled", "bin", "home", "cwd", "level", "model", "effort")}
    for k in ("opencode", "codex"):
        body["engines"][k] = {k2: c["engines"][k][k2] for k2 in ("enabled", "bin", "home", "cwd", "level", "model", "effort")}
    r = app_.put("/api/asistente/config", json=body)
    assert r.status_code == 200 and r.json()["engines"]["agy"]["level"] == "edit" and r.json()["engines"]["agy"]["key_set"]
    assert "AIza" not in app_.cfgf.read_text() and "level: edit" in app_.cfgf.read_text()
    # sin reiniciar: el siguiente turno ya va con lo nuevo y la clave por stdin
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"send": "x", "new": {"engine": "agy", "model": "", "effort": ""}, "nonce": "n"})
        while ws.receive_json()["t"] != "idle":
            pass
    cmd, stdin = app_.spawned[-1]
    assert "--mode accept-edits" in cmd and stdin == "AIza-secreta\n" and "AIza" not in cmd
    bad = app_.put("/api/asistente/config", json={"engines": {"agy": {"level": "yolo"}}})
    assert bad.status_code == 400 and "level" in bad.json()["detail"]


def test_report_endpoint_and_me_info(app_):
    assert app_.get("/api/report").json() == {}
    me = app_.get("/api/me").json()
    assert me["asistente"]["diagnosis"] and me["asistente"]["report"] is True


def test_needs_login(app_):
    app_.cookies.clear()
    for p in ["/api/asistente/engines", "/api/asistente/chats", "/api/asistente/config"]:
        assert app_.get(p).status_code == 401


def term_cmd(app_, query):
    with app_.websocket_connect(f"/ws/term?{query}") as ws:
        try:
            ws.receive_bytes()  # la PTY falsa se cierra enseguida
        except Exception:  # noqa: BLE001
            pass
    return app_.processes[-1]


def new_agy_chat(app_):
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"send": "hola", "new": {"engine": "agy", "model": "", "effort": ""}, "nonce": "n"})
        while (e := ws.receive_json())["t"] != "idle":
            cid = e["chat"]
    return cid


def test_terminal_modes_from_asistente(app_):
    cmd = term_cmd(app_, "mode=login&session=agy")
    assert "-s login-agy" in cmd and "/home/u/.local/bin/agy; exec bash -l" in cmd
    cid = new_agy_chat(app_)
    cmd = term_cmd(app_, f"mode=resume&session={cid}")
    assert f"-s r-{cid[:8]}" in cmd and f"--conversation {SID}" in cmd
    assert "-s claude " in term_cmd(app_, "mode=tmux")
    with app_.websocket_connect("/ws/term?mode=resume&session=11111111-1111-4111-8111-111111111111") as ws:
        assert "no tiene sesión" in json.loads(ws.receive_text())["error"]
    with app_.websocket_connect("/ws/term?mode=login&session=nope") as ws:
        assert "motor desconocido" in json.loads(ws.receive_text())["error"]


def test_scheduled_report_any_error_warns_once(app_):
    ctx = app_.app.state.ctx
    from app.modules.asistente.api import Hook
    hook = next(h for h in ctx.hooks if isinstance(h, Hook))
    sent = []

    async def send(title, body, url):
        sent.append(body)

    async def boom(checks):
        raise OSError("disco lleno")

    ctx.push.send = send
    ctx.asistente.report.collect = boom
    asyncio.run(hook._run_report())
    st = ctx.asistente.report.state()
    assert st["day"] and "disco lleno" in st["error"] and len(sent) == 1 and sent[0].startswith("No se pudo hacer:")


def test_report_now_unexpected_error_is_a_clean_http_error(app_):
    async def boom(checks):
        raise OSError("disco lleno")

    app_.app.state.ctx.asistente.report.collect = boom
    r = app_.post("/api/report")
    assert r.status_code == 500 and "disco lleno" in r.json()["detail"]


def test_agy_key_can_be_removed(app_):
    from app.secrets import load_secrets
    data = app_.app.state.cfg.data_dir
    assert app_.put("/api/asistente/config", json={"keys": {"agy": "AIza-secreta"}}).json()["engines"]["agy"]["key_set"]
    r = app_.put("/api/asistente/config", json={"keys": {"agy": ""}})  # vacío: se deja la que había
    assert r.json()["engines"]["agy"]["key_set"] is True
    r = app_.put("/api/asistente/config", json={"keys": {"agy": None}})  # null: se quita
    assert r.status_code == 200 and r.json()["engines"]["agy"]["key_set"] is False
    assert "agy_api_key" not in load_secrets(data).get("asistente", {}) and "AIza" not in r.text


def test_ws_bad_types_and_failing_stop_dont_kill_the_socket(app_):
    import time
    from app.ssh import SSHError
    chats = app_.app.state.ctx.asistente.chats

    async def slow_fail(cid):
        await asyncio.sleep(1.5)
        raise SSHError("no llega")

    chats.stop = slow_fail
    with app_.websocket_connect("/ws/asistente") as ws:
        ws.send_json({"send": "x", "chat": 123})
        assert "ya no existe" in ws.receive_json()["msg"]
        t0 = time.monotonic()
        ws.send_json({"stop": "11111111-1111-4111-8111-111111111111"})
        ws.send_json({"attach": None})
        assert ws.receive_json()["t"] == "state" and time.monotonic() - t0 < 1  # parar no bloquea el resto
        time.sleep(1.7)  # el fallo del stop tampoco cierra el socket
        ws.send_json({"attach": None})
        assert ws.receive_json()["t"] == "state"


def test_engine_without_home_uses_claudes(app_):
    app_.put("/api/asistente/config", json={"engines": {"claude": {"home": "/srv/ia", "cwd": "/srv"}}})
    st = app_.get("/api/asistente/engines/agy/status").json()
    assert any("H=/srv/ia" in c for c in app_.ran) and st["cwd"] == "/srv"


def test_put_only_changes_what_it_gets(app_):
    app_.put("/api/asistente/config", json={"engines": {"agy": {"level": "edit"}}})
    r = app_.put("/api/asistente/config", json={"engines": {"agy": {"model": "x"}}, "report": {"notes": "hola"}}).json()
    assert r["engines"]["agy"]["level"] == "edit" and r["engines"]["agy"]["model"] == "x"
    assert r["engines"]["agy"]["enabled"] and r["engines"]["claude"]["enabled"]
    assert r["report"]["notes"] == "hola" and r["report"]["at"] == "09:00"
    assert app_.put("/api/asistente/config", json={"engines": {"agy": "x"}}).status_code == 400


class LoginPty:
    """El login de agy de mentira: menú, enlace y, tras el código, se queda esperando."""
    def __init__(self):
        self.stdout, self.stdin = self, self
        self.q = asyncio.Queue()
        for s in ("Select login method:\r\n> 1. Google OAuth", "\x1b[2J"):
            self.q.put_nowait(s)
        self.written = []

    async def read(self, n):
        return await self.q.get()

    def write(self, s):
        self.written.append(s)
        if s == "\r" and len(self.written) == 1:
            self.q.put_nowait("Open the URL:\r\n https://accounts.google.com/o/oauth2/auth?x=1\r\n")

    def close(self):
        self.q.put_nowait("")


def test_guided_login(app_, monkeypatch):
    from app import ssh as ssh_mod
    pty, logged = LoginPty(), []

    async def process(self, cmd, **kw):
        assert kw["term_size"][0] >= 500  # ancha: el enlace sale en una sola línea
        return pty

    old_run = ssh_mod.SSH.run

    async def run(self, cmd, timeout=15, input=None):
        if cmd.startswith("if test -s"):
            return "login:yes\n" if logged else ""
        return await old_run(self, cmd, timeout, input)

    monkeypatch.setattr(ssh_mod.SSH, "process", process)
    monkeypatch.setattr(ssh_mod.SSH, "run", run)
    r = app_.post("/api/asistente/engines/agy/login").json()
    assert r == {"url": "https://accounts.google.com/o/oauth2/auth?x=1", "site": "Google", "code": None}
    assert app_.post("/api/asistente/engines/agy/login/code", json={"code": ""}).status_code == 400
    logged.append(1)
    r = app_.post("/api/asistente/engines/agy/login/code", json={"code": "4/abc"}).json()
    assert r == {"ok": True, "msg": "", "retry": False} and "4/abc" in pty.written
    gone = app_.post("/api/asistente/engines/agy/login/code", json={"code": "4/abc"})
    assert gone.status_code == 400 and "caducado" in gone.json()["detail"]
    assert app_.delete("/api/asistente/engines/agy/login").json() == {"stopped": True}
    assert app_.post("/api/asistente/engines/nope/login").status_code == 404


class DevicePty(LoginPty):
    """El login de Codex de mentira: enlace y código de una vez; luego espera a que se entre en la página."""
    def __init__(self):
        self.stdout, self.stdin = self, self
        self.q = asyncio.Queue()
        self.q.put_nowait("1. Open this link\r\n   https://auth.openai.com/codex/device\r\n"
                          "2. Enter this one-time code\r\n   V6JD-GF1DC\r\n")
        self.written = []


def test_guided_device_login(app_, monkeypatch):
    from app import ssh as ssh_mod
    pty, logged, cmds = DevicePty(), [], []

    async def process(self, cmd, **kw):
        cmds.append(cmd)
        return pty

    old_run = ssh_mod.SSH.run

    async def run(self, cmd, timeout=15, input=None):
        if cmd.startswith("if ") and "login status" in cmd:
            return "login:yes\n" if logged else ""
        return await old_run(self, cmd, timeout, input)

    monkeypatch.setattr(ssh_mod.SSH, "process", process)
    monkeypatch.setattr(ssh_mod.SSH, "run", run)
    monkeypatch.setattr("app.modules.asistente.api.LOGIN_WAIT", 0.3)
    with app_:  # un solo bucle de eventos para todas las peticiones (como en el servidor): la PTY sigue viva
        r = app_.post("/api/asistente/engines/codex/login").json()
        assert r == {"url": "https://auth.openai.com/codex/device", "site": "ChatGPT", "code": "V6JD-GF1DC"}
        assert cmds[0].endswith("login --device-auth")
        assert app_.post("/api/asistente/engines/codex/login/wait").json() == {"ok": False, "msg": "", "retry": True}
        logged.append(1)
        assert app_.post("/api/asistente/engines/codex/login/wait").json() == {"ok": True, "msg": "", "retry": False}
        assert pty.written == []  # no se le teclea nada
        gone = app_.post("/api/asistente/engines/codex/login/wait")
        assert gone.status_code == 400 and "caducado" in gone.json()["detail"]


def test_ollama_detect_and_add(app_, monkeypatch):
    from app import ssh as ssh_mod
    files, writes = {}, []

    async def run(self, cmd, timeout=15, input=None):
        if "/api/tags" in cmd:  # antes que «command -v»: la orden también lo lleva (curl o wget)
            return '{"models": [{"name": "qwen3:8b"}]}' if "11434" in cmd else "__NO_OLLAMA__"
        if "command -v" in cmd:
            return "/home/u\n/home/u/.opencode/bin/opencode\n"
        if "PATH:" in cmd:  # read_script
            return "PATH:/home/u/.config/opencode/opencode.json\n" + files.get("cfg", "")
        if "bak-pocketpanel" in cmd:  # write_script
            writes.append(input)
            files["cfg"] = input
            return ""
        return ""

    monkeypatch.setattr(ssh_mod.SSH, "run", run)
    r = app_.get("/api/asistente/engines/opencode/ollama").json()
    assert r["found"] is True and r["models"] == ["qwen3:8b"] and r["added"] == []
    assert r["config"] == "/home/u/.config/opencode/opencode.json" and "qwen3:8b" in r["snippet"]
    r = app_.post("/api/asistente/engines/opencode/ollama", json={"models": ["qwen3:8b"]}).json()
    assert r["ok"] is True and r["added"] == ["qwen3:8b"] and len(writes) == 1
    assert app_.get("/api/asistente/engines/opencode/ollama").json()["added"] == ["qwen3:8b"]
    assert app_.get("/api/asistente/engines/opencode/ollama?url=http://127.0.0.1:9").json()["found"] is False
    assert app_.get("/api/asistente/engines/opencode/ollama?url=http://x;id").status_code == 400
    assert app_.post("/api/asistente/engines/opencode/ollama", json={"models": ["otro:1b"]}).status_code == 400
    files["cfg"] = "// comentario\n{}"
    r = app_.post("/api/asistente/engines/opencode/ollama", json={"models": ["qwen3:8b"]})
    assert r.status_code == 400 and "a mano" in r.json()["detail"] and len(writes) == 1
