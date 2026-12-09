import pytest

from app.config import ConfigError, load_config
from app.modules.asistente import ENGINE_IDS, MODULE, from_claude, normalize

ENV = None


def load(tmp_path, text):
    p = tmp_path / "config.yml"
    p.write_text(text)
    return load_config(str(p), {"PANEL_DATA": str(tmp_path)})


def test_defaults_claude_on_rest_off_all_read(tmp_path):
    m = load(tmp_path, "modules:\n  asistente: {enabled: true}\n").mod("asistente")
    assert m["default_engine"] == "claude"
    assert m["engines"]["claude"]["enabled"] and m["engines"]["claude"]["model"] == "sonnet"
    assert not any(m["engines"][e]["enabled"] for e in ("agy", "opencode", "codex"))
    assert {e["level"] for e in m["engines"].values()} == {"read"}
    assert m["report"] == {"at": "09:00", "engine": "claude", "model": "", "effort": "",
                           "checks": ["containers", "disks", "backups", "updates"], "notes": ""}
    assert MODULE.title == "Asistente IA" and MODULE.icon == "✦"


def test_partial_engines_keep_defaults_of_the_rest(tmp_path):
    m = load(tmp_path, "modules:\n  asistente:\n    enabled: true\n    engines:\n"
                       "      agy: {enabled: true, level: edit}\n").mod("asistente")
    assert m["engines"]["agy"] == {"enabled": True, "bin": "", "home": "", "cwd": "", "level": "edit",
                                   "model": "", "effort": ""}
    assert m["engines"]["claude"]["enabled"]  # no lo ha tocado nadie: sigue como venía


@pytest.mark.parametrize("yml, msg", [
    ("engines: {claude: {level: yolo}}", "modules.asistente.engines.claude.level: tiene que ser uno de read, edit, all"),
    ("engines: {gpt9: {}}", "modules.asistente.engines.gpt9: motor desconocido"),
    ("engines: {codex: {enabled: true}}", "modules.asistente.engines.codex: aún no está disponible"),
    ("engines: {claude: {bin: 3}}", "modules.asistente.engines.claude.bin: tipo no válido"),
    ("engines: {claude: {color: red}}", "modules.asistente.engines.claude.color: opción desconocida"),
    ("engines: {claude: {model: 'a b'}}", "modules.asistente.engines.claude.model: no válido"),
    ("engines: {claude: {model: '-x'}}", "modules.asistente.engines.claude.model: no válido"),
    ("engines: {claude: {home: \"/a\\nb\"}}", "modules.asistente.engines.claude.home: no puede tener saltos de línea"),
    ("default_engine: gpt9", "modules.asistente.default_engine: motor desconocido"),
    ("report: {at: '25:00'}", "modules.asistente.report.at: hora no válida"),
    ("report: {checks: [containers, cafe]}", "modules.asistente.report.checks: cafe no se puede revisar"),
    ("report: {engine: gpt9}", "modules.asistente.report.engine: motor desconocido"),
    ("report: {color: red}", "modules.asistente.report.color: opción desconocida"),
])
def test_bad_values(tmp_path, yml, msg):
    with pytest.raises(ConfigError, match=msg.replace(".", r"\.")):
        load(tmp_path, f"modules:\n  asistente:\n    enabled: true\n    {yml}\n")


def test_report_can_be_off(tmp_path):
    assert load(tmp_path, "modules:\n  asistente: {enabled: true, report: {at: null}}\n").mod("asistente")["report"]["at"] is None


def test_from_claude_maps_old_values():
    new = from_claude({"enabled": True, "home": "/home/u", "cwd": "/srv", "bin": "/opt/claude",
                       "permission_mode": "auto", "report_at": None, "report_notes": "el disco viejo al 95% es normal",
                       "diagnosis": "mira todo"})
    assert new["enabled"] is True and new["default_engine"] == "claude" and new["diagnosis"] == "mira todo"
    c = new["engines"]["claude"]
    assert (c["enabled"], c["home"], c["cwd"], c["bin"], c["level"]) == (True, "/home/u", "/srv", "/opt/claude", "all")
    assert new["report"]["at"] is None and new["report"]["notes"] == "el disco viejo al 95% es normal"
    assert normalize(new) == new  # lo migrado ya es válido


@pytest.mark.parametrize("mode, level", [("", "read"), ("default", "read"), ("plan", "read"),
                                         ("acceptEdits", "edit"), ("dontAsk", "all"), ("bypassPermissions", "all")])
def test_from_claude_permission_levels(mode, level):
    assert from_claude({"permission_mode": mode})["engines"]["claude"]["level"] == level


def test_from_claude_defaults():
    new = from_claude({})
    assert new["enabled"] is False and new["report"]["at"] == "09:00" and "diagnosis" not in new
    assert set(new["engines"]) == set(ENGINE_IDS)
