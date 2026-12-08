from app.config import load_config

OLD = """# mi panel
name: casa
modules:
  backups: {enabled: true, source: /srv/appdata, dest: "bk@nas:/backups"}   # copias
  claude:                      # el de antes
    enabled: true
    home: /home/u
    permission_mode: auto
    report_at: null
    report_notes: "el disco viejo al 95% es normal"
  raid: {enabled: true}
"""


def test_old_claude_config_is_migrated_once(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text(OLD)
    c = load_config(str(p), {"PANEL_DATA": str(tmp_path)})
    m = c.mod("asistente")
    assert c.enabled("asistente") and m["engines"]["claude"]["level"] == "all"
    assert m["engines"]["claude"]["home"] == "/home/u" and m["report"]["at"] is None
    assert m["report"]["notes"] == "el disco viejo al 95% es normal"
    text = p.read_text()
    assert "claude:" not in text.split("engines:")[0] and "asistente:" in text
    assert "# mi panel" in text and "# copias" in text  # comentarios conservados
    assert text.index("backups:") < text.index("asistente:") < text.index("raid:")  # en su sitio
    assert (tmp_path / "config.yml.bak-asistente").read_text() == OLD
    again = p.read_text()
    load_config(str(p), {"PANEL_DATA": str(tmp_path)})
    assert p.read_text() == again  # no se vuelve a migrar


def test_both_present_drops_the_old_one(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("modules:\n  claude: {enabled: true}\n  asistente: {enabled: true, default_engine: agy, "
                 "engines: {agy: {enabled: true}}}\n")
    m = load_config(str(p), {"PANEL_DATA": str(tmp_path)}).mod("asistente")
    assert m["default_engine"] == "agy" and "claude" not in p.read_text()


def test_read_only_config_still_starts(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("modules:\n  claude: {enabled: true}\n")
    p.chmod(0o444)
    tmp_path.chmod(0o555)
    try:
        assert load_config(str(p), {"PANEL_DATA": str(tmp_path / "data")}).enabled("asistente")
    finally:
        tmp_path.chmod(0o755)
        p.chmod(0o644)


def test_single_file_mount_backs_up_into_data(tmp_path):
    # en Docker config.yml va montado suelto: el fichero se puede escribir pero su carpeta no
    cfg = tmp_path / "config"
    cfg.mkdir()
    p = cfg / "config.yml"
    p.write_text(OLD)
    data = tmp_path / "data"
    data.mkdir()
    cfg.chmod(0o555)
    try:
        load_config(str(p), {"PANEL_DATA": str(data)})
    finally:
        cfg.chmod(0o755)
    assert "asistente:" in p.read_text() and "\n  claude:" not in p.read_text()
    assert (data / "config.yml.bak-asistente").read_text() == OLD


def test_afternoon_report_time_survives_the_migration(tmp_path):
    # «21:30» sin comillas es un número en base 60 para PyYAML
    p = tmp_path / "config.yml"
    p.write_text('modules:\n  claude:\n    enabled: true\n    report_at: "21:30"\n')
    load_config(str(p), {"PANEL_DATA": str(tmp_path)})
    assert load_config(str(p), {"PANEL_DATA": str(tmp_path)}).mod("asistente")["report"]["at"] == "21:30"
