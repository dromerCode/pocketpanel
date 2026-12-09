import subprocess

from app.modules.asistente import default_engines
from app.modules.asistente.checks import script


def values(**engines):
    e = default_engines()
    for k, v in engines.items():
        e[k].update(v)
    return {"engines": e}


def run(s, home):
    return subprocess.run(["bash", "-c", s], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(home)}).stdout


def fake(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho '{version}'\n")
    path.chmod(0o755)


def test_labels_for_enabled_engines_only():
    s, labels = script(values(agy={"enabled": True, "cwd": "/srv/demo"}))
    assert set(labels) == {"claude", "agy", "agy_cwd"}
    assert labels["agy"] == "Google (Antigravity) instalado y funcionando"
    s, labels = script(values(claude={"enabled": False}))
    assert set(labels) == {"engines"}
    assert "activa al menos un motor" in run(s, "/tmp")


def test_script_finds_the_binary_in_home(tmp_path):
    fake(tmp_path / ".local/bin/claude", "9.9 (Claude Code)")
    s, _ = script(values())
    assert "PPCHK|claude|1|error|" in run(s, tmp_path)


def test_script_fails_when_binary_is_missing(tmp_path):
    s, _ = script(values(claude={"bin": str(tmp_path / "no-esta")}))  # un claude del sistema no debe colarse
    out = run(s, tmp_path)
    assert "PPCHK|claude|0|error|no se encuentra claude" in out


def test_explicit_bin_and_cwd_are_quoted(tmp_path):
    b = tmp_path / "con espacios; echo hack" / "claude"
    fake(b, "1.0")
    d = tmp_path / "work dir"
    d.mkdir()
    s, _ = script(values(claude={"bin": str(b), "cwd": str(d)}))
    out = run(s, tmp_path)
    assert "PPCHK|claude|1|error|" in out and "PPCHK|claude_cwd|1|error|" in out
    s, _ = script(values(claude={"cwd": str(tmp_path / "nope")}))
    assert "PPCHK|claude_cwd|0|error|" in run(s, tmp_path)
