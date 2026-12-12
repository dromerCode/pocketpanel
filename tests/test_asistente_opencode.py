import json
import shlex
import subprocess
from pathlib import Path

import pytest

from app.modules.asistente.engines import ENGINES
from app.modules.asistente.engines.base import Paths
from app.modules.asistente.engines.opencode import OpenCode

P = Paths(home="/home/u", cwd="/srv/demo", bin="/home/u/.opencode/bin/opencode")
SID = "ses_d9f6814c8ffeT3pz1r9WvJVG1v"
FIX = Path(__file__).parent / "fixtures" / "asistente"


def split(cmd):
    """(variables, argv) de lo que va tras «exec env HOME=/home/u»."""
    toks = shlex.split(cmd.split("exec env HOME=/home/u ", 1)[1].removesuffix(" </dev/null"))
    env = {}
    while toks and "=" in toks[0] and not toks[0].startswith("/"):
        k, _, v = toks.pop(0).partition("=")
        env[k] = v
    return env, toks


def events(name):
    o = OpenCode()
    return [e for l in (FIX / name).read_text().splitlines() for e in o.parse(json.loads(l))]


def test_registered_ready_and_info():
    from app.modules.asistente import READY
    assert ENGINES["opencode"] is OpenCode and "opencode" in READY
    i = OpenCode().info()
    assert i["label"] == "OpenCode" and i["efforts"] == [] and i["key"] is False and i["login_optional"] is True


def test_read_level_denies_everything_but_reading():
    env, a = split(OpenCode().build_cmd("hola", None, "", "", "read", P))
    perm = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]
    assert list(perm)[0] == "*" and perm["*"] == "deny"  # lo primero: lo de detrás gana
    assert perm["read"]["*"] == "allow" and perm["read"]["*.env"] == "deny"
    assert perm["external_directory"] == "allow" and "edit" not in perm and "shell" not in perm
    assert a[:2] == [P.bin, "run"] and "--auto" not in a
    assert a[a.index("--agent") + 1] == "build" and "--standalone" in a
    assert a[a.index("--format") + 1] == "json"


def test_edit_level_adds_edit_only_and_all_level_is_auto_without_injected_config():
    env, a = split(OpenCode().build_cmd("hola", None, "", "", "edit", P))
    perm = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]
    assert perm["edit"]["*"] == "allow" and perm["*"] == "deny" and "shell" not in perm and "--auto" not in a
    env, a = split(OpenCode().build_cmd("hola", None, "", "", "all", P))
    assert env == {} and "--auto" in a


def test_text_model_and_session():
    nasty = "-x '\"; $(whoami)\nlínea"
    env, a = split(OpenCode().build_cmd(nasty, SID, "ollama/qwen3:8b", "high", "read", P))
    assert a[-2:] == ["--", nasty]  # tras «--»: un mensaje que empiece por «-» no se toma por una opción
    assert a[a.index("-m") + 1] == "ollama/qwen3:8b" and a[a.index("--session") + 1] == SID
    assert "high" not in a  # sin esfuerzo en OpenCode
    with pytest.raises(ValueError, match="sesión"):
        OpenCode().build_cmd("hola", "7f0c498a-d4fb-4620-87f7-16553d8453f6", "", "", "read", P)


def test_cmd_survives_a_real_shell(tmp_path):
    """La orden entera por sh: el binario falso imprime su entorno y sus argumentos."""
    b = tmp_path / "opencode"
    b.write_text('#!/bin/sh\nprintf "%s\\n" "$OPENCODE_CONFIG_CONTENT"\nfor x in "$@"; do printf "[%s]\\n" "$x"; done\n')
    b.chmod(0o755)
    p = Paths(home=str(tmp_path), cwd=str(tmp_path), bin=str(b))
    nasty = "a 'b' \"c\" $(echo no)"
    out = subprocess.run(["sh", "-c", OpenCode().build_cmd(nasty, None, "", "", "read", p)],
                         capture_output=True, text=True).stdout.splitlines()
    assert out[0].startswith("PID:")
    assert json.loads(out[1])["permission"]["*"] == "deny"
    assert out[-1] == f"[{nasty}]"


def test_parse_recorded_turn():
    evs = events("opencode_read.jsonl")
    assert evs[0] == {"t": "session", "id": SID} and sum(e["t"] == "session" for e in evs) == 1
    assert [e["d"] for e in evs if e["t"] == "text"] == ["Miro la carpeta:", "\n\nLa carpeta tiene a.txt y nota.txt."]
    assert [e for e in evs if e["t"] == "tool"][0] == {"t": "tool", "id": "call_d2465c54", "name": "read",
                                                     "input": {"path": "/srv/demo"}}
    res = [e for e in evs if e["t"] == "tool_result"]
    assert res[0]["error"] is False and res[0]["output"].startswith("Read directory /srv/demo")
    assert res[1] == {"t": "tool_result", "id": "call_e11", "output": "Permission denied: external_directory",
                      "error": True}
    assert evs[-1] == {"t": "done", "cost": pytest.approx(0.0015), "error": None}
    assert [e["t"] for e in evs].count("done") == 1


def test_parse_error_is_a_done_with_error_so_it_shows_once():
    evs = events("opencode_error.jsonl")
    assert evs == [{"t": "session", "id": "ses_d9f64ffbfffeNZLD4WiJ7wHofB"},
                   {"t": "done", "cost": None, "error": "Model unavailable: opencode/noexiste"}]


def test_parse_ignores_unknown_and_bad_session_and_free_cost_is_none():
    o = OpenCode()
    assert o.parse({"type": "nuevo"}) == [] and o.parse({}) == []
    assert o.parse({"type": "text", "sessionID": "x; rm -rf /", "part": {"text": ""}}) == []
    assert o.parse({"type": "step_finish", "part": {"reason": "stop", "cost": 0}}) == [{"t": "done", "cost": None, "error": None}]


@pytest.mark.asyncio
async def test_models_status_login_delete_resume():
    seen = []

    async def run(cmd, timeout=15, input=None):
        seen.append(cmd)
        return "opencode/big-pickle\nollama/qwen3:8b\nWARN algo raro\n\n"

    ms = await OpenCode().models(run, P)
    assert ms == [{"id": "opencode/big-pickle", "label": "opencode/big-pickle", "efforts": []},
                  {"id": "ollama/qwen3:8b", "label": "ollama/qwen3:8b", "efforts": []}]
    assert "models --standalone" in seen[0] and "HOME=/home/u" in seen[0]
    o = OpenCode()
    assert o.login_check(P) == "true"
    assert o.login_cmd(P) == "cd /srv/demo && HOME=/home/u /home/u/.opencode/bin/opencode auth login"
    assert o.delete_script(P, SID) == f"cd /srv/demo && HOME=/home/u /home/u/.opencode/bin/opencode session delete --standalone {SID}"
    assert o.resume_cmd(P, SID) == f"HOME=/home/u /home/u/.opencode/bin/opencode --session {SID}"
    with pytest.raises(ValueError):
        o.delete_script(P, "ses_x; rm -rf ~")


def test_agent_level_permissions_cannot_undo_the_level():
    """OpenCode pone los permisos del agente detrás de los globales: se inyectan también en el agente build."""
    for level in ("read", "edit"):
        cfg = json.loads(OpenCode().env(level)["OPENCODE_CONFIG_CONTENT"])
        assert cfg["agent"]["build"]["permission"] == cfg["permission"]


def test_edit_level_only_writes_inside_the_working_folder():
    env, _ = split(OpenCode().build_cmd("hola", None, "", "", "edit", P))
    edit = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]["edit"]
    assert edit == {"*": "allow", "../*": "deny", "/*": "deny", ".*": "deny", "*/.*": "deny"}
    assert list(edit)[0] == "*"  # lo de detrás gana: fuera de la carpeta, denegado


def test_no_web_requests_below_all_level():
    """Con lo que puede leer, una petición web podría sacar datos (inyección de prompt en un fichero)."""
    assert "webfetch" not in OpenCode.READ and "webfetch" not in OpenCode.EDIT
