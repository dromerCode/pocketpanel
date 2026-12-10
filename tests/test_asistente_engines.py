import shlex

import pytest

from app.modules.asistente.engines.base import Engine, Paths, Resolver, clip, find_script, parse_status, wrap

P = Paths(home="/home/u", cwd="/srv/demo", bin="/home/u/.local/bin/x")


def test_wrap_quotes_everything_and_reads_secrets_from_stdin():
    cmd = wrap(P, [P.bin, "-p", "hola $(whoami) 'x'"], ["GEMINI_API_KEY"])
    assert cmd.startswith("IFS= read -r GEMINI_API_KEY; export GEMINI_API_KEY; cd /srv/demo && echo PID:$$ && exec env HOME=/home/u ")
    assert cmd.endswith(" </dev/null")
    args = shlex.split(cmd.split("exec env HOME=/home/u ", 1)[1][:-len(" </dev/null")])
    assert args == [P.bin, "-p", "hola $(whoami) 'x'"]
    assert "read" not in wrap(P, [P.bin])


def test_clip():
    assert clip("abc") == "abc" and clip("x" * 9000).endswith("…") and len(clip("x" * 9000)) == 8001


def test_parse_status():
    assert parse_status("version:2.1.3 (Claude Code)\nlogin:yes\n") == {"installed": True, "version": "2.1.3 (Claude Code)", "logged_in": True}
    assert parse_status("version:1.5\nlogin:no\n") == {"installed": True, "version": "1.5", "logged_in": False}
    assert parse_status("version:1.5\nlogin:no\n", has_key=True)["logged_in"] is True
    assert parse_status("missing\n") == {"installed": False, "version": "", "logged_in": False}
    assert parse_status("") == {"installed": False, "version": "", "logged_in": False}


def test_find_script_runs_in_a_real_shell(tmp_path):
    import subprocess
    (tmp_path / ".local/bin").mkdir(parents=True)
    b = tmp_path / ".local/bin/fakecli"
    b.write_text("#!/bin/sh\necho 1\n")
    b.chmod(0o755)
    out = subprocess.run(["sh", "-c", find_script(str(tmp_path), ("fakecli",), (".local/bin",))],
                         capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout.split("\n")
    assert out[0] == str(tmp_path) and out[1] == str(b)
    out = subprocess.run(["sh", "-c", find_script(str(tmp_path), ("nope",), (".local/bin",))],
                         capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout.split()
    assert out == [str(tmp_path)]


class Fake(Engine):
    id, label, bins, bin_dirs = "fake", "Fake", ("fakecli",), (".local/bin",)

    def args(self, text, session, model, effort, level):
        return ["-p", text, "--level", level] + (["--resume", session] if session else [])


def test_build_cmd_validates_level_and_session():
    e = Fake()
    assert "--level read" in e.build_cmd("hola", None, "", "", "read", P)
    with pytest.raises(ValueError, match="nivel"):
        e.build_cmd("hola", None, "", "", "yolo", P)
    with pytest.raises(ValueError, match="sesión"):
        e.build_cmd("hola", "x; rm -rf /", "", "", "read", P)
    assert "--resume 7f0c498a-d4fb-4620-87f7-16553d8453f6" in e.build_cmd(
        "hola", "7f0c498a-d4fb-4620-87f7-16553d8453f6", "", "", "read", P)


async def test_resolver_autodetects_once_and_respects_config():
    calls = []

    async def run(cmd, timeout=15, input=None):
        calls.append(cmd)
        return "/home/u\n/home/u/.local/bin/fakecli\n"

    r = Resolver(run)
    p = await r.paths(Fake(), {"home": "", "cwd": "", "bin": ""})
    assert p == Paths("/home/u", "/home/u", "/home/u/.local/bin/fakecli")
    await r.paths(Fake(), {"home": "", "cwd": "", "bin": ""})
    assert len(calls) == 1  # en caché
    p = await r.paths(Fake(), {"home": "/home/v", "cwd": "/srv", "bin": "/opt/f"})
    assert p == Paths("/home/u", "/srv", "/opt/f")  # el HOME lo confirma el host; bin y cwd mandan los de la config


async def test_resolver_does_not_cache_a_missing_binary():
    n = 0

    async def run(cmd, timeout=15, input=None):
        nonlocal n
        n += 1
        return "/home/u\n"

    r = Resolver(run)
    p = await r.paths(Fake(), {"home": "", "cwd": "", "bin": ""})
    assert p.bin == "/home/u/.local/bin/fakecli"  # el sitio de siempre, aunque aún no esté
    await r.paths(Fake(), {"home": "", "cwd": "", "bin": ""})
    assert n == 2  # se vuelve a buscar: quizá lo instalan luego


async def test_resolver_env_home_for_every_engine():
    seen = []

    async def run(cmd, timeout=15, input=None):
        seen.append(cmd)
        return "/home/r\n"

    class C(Fake):
        id = "claude"

    r = Resolver(run, env_home="/home/r", env_cwd="/srv/r")
    assert (await r.paths(C(), {"home": "", "cwd": "", "bin": ""})).cwd == "/srv/r"
    assert "/home/r" in seen[0]
    assert (await r.paths(Fake(), {"home": "", "cwd": "", "bin": ""})).cwd == "/srv/r"
    assert "/home/r" in seen[1]


async def test_remote_proc_spawn_sends_input_on_stdin_and_closes_it():
    from app.ssh import RemoteProc

    class FakeStdin:
        def __init__(self):
            self.data, self.eof = "", False

        def write(self, s):
            self.data += s

        def write_eof(self):
            self.eof = True

    class FakeStderr:
        async def read(self):
            return ""

    class FakeProc:
        def __init__(self):
            self.stdin, self.stderr = FakeStdin(), FakeStderr()

    proc = FakeProc()

    class FakeSSH:
        async def process(self, cmd, **kw):
            self.cmd = cmd
            return proc

    ssh = FakeSSH()
    rp = await RemoteProc.spawn(ssh, "cat", input="clave-secreta\n")
    assert ssh.cmd == "cat"
    assert proc.stdin.data == "clave-secreta\n" and proc.stdin.eof is True
    assert rp.proc is proc


async def test_remote_proc_stop_before_pid_waits_for_it_and_kills():
    import asyncio
    from app.ssh import RemoteProc

    class Out:
        def __init__(self):
            self.q = asyncio.Queue()

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.q.get()

    class FakeStderr:
        async def read(self):
            return ""

    class FakeProc:
        def __init__(self):
            self.stdout, self.stderr, self.closed = Out(), FakeStderr(), False

        def close(self):
            self.closed = True

    class FakeSSH:
        def __init__(self):
            self.ran = []

        async def run(self, cmd, **kw):
            self.ran.append(cmd)
            return ""

    ssh, proc = FakeSSH(), FakeProc()
    rp = RemoteProc(ssh, proc)
    reader = asyncio.create_task(anext(rp.lines()))
    stop = asyncio.create_task(rp.stop())
    await asyncio.sleep(0.05)
    assert ssh.ran == [] and not proc.closed  # aún sin PID: no se cierra a ciegas
    proc.stdout.q.put_nowait("PID:4242\n")
    proc.stdout.q.put_nowait('{"x":1}\n')
    await stop
    assert any("kill -INT 4242" in c for c in ssh.ran)
    assert await reader == '{"x":1}\n'
    reader2 = RemoteProc(ssh, FakeProc())  # nunca llega el PID: se cierra el canal
    reader2.PID_WAIT = 0.05
    await reader2.stop()
    assert reader2.proc.closed


def test_wrap_puts_plain_env_after_home_and_quotes_it():
    cmd = wrap(P, [P.bin, "run"], env={"OPENCODE_CONFIG_CONTENT": '{"a": "b c"}'})
    rest = cmd.split("exec env HOME=/home/u ", 1)[1].removesuffix(" </dev/null")
    assert shlex.split(rest) == ['OPENCODE_CONFIG_CONTENT={"a": "b c"}', P.bin, "run"]
    with pytest.raises(ValueError):
        wrap(P, [P.bin], env={"MAL NOMBRE": "x"})


class FakeEnv(Fake):
    login_optional = True

    def env(self, level):
        return {"FAKE_LEVEL": level}


def test_build_cmd_passes_engine_env_and_info_says_login_optional():
    cmd = FakeEnv().build_cmd("hola", None, "", "", "edit", P)
    assert "exec env HOME=/home/u FAKE_LEVEL=edit /home/u/.local/bin/x " in cmd
    assert "FAKE_LEVEL" not in Fake().build_cmd("hola", None, "", "", "edit", P)
    assert FakeEnv().info()["login_optional"] is True and Fake().info()["login_optional"] is False
