"""Motor Codex. Las salidas de fixtures/ son de verdad: codex-cli 0.177 contra un servidor que imita la API de
OpenAI (no hay cuenta con la que probarlo), con las rutas cambiadas por /srv/demo."""
import asyncio
import json
import shlex
import subprocess
from pathlib import Path

import pytest

from app.modules.asistente.engines import ENGINES
from app.modules.asistente.engines.base import Paths
from app.modules.asistente.engines.codex import Codex

P = Paths(home="/home/u", cwd="/srv/demo", bin="/home/u/.local/bin/codex")
SID = "01a2636c-856e-78e2-accf-86e56529eae4"
FIX = Path(__file__).parent / "fixtures" / "asistente"


def argv(cmd):
    return shlex.split(cmd.split("exec env HOME=/home/u ", 1)[1].removesuffix(" </dev/null"))


def events(name):
    c = Codex()
    return [e for l in (FIX / name).read_text().splitlines() for e in c.parse(json.loads(l))]


def test_registered_ready_and_info():
    from app.modules.asistente import READY
    assert ENGINES["codex"] is Codex and "codex" in READY
    i = Codex().info()
    assert i["label"] == "ChatGPT (Codex)" and i["key"] is True and i["login_site"] == "ChatGPT"
    assert i["device_code"] is True and "simulado" in i["note"]


@pytest.mark.parametrize("level,flag", [("read", "read-only"), ("edit", "workspace-write"),
                                        ("all", "danger-full-access")])
def test_each_level_sets_its_sandbox_and_never_asks(level, flag):
    a = argv(Codex().build_cmd("hola", None, "", "", level, P))
    assert a[:4] == [P.bin, "exec", "--json", "--skip-git-repo-check"]
    assert a[a.index("--sandbox") + 1] == flag
    assert 'approval_policy="never"' in a  # sin esto pediría permisos que exec rechaza solo
    assert "--dangerously-bypass-approvals-and-sandbox" not in a and "resume" not in a


def test_text_model_effort_and_resume():
    nasty = "-x '\"; $(whoami)\nlínea"
    a = argv(Codex().build_cmd(nasty, SID, "gpt-6.2-sol", "high", "read", P))
    assert a[-2:] == ["--", nasty]
    assert a[a.index("-m") + 1] == "gpt-6.2-sol"
    assert 'model_reasoning_effort="high"' in a
    # resume va detrás de las opciones de exec (las suyas no incluyen --sandbox) y antes del texto
    assert a[a.index("resume") + 1] == SID and a.index("--sandbox") < a.index("resume") < a.index("--")
    with pytest.raises(ValueError, match="sesión"):
        Codex().build_cmd("hola", "ses_d9f6814c8ffeT3pz1r9WvJVG1v", "", "", "read", P)


def test_cmd_survives_a_real_shell(tmp_path):
    b = tmp_path / "codex"
    b.write_text('#!/bin/sh\nfor x in "$@"; do printf "[%s]\\n" "$x"; done\n')
    b.chmod(0o755)
    p = Paths(home=str(tmp_path), cwd=str(tmp_path), bin=str(b))
    nasty = "a 'b' \"c\" $(echo no)"
    out = subprocess.run(["sh", "-c", Codex().build_cmd(nasty, None, "", "low", "read", p)],
                         capture_output=True, text=True).stdout.splitlines()
    assert out[0].startswith("PID:") and out[-1] == f"[{nasty}]"
    assert '[model_reasoning_effort="low"]' in out


def test_parse_commands_and_text():
    evs = events("codex_read.jsonl")
    assert evs[0] == {"t": "session", "id": "01a2636c-8ac7-7b00-bf6d-79797b0e80f0"}
    tool, res = evs[1], evs[2]
    assert tool == {"t": "tool", "id": "item_0", "name": "Bash",
                    "input": {"command": "ls; touch creado.txt; echo hecho"}}  # sin el «bash -lc '…'»
    assert res["t"] == "tool_result" and res["id"] == "item_0" and "Read-only file system" in res["output"]
    assert res["error"] is False
    assert evs[3:] == [{"t": "text", "d": "Hola, soy el falso."}, {"t": "done", "cost": None, "error": None}]


def test_parse_file_changes_and_separates_messages():
    evs = events("codex_edit.jsonl")
    names = [e.get("name") for e in evs if e["t"] == "tool"]
    assert names == ["Bash", "Editar"]
    edit = next(e for e in evs if e["t"] == "tool" and e["name"] == "Editar")
    assert edit["input"] == {"files": ["/srv/demo/hola.txt"]}
    out = next(e for e in evs if e["t"] == "tool_result" and e["id"] == edit["id"])
    assert out["output"] == "añadido /srv/demo/hola.txt" and out["error"] is False
    c = Codex()
    t1 = c.parse({"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "uno"}})
    t2 = c.parse({"type": "item.completed", "item": {"id": "b", "type": "agent_message", "text": "dos"}})
    assert t1 + t2 == [{"t": "text", "d": "uno"}, {"t": "text", "d": "\n\ndos"}]


def test_failed_command_and_tool_announced_once():
    c = Codex()
    it = {"id": "item_3", "type": "command_execution", "command": "false", "aggregated_output": "",
          "exit_code": None, "status": "in_progress"}
    assert [e["t"] for e in c.parse({"type": "item.started", "item": it})] == ["tool"]
    done = c.parse({"type": "item.completed", "item": {**it, "exit_code": 1, "status": "failed"}})
    assert done == [{"t": "tool_result", "id": "item_3", "output": "(código 1)", "error": True}]
    # Si no llegó el started (o es otra herramienta), se anuncia al terminar
    mcp = c.parse({"type": "item.completed", "item": {"id": "item_4", "type": "mcp_tool_call", "server": "docs",
                                                      "tool": "buscar", "arguments": {"q": "x"}, "status": "failed",
                                                      "error": {"message": "no va"}}})
    assert mcp[0] == {"t": "tool", "id": "item_4", "name": "docs.buscar", "input": {"q": "x"}}
    assert mcp[1]["error"] is True and mcp[1]["output"] == "no va"


def test_parse_failed_turn_ignores_retries():
    evs = events("codex_error.jsonl")
    assert [e["t"] for e in evs] == ["session", "done"]  # los «Reconnecting…» y avisos no son el final
    assert evs[-1]["error"].startswith("unexpected status 401")


def test_models_from_the_bundled_catalog():
    seen = []

    async def run(cmd, timeout=15):
        seen.append(cmd)
        return "WARNING: algo\n" + (FIX / "codex_models.json").read_text()

    ms = asyncio.run(Codex().models(run, P))
    assert "debug models" in seen[0] and "2>/dev/null" in seen[0]
    ids = [m["id"] for m in ms]
    assert ids[0] == "gpt-6.2-sol" and "gpt-daybreak-red-latest" not in ids and "codex-auto-review" not in ids
    assert ms[0]["label"] == "GPT-6.2-Sol" and ms[0]["efforts"][:3] == ["low", "medium", "high"]
    assert asyncio.run(Codex().models(lambda *a, **k: _ret("nada"), P)) == []


async def _ret(x):
    return x


def test_login_delete_resume():
    c = Codex()
    assert c.login_check(P) == "HOME=/home/u /home/u/.local/bin/codex login status"
    assert c.login_cmd(P) == "cd /srv/demo && HOME=/home/u /home/u/.local/bin/codex login --device-auth"
    assert c.delete_script(P, SID) == f"HOME=/home/u /home/u/.local/bin/codex delete --force {SID}"
    assert c.resume_cmd(P, SID) == f"HOME=/home/u /home/u/.local/bin/codex resume {SID}"
    with pytest.raises(ValueError):
        c.delete_script(P, "../x")
    text = ("1. Open this link in your browser and sign in to your account\n   https://auth.openai.com/codex/device\n\n"
            "2. Enter this one-time code (expires in 15 minutes)\n   V6JD-GF1DC\n")
    assert c.login_url.search(text).group(0) == "https://auth.openai.com/codex/device"
    assert c.login_device.search(text).group(0) == "V6JD-GF1DC"
