import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth
from app.config import load_config
from app.deps import Deps
from app.main import create_app
from app.modules import BASE, MODULES

ALL = """
connections:
  qbittorrent: {url: 'http://127.0.0.1:1'}
modules:
  asistente: {enabled: true}
  backups: {enabled: true, source: /srv/appdata, dest: "bk@nas:/backups"}
  raid: {enabled: true}
  jellyfin: {enabled: true}
  stocks: {enabled: true}
  files: {enabled: true}
  cobros: {enabled: true}
  servidores: {enabled: true}
  clientes: {enabled: true}
  dominios: {enabled: true}
  medios: {enabled: true}
"""
NONE = """
name: casa-ramon
modules:
  terminal: {enabled: false}
"""


class ReadyDeps(Deps):
    """Como si las dependencias de cada módulo ya estuvieran descargadas (en los tests vienen del venv)."""
    def ready(self, name):
        return True

    def activate(self, name):
        pass


def client(tmp_path, yml, deps=None):
    p = tmp_path / "config.yml"
    p.write_text(yml)
    cfg = load_config(str(p), {"PANEL_PIN_HASH": auth.hash_pin("1234"), "PANEL_SECRET": "s",
                               "PANEL_DATA": str(tmp_path / "data"), "PANEL_UPLOADS": str(tmp_path / "up"),
                               "PANEL_HOST_DIR": "/opt/pocketpanel"})
    c = TestClient(create_app(cfg, deps=deps or ReadyDeps(cfg.data_dir)))
    assert c.post("/api/login", json={"pin": "1234"}).status_code == 200
    return c


def test_me_lists_enabled_modules(tmp_path):
    c = client(tmp_path, ALL)
    assert c.get("/api/dominios").json()["connected"] is False
    me = c.get("/api/me").json()
    assert me["modules"] == MODULES
    assert me["backups"]["source"] == "/srv/appdata"
    assert me["asistente"]["diagnosis"]


def test_core_only(tmp_path):
    c = client(tmp_path, NONE)
    me = c.get("/api/me").json()
    assert me == {"name": "casa-ramon", "modules": [], "ui": list(BASE), "deps_pending": [],
                  "downloads": {"qbit": False, "arr": [], "web": None}}


@pytest.mark.parametrize("path", ["/api/raid", "/api/backup", "/api/report",
                                  "/api/jfa/users", "/api/claude/sessions", "/api/restore/snapshots", "/api/dominios"])
def test_disabled_routes_404(tmp_path, path):
    assert client(tmp_path, NONE).get(path).status_code == 404


@pytest.mark.parametrize("path", ["/ws/term?mode=shell", "/ws/claude"])
def test_disabled_ws_closed(tmp_path, path):
    c = client(tmp_path, NONE)
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(path) as ws:
            ws.receive_text()


def test_core_routes_without_modules(tmp_path):
    c = client(tmp_path, NONE)
    for path in ("/api/actions", "/api/updates", "/api/downloads", "/api/ntfy"):  # las partes fijas van siempre
        assert c.get(path).status_code == 200, path
    assert c.get("/api/push/key").status_code == 200
    assert c.get("/api/history").status_code == 200


def test_containers_without_pending_updates(tmp_path, monkeypatch):
    c = client(tmp_path, NONE)
    ctx = c.app.state.ctx

    async def containers():
        return [{"Id": "a", "Names": ["/web"], "State": "running", "Status": "Up", "Image": "nginx", "Ports": []}]

    async def stats(ids):
        return {}

    monkeypatch.setattr(ctx.docker, "containers", containers)
    monkeypatch.setattr(ctx.docker, "stats", stats)
    svc = c.get("/api/containers").json()[0]
    assert svc["name"] == "web" and svc["update"] is False


def test_static_always_revalidated(tmp_path):
    """Tras actualizar el panel el navegador no puede seguir con el JS viejo de su caché."""
    c = client(tmp_path, ALL)
    for path in ("/js/main.js", "/modules/terminal/vendor/xterm.js"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        assert c.get(path, headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_no_cdn_for_core_modules():
    """El terminal no puede depender de que el móvil llegue a una CDN (algunos no llegan)."""
    from pathlib import Path
    assert "https://" not in Path("app/modules/terminal/web/index.js").read_text()
