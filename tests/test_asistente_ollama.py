import json
import subprocess

import pytest

from app.modules.asistente import ollama

TAGS = json.dumps({"models": [{"name": "qwen3:8b", "model": "qwen3:8b"}, {"name": "llama3.2:latest"}]})


def test_clean_url():
    assert ollama.clean_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert ollama.clean_url(" https://ia.lan ") == "https://ia.lan"
    for bad in ("", "ftp://x", "http://x/api", "http://x:1; rm -rf /", "http://$(id)"):
        with pytest.raises(ValueError):
            ollama.clean_url(bad)


def test_parse_tags():
    assert ollama.parse_tags(TAGS) == ["qwen3:8b", "llama3.2:latest"]
    assert ollama.parse_tags(json.dumps({"models": []})) == []
    for out in ("", "__NO_OLLAMA__", "<html>nginx</html>", "{\"otra\": 1}", json.dumps({"models": [{"x": 1}, "y"]})):
        assert ollama.parse_tags(out) is None or ollama.parse_tags(out) == []
    assert ollama.parse_tags("<html>") is None


def test_merge_new_file_existing_and_comments():
    text, added = ollama.merge("", "http://127.0.0.1:11434", ["qwen3:8b"])
    c = json.loads(text)
    assert c["provider"]["ollama"]["options"]["baseURL"] == "http://127.0.0.1:11434/v1"
    assert c["provider"]["ollama"]["npm"] == "@ai-sdk/openai-compatible" and added == ["qwen3:8b"]
    assert c["provider"]["ollama"]["models"] == {"qwen3:8b": {"name": "qwen3:8b"}}
    mine = json.dumps({"model": "opencode/big-pickle", "provider": {"local": {"x": 1}, "ollama": {
        "npm": "@ai-sdk/openai-compatible", "options": {"baseURL": "http://viejo:11434/v1"},
        "models": {"qwen3:8b": {"name": "Mi Qwen", "limit": {"context": 8192}}}}}})
    text, added = ollama.merge(mine, "http://127.0.0.1:11434", ["qwen3:8b", "llama3.2:latest"])
    c = json.loads(text)
    assert c["model"] == "opencode/big-pickle" and c["provider"]["local"] == {"x": 1}  # lo demás, intacto
    assert c["provider"]["ollama"]["models"]["qwen3:8b"] == {"name": "Mi Qwen", "limit": {"context": 8192}}
    assert added == ["llama3.2:latest"] and c["provider"]["ollama"]["options"]["baseURL"] == "http://127.0.0.1:11434/v1"
    with pytest.raises(ValueError, match="a mano"):
        ollama.merge('{\n  // comentario\n  "model": "x"\n}', "http://127.0.0.1:11434", ["qwen3:8b"])
    with pytest.raises(ValueError, match="a mano"):
        ollama.merge("[1, 2]", "http://127.0.0.1:11434", ["qwen3:8b"])
    with pytest.raises(ValueError):
        ollama.merge("", "http://127.0.0.1:11434", ["-mal"])


def test_present_and_snippet():
    assert ollama.present(json.dumps({"provider": {"ollama": {"models": {"a": {}, "b": {}}}}})) == ["a", "b"]
    assert ollama.present("// no es json") == [] and ollama.present("") == []
    s = json.loads(ollama.snippet("http://127.0.0.1:11434", ["a"]))
    assert s == {"provider": {"ollama": {"npm": "@ai-sdk/openai-compatible", "name": "Ollama (local)",
                                         "options": {"baseURL": "http://127.0.0.1:11434/v1"}, "models": {"a": {"name": "a"}}}}}


def sh(script, input=None):
    return subprocess.run(["sh", "-c", script], input=input, capture_output=True, text=True)


def test_read_and_write_scripts_in_a_real_shell(tmp_path):
    home = tmp_path / "h"
    out = sh(ollama.read_script(str(home))).stdout
    path, text = ollama.parse_read(out)
    assert path == f"{home}/.config/opencode/opencode.json" and text == ""
    r = sh(ollama.write_script(path), input='{"a": 1}\n')
    assert r.returncode == 0 and json.loads((home / ".config/opencode/opencode.json").read_text()) == {"a": 1}
    assert not (home / ".config/opencode/opencode.json.bak-pocketpanel").exists()  # no había nada que copiar
    sh(ollama.write_script(path), input='{"a": 2}\n')
    assert json.loads((home / ".config/opencode/opencode.json.bak-pocketpanel").read_text()) == {"a": 1}
    # .jsonc si es lo único que hay
    home2 = tmp_path / "h2"
    (home2 / ".config/opencode").mkdir(parents=True)
    (home2 / ".config/opencode/opencode.jsonc").write_text("// hola\n{}\n")
    assert ollama.parse_read(sh(ollama.read_script(str(home2))).stdout) == (
        f"{home2}/.config/opencode/opencode.jsonc", "// hola\n{}\n")


def test_write_follows_a_symlink(tmp_path):
    real = tmp_path / "dotfiles" / "opencode.json"
    real.parent.mkdir()
    real.write_text("{}\n")
    cfg = tmp_path / "h/.config/opencode"
    cfg.mkdir(parents=True)
    (cfg / "opencode.json").symlink_to(real)
    assert sh(ollama.write_script(str(cfg / "opencode.json")), input='{"b": 1}\n').returncode == 0
    assert (cfg / "opencode.json").is_symlink() and json.loads(real.read_text()) == {"b": 1}


def test_tags_script_reports_when_nothing_answers():
    out = sh(ollama.tags_script("http://127.0.0.1:9")).stdout  # puerto 9: nadie
    assert ollama.parse_tags(out) is None


def test_tags_script_tries_wget_once_and_only_without_curl():
    s = ollama.tags_script("http://10.255.255.1:11434")
    assert "command -v curl" in s and "-t 1" in s


def test_write_keeps_the_file_mode(tmp_path):
    f = tmp_path / "opencode.json"
    f.write_text("{}\n")
    f.chmod(0o600)
    assert sh(ollama.write_script(str(f)), input='{"a": 1}\n').returncode == 0
    assert (f.stat().st_mode & 0o777) == 0o600 and json.loads(f.read_text()) == {"a": 1}


def test_merge_odd_shapes_ask_to_do_it_by_hand():
    for odd in ({"provider": {"ollama": {"options": "x"}}}, {"provider": {"ollama": {"models": []}}},
                {"provider": {"ollama": {"models": {"a": 1}, "options": []}}}):
        with pytest.raises(ValueError, match="a mano"):
            ollama.merge(json.dumps(odd), "http://127.0.0.1:11434", ["qwen3:8b"])


def test_backup_keeps_the_first_original(tmp_path):
    f = tmp_path / "opencode.json"
    f.write_text('{"original": 1}\n')
    sh(ollama.write_script(str(f)), input='{"v": 2}\n')
    sh(ollama.write_script(str(f)), input='{"v": 3}\n')
    assert json.loads((tmp_path / "opencode.json.bak-pocketpanel").read_text()) == {"original": 1}
    assert json.loads(f.read_text()) == {"v": 3}
