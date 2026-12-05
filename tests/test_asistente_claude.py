import json
import shlex
from pathlib import Path

import pytest

from app.modules.asistente.engines import ENGINES
from app.modules.asistente.engines.base import Paths
from app.modules.asistente.engines.claude import Claude

P = Paths(home="/home/u", cwd="/srv/demo", bin="/home/u/.local/bin/claude")
SID = "7f0c498a-d4fb-4620-87f7-16553d8453f6"
FIX = Path(__file__).parent / "fixtures" / "asistente"
c = Claude()


def argv(cmd):
    return shlex.split(cmd.split("exec env HOME=/home/u ", 1)[1].removesuffix(" </dev/null"))


def test_registered():
    assert ENGINES["claude"] is Claude and c.info()["efforts"] == ["low", "medium", "high", "xhigh", "max"]


@pytest.mark.parametrize("level, mode", [("read", "plan"), ("edit", "acceptEdits"), ("all", "bypassPermissions")])
def test_each_level_sets_its_permission_mode(level, mode):
    a = argv(c.build_cmd("hola", None, "", "", level, P))
    assert a[a.index("--permission-mode") + 1] == mode


def test_text_model_effort_and_resume():
    nasty = "-x '\"; rm -rf / $(whoami)\nsegunda línea"
    a = argv(c.build_cmd(nasty, SID, "opus", "high", "read", P))
    assert a[0] == P.bin and a[1] == "-p" and a[-2:] == ["--", nasty]  # «--»: un texto con «-» no es una opción
    assert a[a.index("--model") + 1] == "opus" and a[a.index("--effort") + 1] == "high"
    assert a[a.index("--resume") + 1] == SID
    assert {"--output-format", "stream-json", "--verbose", "--include-partial-messages"} <= set(a)
    a = argv(c.build_cmd("hola", None, "", "", "read", P))
    assert "--model" not in a and "--effort" not in a and "--resume" not in a


def test_parse_recorded_turn():
    evs = [e for l in (FIX / "claude_read.jsonl").read_text().splitlines() for e in c.parse(json.loads(l))]
    assert evs[0] == {"t": "session", "id": "2db108ae-f475-405e-ad3d-023365b0cb4b"}
    tool = next(e for e in evs if e["t"] == "tool")
    assert tool["name"] == "Read" and tool["input"]["file_path"].endswith("nota.txt")
    res = next(e for e in evs if e["t"] == "tool_result")
    assert res["id"] == tool["id"] and "hola" in res["output"] and res["error"] is False
    assert "hola" in "".join(e["d"] for e in evs if e["t"] == "text")
    assert evs[-1]["t"] == "done" and evs[-1]["error"] is None and evs[-1]["cost"] > 0


def test_parse_ignores_subagents_thinking_and_unknown():
    d = {"type": "stream_event", "parent_tool_use_id": "toolu_1",
         "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "x"}}}
    assert c.parse(d) == []
    d = {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta"}}}
    assert c.parse(d) == []
    assert c.parse({"type": "rate_limit_event"}) == [] and c.parse({}) == []


def test_parse_error_result_and_long_tool_output():
    assert c.parse({"type": "result", "is_error": True, "result": "boom"}) == [{"t": "done", "cost": None, "error": "boom"}]
    u = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "x" * 20000}]}}
    assert c.parse(u)[0]["output"].endswith("…")


async def test_models_are_aliases_with_efforts():
    ms = await c.models(None, P)
    assert [m["id"] for m in ms] == ["opus", "sonnet", "haiku"] and ms[0]["efforts"][-1] == "max"


def test_status_login_delete_resume():
    s = c.status_script(P)
    assert "auth status" in s and "loggedIn" in s and "--version" in s
    assert c.login_cmd(P) == "cd /srv/demo && HOME=/home/u /home/u/.local/bin/claude auth login"
    assert c.delete_script(P, SID) == f"rm -f /home/u/.claude/projects/-srv-demo/{SID}.jsonl"
    assert c.resume_cmd(P, SID) == f"HOME=/home/u /home/u/.local/bin/claude --resume {SID}"
    with pytest.raises(ValueError):
        c.delete_script(P, "../../etc/passwd")
