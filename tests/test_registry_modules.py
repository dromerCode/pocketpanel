"""El sistema de módulos: cada carpeta de app/modules es un módulo completo y se carga solo si está activo."""
import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import ConfigError, load_config
from app.module import Module, field
from app.modules import BASE, MODULES, REGISTRY, load_order, web_dir
from tests.test_modules import ALL, NONE, client

MODS = Path(__file__).parent.parent / "app" / "modules"


@pytest.mark.parametrize("name", MODULES)
def test_every_module_folder_is_complete(name):
    m = REGISTRY[name]
    assert m.name == name and m.title and m.icon and m.desc
    assert callable(importlib.import_module(f"app.modules.{name}.api").setup)
    assert web_dir(name) == MODS / name / "web"


@pytest.mark.parametrize("name", BASE)
def test_every_base_part_is_complete(name):
    m = BASE[name]
    assert m.title and m.icon and m.desc and not m.fields  # sus opciones van en General y sus cuentas en Conexiones
    assert callable(importlib.import_module(f"app.base.{name}.api").setup)
    assert web_dir(name) == MODS.parent / "base" / name / "web"


def test_every_widget_has_icon_and_one_line():
    """Lo que se enseña al añadirlo a Estado."""
    for d in (MODS, MODS.parent / "base"):
        for f in d.glob("*/web/index.js"):
            js = f.read_text()
            if "cards: [" in js:
                m = re.search(r'html: "card\.html", icon: "([^"]+)", desc: "([^"]{5,70})"', js)
                assert m, f
    html = (MODS.parent.parent / "web" / "index.html").read_text()
    assert len(re.findall(r'class="w" data-w="', html)) == len(re.findall(r'data-icon="[^"]+" data-desc="[^"]{5,70}"', html)) > 5


@pytest.mark.parametrize("name", MODULES)
def test_form_helpers_include_the_defaults(name):
    """Lo que se ofrece para elegir es del tipo de la opción y trae marcado lo que viene de serie."""
    for f in REGISTRY[name].fields:
        if "options" in f:
            valores = [v for v, _ in f["options"]]
            assert f["type"] in ("int", "list"), f["key"]
            assert set(f["default"] if f["type"] == "list" else [f["default"]]) <= set(valores), f["key"]


def test_every_folder_is_registered():
    folders = {p.name for p in MODS.iterdir() if (p / "__init__.py").is_file()}
    assert folders == set(MODULES)


def test_manifests_dont_import_module_code():
    # La tienda lee todos los manifiestos; el código de un módulo (api.py y lo suyo) solo se importa si está activo.
    # conexiones.py es parte del manifiesto
    out = subprocess.run([sys.executable, "-c", "import sys, app.modules; print(sorted(k for k in sys.modules "
                          "if k.startswith('app.modules.') and k.count('.') > 2 and not k.endswith('.conexiones')))"],
                         cwd=MODS.parent.parent, capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_load_order_follows_after():
    order = load_order()
    assert order.index("backups") < order.index("updates")
    assert sorted(order) == sorted([*BASE, *MODULES]) and not set(BASE) & set(MODULES)


def test_defaults_come_from_fields():
    m = Module(icon="x", title="t", desc="d", fields=[
        field("a", "A"), field("n", "N", "int", default=3), field("l", "L", "list"), field("k", "K", "secret"),
        field("on", "On", "bool")])
    assert m.defaults() == {"enabled": False, "a": "", "n": 3, "l": [], "on": False}
    assert m.secret_keys() == {"k"}
    with pytest.raises(ValueError):
        field("x", "X", "fecha")


@pytest.mark.parametrize("yml, err", [
    ("modules: {backups: {enabled: true, dest: 'a@b:/c'}}", "modules.backups.source: obligatorio"),
    ("modules: {asistente: {enabled: true, engines: {claude: {level: yolo}}}}",
     "modules.asistente.engines.claude.level: tiene que ser uno de"),
    ("modules: {stocks: {enabled: true, alert_every: 'cinco'}}", "modules.stocks.alert_every: tipo no válido"),
    ("updates_at: '25:00'", "updates_at: hora no válida"),
    ("connections: {sonar: {url: x}}", "connections.sonar: conexión desconocida"),
    ("connections: {sonarr: {key: x}}", "connections.sonarr.key: opción desconocida"),
    ("connections: {sonarr: {url: 5}}", "connections.sonarr.url: tiene que ser un texto"),
    ("modules: {raid: {enabled: true, disco: /dev/md0}}", "modules.raid.disco: opción desconocida"),
])
def test_validation_comes_from_manifest(tmp_path, yml, err):
    p = tmp_path / "config.yml"
    p.write_text(yml)
    with pytest.raises(ConfigError, match=err):
        load_config(str(p), {"PANEL_DATA": str(tmp_path)})


def test_nullable_time(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("modules: {asistente: {enabled: true, report: {at: null}}}")
    assert load_config(str(p), {"PANEL_DATA": str(tmp_path)}).mod("asistente")["report"]["at"] is None


def test_web_served_only_for_enabled_modules(tmp_path):
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    on = client(tmp_path / "on", ALL)
    assert on.get("/modules/raid/index.js").status_code == 200
    assert on.get("/modules/raid/card.html").status_code == 200
    assert "ui" in on.get("/api/me").json() and "raid" in on.get("/api/me").json()["ui"]
    off = client(tmp_path / "off", NONE)
    assert off.get("/modules/raid/index.js").status_code == 404
    assert off.get("/modules/terminal/index.js").status_code == 404


def test_core_page_has_no_module_markup():
    # Lo de cada módulo vive en su carpeta: index.html no sabe nada de ellos
    html = (Path(__file__).parent.parent / "web" / "index.html").read_text()
    for gone in ("view-terminal", "view-claude", "view-users", "view-downloads", 'id="raid"', 'id="backup"',
                 "xterm", "marked", "dompurify", "data-module="):
        assert gone not in html, gone


def test_module_options_are_validated_by_the_module(tmp_path, monkeypatch):
    from app import config

    def val(m):
        if m["opts"].get("n", 1) < 0:
            raise ValueError("opts.n: no puede ser negativo")
        return {**m, "opts": {"n": 1, **m["opts"]}}

    mod = Module(icon="x", title="X", desc="d", options={"opts": {"n": 1}}, validate=val, name="xx")
    assert mod.defaults() == {"enabled": False, "opts": {"n": 1}}
    monkeypatch.setitem(config.REGISTRY, "xx", mod)
    monkeypatch.setitem(config.MODULE_DEFAULTS, "xx", mod.defaults())
    p = tmp_path / "c.yml"
    env = {"PANEL_DATA": str(tmp_path)}
    p.write_text("modules: {xx: {enabled: true, opts: {}}}")
    assert load_config(str(p), env).mod("xx")["opts"] == {"n": 1}
    p.write_text("modules: {xx: {enabled: true, opts: {n: -1}}}")
    with pytest.raises(ConfigError, match=r"modules\.xx\.opts\.n: no puede ser negativo"):
        load_config(str(p), env)
    p.write_text("modules: {xx: {enabled: true, opts: [1]}}")
    with pytest.raises(ConfigError, match=r"modules\.xx\.opts: tipo no válido"):
        load_config(str(p), env)
    p.write_text("modules: {xx: {enabled: false, opts: {n: -1}}}")  # apagado: no se valida
    assert not load_config(str(p), env).enabled("xx")
