import json
import shlex
from pathlib import Path

import pytest

from app.modules.asistente.engines import ENGINES
from app.modules.asistente.engines.agy import Agy
from app.modules.asistente.engines.base import Paths

P = Paths(home="/home/u", cwd="/srv/demo", bin="/home/u/.local/bin/agy")
CID = "3c26a784-0650-4d45-8f1c-a07333516e1d"
FIX = Path(__file__).parent / "fixtures" / "asistente"


def argv(cmd):
    return shlex.split(cmd.split("exec env HOME=/home/u ", 1)[1].removesuffix(" </dev/null"))


def events(name):
    a = Agy()
    return [e for l in (FIX / name).read_text().splitlines() for e in a.parse(json.loads(l))]


def test_registered_and_info():
    assert ENGINES["agy"] is Agy
    i = Agy().info()
    assert i["efforts"] == [] and i["key"] is True and i["label"] == "Google (Antigravity)"


@pytest.mark.parametrize("level, flags", [("read", ["--mode", "plan"]), ("edit", ["--mode", "accept-edits"]),
                                          ("all", ["--dangerously-skip-permissions"])])
def test_each_level_sets_its_flag(level, flags):
    a = argv(Agy().build_cmd("hola", None, "", "", level, P))
    i = a.index(flags[0])
    assert a[i:i + len(flags)] == flags
    assert ("--dangerously-skip-permissions" in a) == (level == "all")
    assert ("--mode" in a) == (level != "all")


def test_text_model_effort_resume_and_key():
    nasty = "-x '\"; $(whoami)\nlínea"
    cmd = Agy().build_cmd(nasty, CID, "gemini-4-neon-high", "high", "read", P, secrets={"GEMINI_API_KEY": "sk-test-SECRETO-123"})
    assert cmd.startswith("IFS= read -r GEMINI_API_KEY; export GEMINI_API_KEY; ")
    a = argv(cmd)
    assert f"-p={nasty}" in a and "-p" not in a  # pegado a -p: agy no admite «--»
    assert a[a.index("--output-format") + 1] == "stream-json"
    assert a[a.index("--model") + 1] == "gemini-4-neon-high" and a[a.index("--conversation") + 1] == CID
    assert "--effort" not in a  # en agy el esfuerzo va en el modelo
    assert "sk-test-SECRETO-123" not in cmd


def test_parse_recorded_turn():
    evs = events("agy_read.jsonl")
    assert evs[0] == {"t": "session", "id": CID}
    tools = [e for e in evs if e["t"] == "tool"]
    assert [t["name"] for t in tools] == ["read_file", "write_file"]
    assert tools[0] == {"t": "tool", "id": "s2", "name": "read_file", "input": {"Path": "/srv/demo/nota.txt"}}
    res = [e for e in evs if e["t"] == "tool_result"]
    assert res[0] == {"t": "tool_result", "id": "s2", "output": "1 lines, 5 bytes", "error": False}
    assert "".join(e["d"] for e in evs if e["t"] == "text").startswith("He creado el plan")
    assert evs[-1] == {"t": "done", "cost": None, "error": None}


def test_parse_denied_actions_are_explained():
    evs = events("agy_denied.jsonl")
    assert any(e["t"] == "text" and "no ha podido usar: Bash" in e["d"] for e in evs)
    assert any(e["t"] == "text" and "no lo permite el nivel de permisos de este motor" in e["d"] for e in evs)
    assert any(e.get("note") for e in evs if e["t"] == "text" and "no ha podido usar" in e["d"])
    assert evs[-1]["t"] == "done" and evs[-1]["error"] is None


def test_parse_done_tool_without_active_and_failed_result():
    a = Agy()
    evs = a.parse({"event": "step_update", "step_update": {"step_index": 7, "state": "DONE", "step_type": "tool",
                                                            "tool_name": "list_dir", "tool_info": {"parameters": {"P": "/"}}}})
    assert [e["t"] for e in evs] == ["tool", "tool_result"]
    assert a.parse({"event": "result", "result": {"status": "ERROR", "response": ""}})[-1]["error"] == "ERROR"
    assert a.parse({"event": "nuevo"}) == [] and a.parse({}) == []


async def test_models_parses_agy_models_output():
    async def run(cmd, timeout=15, input=None):
        assert "models" in cmd and "HOME=/home/u" in cmd
        return "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\nraro\n"
    assert await Agy().models(run, P) == [{"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "efforts": []},
                                         {"id": "raro", "label": "raro", "efforts": []}]


def test_status_login_delete_resume():
    a = Agy()
    assert "antigravity-oauth-token" in a.status_script(P)
    assert a.login_cmd(P) == "cd /srv/demo && HOME=/home/u /home/u/.local/bin/agy"
    d = a.delete_script(P, CID)
    for part in (f"conversations/{CID}.db", f"conversations/{CID}.db-wal", f"brain/{CID}", f"implicit/{CID}.pb"):
        assert f"/home/u/.gemini/antigravity-cli/{part}" in d
    assert d.startswith("rm -rf ")
    assert a.resume_cmd(P, CID) == f"HOME=/home/u /home/u/.local/bin/agy --conversation {CID}"
    with pytest.raises(ValueError):
        a.delete_script(P, "../x")
