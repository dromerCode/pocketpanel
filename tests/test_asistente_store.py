import json
import os

import pytest

from app.modules.asistente.store import ChatStore, title_from


def test_title_from():
    assert title_from("  \nHola qué tal\nmás") == "Hola qué tal"
    assert title_from("x" * 100) == "x" * 60
    assert title_from("mira esto\n\n[Archivos adjuntos:\n- /a/b.png]") == "mira esto"
    assert title_from("\n\n[Archivos adjuntos:\n- /a/b.png]") == "Archivos"


def test_create_append_save_and_read_back(tmp_path):
    st = ChatStore(str(tmp_path / "chats"))
    rec = st.create("agy", "gemini-4-neon-high", "", "read", title="Hola")
    assert rec["engine"] == "agy" and rec["session"] is None and rec["kind"] == "chat" and rec["messages"] == []
    for ev in [{"t": "user", "d": "hola"}, {"t": "session", "id": "x"}, {"t": "text", "d": "bue"},
               {"t": "text", "d": "nas"}, {"t": "tool", "id": "1", "name": "ls", "input": {}},
               {"t": "tool_result", "id": "1", "output": "a", "error": False}, {"t": "text", "d": "fin"},
               {"t": "done", "error": None, "cost": 1}, {"t": "done", "error": "boom", "cost": None},
               {"t": "idle"}, {"t": "stopped"}]:
        st.append(rec, ev)
    st.save(rec)
    got = st.get(rec["id"])
    assert [m["t"] for m in got["messages"]] == ["user", "text", "tool", "tool_result", "text", "done", "stopped"]
    assert got["messages"][1] == {"t": "text", "d": "buenas"} and got["messages"][5] == {"t": "done", "error": "boom"}
    assert not [p for p in os.listdir(tmp_path / "chats") if not p.endswith(".json")]  # sin temporales


def test_list_sorted_without_messages(tmp_path):
    st = ChatStore(str(tmp_path))
    a = st.create("claude", "sonnet", "", "read", title="a")
    b = st.create("claude", "sonnet", "", "read", title="b")
    a["updated"] = 1
    st._write(a)  # más vieja a propósito
    assert [c["title"] for c in st.list()] == ["b", "a"] and "messages" not in st.list()[0]
    (tmp_path / "roto.json").write_text("{")
    assert len(st.list()) == 2  # un fichero roto no tumba la lista


def test_rename_delete_and_bad_ids(tmp_path):
    st = ChatStore(str(tmp_path))
    rec = st.create("claude", "", "", "read")
    assert st.rename(rec["id"], "  Nuevo título  ")["title"] == "Nuevo título"
    assert st.rename(rec["id"], "x" * 200)["title"] == "x" * 80
    assert st.get("../../etc/passwd") is None and st.rename("nope", "x") is None
    assert st.delete(rec["id"]) is True and st.get(rec["id"]) is None and st.delete(rec["id"]) is False
    assert json.loads(json.dumps(st.list())) == []


def test_write_failure_leaves_no_tmp(tmp_path):
    s = ChatStore(str(tmp_path))
    rec = s.create("claude", "", "", "read")
    rec["messages"].append({"t": "user", "d": {1, 2}})  # un set no se serializa
    with pytest.raises(TypeError):
        s.save(rec)
    assert list(tmp_path.glob(".tmp-*")) == []
    assert s.get(rec["id"])["messages"] == []
