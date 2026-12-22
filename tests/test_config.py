import pytest

from app.config import ConfigError, load_config


def cfg(tmp_path, text: str, env: dict | None = None):
    p = tmp_path / "config.yml"
    p.write_text(text)
    return load_config(str(p), env or {})


def test_missing_file_gives_defaults(tmp_path):
    c = load_config(str(tmp_path / "nope.yml"), {})
    assert c.name == "servidor"
    assert c.timezone == "Europe/Madrid"
    assert [m for m in c.modules] == ["terminal"]
    assert c.enabled("terminal") and not c.enabled("raid")


def test_enabling_module_merges_defaults(tmp_path):
    c = cfg(tmp_path, "modules:\n  raid: {enabled: true}\n")
    assert c.enabled("raid")
    assert c.mod("raid")["device"] == "/dev/md0"
    assert c.mod("raid")["ssh"] == ""


def test_disabling_default_module(tmp_path):
    c = cfg(tmp_path, "modules:\n  terminal: {enabled: false}\n")
    assert not c.enabled("terminal")
    assert "terminal" not in c.modules


def test_unknown_module(tmp_path):
    with pytest.raises(ConfigError, match="modules.foo"):
        cfg(tmp_path, "modules:\n  foo: {enabled: true}\n")


def test_retired_module_is_ignored(tmp_path):
    # tailscale fue un módulo hasta que pasó a ser un widget fijo: un config.yml viejo tiene que seguir arrancando
    c = cfg(tmp_path, "modules:\n  tailscale: {enabled: true}\n")
    assert "tailscale" not in c.modules


def test_enabled_must_be_bool(tmp_path):
    with pytest.raises(ConfigError, match="modules.raid.enabled"):
        cfg(tmp_path, "modules:\n  raid: {enabled: 'yes'}\n")


def test_backups_need_dest(tmp_path):
    with pytest.raises(ConfigError, match="modules.backups.dest"):
        cfg(tmp_path, "modules:\n  backups: {enabled: true, source: /srv/appdata}\n")


def test_bad_time(tmp_path):
    with pytest.raises(ConfigError, match="updates_at"):
        cfg(tmp_path, "updates_at: '25:00'\n")
    assert cfg(tmp_path, "updates_at: null\n").updates_at is None and cfg(tmp_path, "name: x\n").updates_at == "05:30"


def test_report_at_can_be_null(tmp_path):
    c = cfg(tmp_path, "modules:\n  asistente: {enabled: true, report: {at: null}}\n")
    assert c.mod("asistente")["report"]["at"] is None


def test_unknown_module_key(tmp_path):
    with pytest.raises(ConfigError, match="modules.raid.devic"):
        cfg(tmp_path, "modules:\n  raid: {enabled: true, devic: /dev/md1}\n")


def test_top_level_types(tmp_path):
    with pytest.raises(ConfigError, match="disks"):
        cfg(tmp_path, "disks: /mnt\n")


def test_invalid_yaml(tmp_path):
    with pytest.raises(ConfigError, match="config.yml"):
        cfg(tmp_path, "name: [\n")


def test_env_values(tmp_path):
    c = cfg(tmp_path, "name: casa\n", {"PANEL_HOST_USER": "ramon", "PANEL_SSH_PORT": "2222",
                                       "PANEL_HOST_DIR": "/opt/pocketpanel", "CLAUDE_HOME": "/home/ramon"})
    assert c.name == "casa"
    assert c.ssh_user == "ramon" and c.ssh_port == 2222
    assert c.host_dir == "/opt/pocketpanel"
    assert c.claude_home == "/home/ramon" and c.claude_cwd == "/home/ramon"


def test_host_env_strings(tmp_path):
    c = cfg(tmp_path, "host_env: {DOCKER_CONFIG: /tmp/d}\n")
    assert c.host_env == {"DOCKER_CONFIG": "/tmp/d"}


def test_example_config_valid_with_every_module_enabled(tmp_path):
    from pathlib import Path

    import yaml
    raw = yaml.safe_load((Path(__file__).parent.parent / "config.example.yml").read_text())
    for m in raw["modules"].values():
        m["enabled"] = True
    p = tmp_path / "c.yml"
    p.write_text(yaml.safe_dump(raw))
    c = load_config(str(p), {})
    from app.modules import MODULES
    assert list(c.modules) == MODULES


def test_asistente_level_validated(tmp_path):
    c = cfg(tmp_path, "modules:\n  asistente: {enabled: true, engines: {claude: {level: all}}}\n")
    assert c.mod("asistente")["engines"]["claude"]["level"] == "all"
    with pytest.raises(ConfigError, match="modules.asistente.engines.claude.level: tiene que ser uno de"):
        cfg(tmp_path, "modules:\n  asistente: {enabled: true, engines: {claude: {level: yolo}}}\n")


@pytest.mark.parametrize("enabled", [True, False])
def test_retired_sites_module_is_kept_as_legacy(tmp_path, enabled):
    env = {"PANEL_DATA": str(tmp_path)}
    config = cfg(tmp_path, f"modules:\n  sites:\n    enabled: {enabled}\n    urls: [https://a.example.com]\n", env)
    assert "sites" not in config.modules
    assert config.legacy_sites == {"enabled": enabled, "urls": ["https://a.example.com"]}
    assert cfg(tmp_path, "modules: {}\n", env).legacy_sites is None
