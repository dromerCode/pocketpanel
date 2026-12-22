"""Conexiones (app/connections.py), las partes fijas del panel (app/base) y el paso desde cuando eran módulos."""
import json
import stat

import httpx
import pytest
import yaml

from app.config import load_config
from app.connections import CONNECTIONS, ConnectionFailed
from app.layout import load_layout
from app.npm import NPMError
from app.secrets import load_secrets, save_secrets
from tests.test_module_api import make

OLD = """name: casa  # mi servidor
modules:
  terminal: {enabled: true}
  # botones
  actions: {enabled: false}
  updates:
    enabled: true
    check_at: "21:30"
  ntfy: {enabled: true, server: 'https://ntfy.example', notify: true}
  downloads:  # descargas
    enabled: true
    qbittorrent_url: http://127.0.0.1:8080
    sonarr_url: ""
    radarr_url: http://127.0.0.1:7878
    notify_finished: false
"""


def load(tmp_path, text=None):
    p = tmp_path / "config.yml"
    if text is not None:
        p.write_text(text)
    return load_config(str(p), {"PANEL_DATA": str(tmp_path / "data")})


def hidden(tmp_path) -> dict:
    return {w["id"]: w["hidden"] for w in load_layout(str(tmp_path / "data"))["widgets"]}


def test_a_half_written_connection_keeps_the_old_address(tmp_path):
    cfg = load(tmp_path, OLD + "connections:\n  qbittorrent: {web: 'http://qb.example'}\n")
    assert cfg.conn("qbittorrent")["url"] == "http://127.0.0.1:8080" and cfg.conn("qbittorrent")["web"] == "http://qb.example"
    assert (tmp_path / "config.yml.bak-conexiones").stat().st_mode == (tmp_path / "config.yml").stat().st_mode


# --- de módulos a partes fijas ------------------------------------------------------------------------------------

def test_old_config_is_moved_once(tmp_path):
    data = str(tmp_path / "data")
    save_secrets(data, "downloads", {"qbittorrent_user": "u", "qbittorrent_pass": "p", "radarr_key": "k"})
    save_secrets(data, "ntfy", {"token": "tk"})
    c = load(tmp_path, OLD)
    assert c.conn("qbittorrent") == {"url": "http://127.0.0.1:8080", "user": "u", "pass": "p", "web": ""}
    assert c.conn("radarr") == {"url": "http://127.0.0.1:7878", "key": "k"} and c.conn("sonarr") == {"url": ""}
    assert c.conn("ntfy") == {"server": "https://ntfy.example", "token": "tk"}
    assert (c.updates_at, c.notify_downloads, c.notify_arr, c.notify_ntfy) == ("21:30", False, True, True)
    text = (tmp_path / "config.yml").read_text()
    assert "# mi servidor" in text and set(yaml.safe_load(text)["modules"]) == {"terminal"} and "p" not in yaml.safe_load(text)
    assert (tmp_path / "config.yml.bak-conexiones").read_text() == OLD
    assert "downloads" not in {k for k, v in load_secrets(data).items() if v}
    assert hidden(tmp_path) == {"actions": True, "packages": True}  # lo que estaba apagado no aparece de golpe
    again = load(tmp_path)  # la segunda vez ya no hay nada que cambiar
    assert again.connections == c.connections and (tmp_path / "config.yml").read_text() == text


def test_switched_off_stays_quiet(tmp_path):
    c = load(tmp_path, "modules:\n  updates: {enabled: false}\n"
                       "  downloads: {enabled: false, qbittorrent_url: 'http://qb', sonarr_url: 'http://s'}\n")
    assert (c.updates_at, c.notify_downloads, c.notify_arr) == (None, False, False)
    assert c.conn("qbittorrent")["url"] == "http://qb"
    assert hidden(tmp_path) == {"actions": False, "packages": True, "ntfy": True, "downloads": True}


def test_layout_of_the_user_is_respected(tmp_path):
    (tmp_path / "data").mkdir()
    mine = [{"id": "downloads", "size": 4, "hidden": False}, {"id": "cpu", "size": 1, "hidden": True}]
    (tmp_path / "data" / "layout.json").write_text(json.dumps({"widgets": mine}))
    load(tmp_path, "modules:\n  downloads: {enabled: false}\n")
    assert load_layout(str(tmp_path / "data"))["widgets"][:2] == mine


def test_readonly_config_still_starts(tmp_path, monkeypatch):
    import app.migrate
    monkeypatch.setattr(app.migrate, "rewrite", lambda *a: (_ for _ in ()).throw(OSError("solo lectura")))
    c = load(tmp_path, OLD)
    assert c.conn("qbittorrent")["url"] == "http://127.0.0.1:8080" and (tmp_path / "config.yml").read_text() == OLD


def test_the_copy_survives_recreating_the_container(tmp_path, monkeypatch):
    """Con config.yml montado suelto, lo que se deje a su lado se pierde con el contenedor: la copia va a data/."""
    (tmp_path / "data").mkdir()
    monkeypatch.setattr("app.migrate.os.path.ismount", lambda p: str(p).endswith("config.yml"))
    load(tmp_path, OLD)
    assert (tmp_path / "data" / "config.yml.bak-conexiones").read_text() == OLD
    assert not (tmp_path / "config.yml.bak-conexiones").exists()


def test_new_installs_have_nothing_to_move(tmp_path):
    load(tmp_path, "name: x\nmodules:\n  terminal: {enabled: true}\n")
    assert hidden(tmp_path) == {} and not (tmp_path / "config.yml.bak-conexiones").exists()


def test_nothing_runs_in_the_background_without_connections(tmp_path):
    c, _, _ = make(tmp_path, "name: x\n")
    names = {type(h).__name__ for h in c.app.state.ctx.hooks}
    assert "DownloadsWatcher" not in names
    c2, _, _ = make(tmp_path, "connections: {qbittorrent: {url: 'http://qb'}}\nnotify_downloads: false\n")
    assert "DownloadsWatcher" not in {type(h).__name__ for h in c2.app.state.ctx.hooks}
    c3, _, _ = make(tmp_path, "connections: {qbittorrent: {url: 'http://qb'}}\n")
    assert "DownloadsWatcher" in {type(h).__name__ for h in c3.app.state.ctx.hooks}


async def test_updates_are_not_searched_without_an_hour(tmp_path):
    c, _, _ = make(tmp_path, "updates_at: null\n")
    hook = next(h for h in c.app.state.ctx.hooks if type(h).__name__ == "UpdatesHook")
    hook.updater.check = lambda: pytest.fail("no tenía que buscar")
    assert await hook.tick(5, 0) == []


async def test_ntfy_hidden_is_not_polled(tmp_path):
    c, _, _ = make(tmp_path, "name: x\n")
    hook = next(h for h in c.app.state.ctx.hooks if type(h).__name__ == "NtfyHook")
    asked = []

    async def refresh(age):
        asked.append(age)
    hook.refresh = refresh
    await hook.tick(0, 0)
    c.put("/api/layout", json={"widgets": [{"id": "ntfy", "size": 2, "hidden": True}]})
    await hook.tick(0, 0)
    assert len(asked) == 1


# --- la pantalla de Conexiones ------------------------------------------------------------------------------------

def test_save_keeps_secrets_out_of_config_and_api(tmp_path):
    c, p, restarts = make(tmp_path, "name: x  # hola\nmodules:\n  terminal: {enabled: true}\n")
    r = c.put("/api/connections/qbittorrent", json={"values": {"url": "127.0.0.1:8080", "user": "USU", "pass": " CLAVE "}})
    assert r.json() == {"restart": True} and restarts == [1]
    text = p.read_text()
    assert "# hola" in text and "http://127.0.0.1:8080" in text and "CLAVE" not in text and "USU" not in text
    f = tmp_path / "data" / "secrets.json"
    assert json.loads(f.read_text())["qbittorrent"] == {"user": "USU", "pass": " CLAVE "} and stat.S_IMODE(f.stat().st_mode) == 0o600
    c, p, _ = make(tmp_path, text)
    r = c.get("/api/connections")
    q = {x["name"]: x for x in r.json()}["qbittorrent"]
    assert q["connected"] and q["values"] == {"url": "http://127.0.0.1:8080", "user": {"set": True}, "pass": {"set": True}, "web": ""}
    assert "CLAVE" not in r.text and "USU" not in r.text and "CLAVE" not in c.get("/api/me").text
    c.put("/api/connections/qbittorrent", json={"values": {"url": "http://otro", "user": "", "pass": ""}})  # vacío: la que había
    assert load_secrets(str(tmp_path / "data"))["qbittorrent"]["user"] == "USU"
    assert c.delete("/api/connections/qbittorrent").status_code == 200
    assert not load_secrets(str(tmp_path / "data"))["qbittorrent"] and not load(tmp_path).conn("qbittorrent")["url"]


def test_state_of_each(tmp_path):
    c, _, _ = make(tmp_path, "connections: {sonarr: {url: 'http://s'}}\n")
    st = {x["name"]: x["connected"] for x in c.get("/api/connections").json()}
    assert st == {"qbittorrent": False, "sonarr": False, "radarr": False, "npm": False, "tmdb": False, "opensubtitles": False, "telegram": False, "ntfy": True}  # a Sonarr le falta la clave


@pytest.mark.parametrize("name, values, code", [
    ("nope", {}, 404), ("qbittorrent", {"otra": "x"}, 400), ("qbittorrent", {"url": 5}, 400), ("qbittorrent", [], 200),
    ("qbittorrent", {"url": "ftp://x"}, 400), ("qbittorrent", {"url": "http://a b"}, 400), ("qbittorrent", "x", 400)])
def test_bad_values(tmp_path, name, values, code):
    c, p, restarts = make(tmp_path, "name: x\n")
    assert c.put(f"/api/connections/{name}", json={"values": values}).status_code == code
    if code != 200:
        assert p.read_text() == "name: x\n" and restarts == [] and not (tmp_path / "data" / "secrets.json").exists()


def test_busy_changes_nothing(tmp_path):
    c, p, restarts = make(tmp_path, "name: x\n")
    c.app.state.ctx.busy = lambda: "hay un backup en marcha"
    assert c.put("/api/connections/sonarr", json={"values": {"url": "http://s", "key": "k"}}).status_code == 409
    assert p.read_text() == "name: x\n" and restarts == [] and not (tmp_path / "data" / "secrets.json").exists()


def test_check_uses_what_is_written_or_what_is_saved(tmp_path, monkeypatch):
    save_secrets(str(tmp_path / "data"), "sonarr", {"key": "guardada"})
    c, _, restarts = make(tmp_path, "connections: {sonarr: {url: 'http://s'}}\n")
    seen = []

    async def check(v, http):
        seen.append(dict(v))
        if v["url"] == "http://mal":
            raise ConnectionFailed("no responde")
    monkeypatch.setitem(CONNECTIONS, "sonarr", __import__("dataclasses").replace(CONNECTIONS["sonarr"], check=check))
    post = lambda v: c.post("/api/connections/sonarr/check", json={"values": v}).json()  # noqa: E731
    assert post({}) == {"ok": True, "detail": ""} and seen[-1] == {"url": "http://s", "key": "guardada"}
    assert post({"url": "http://mal", "key": "nueva"}) == {"ok": False, "detail": "no responde"} and seen[-1]["key"] == "nueva"
    assert post({"url": ""}) == {"ok": False, "detail": "faltan datos"} and len(seen) == 2 and restarts == []


async def test_real_checks():
    def h(r):
        if r.url.host == "qb":
            return httpx.Response(200, text="Ok.", headers={"set-cookie": "SID=1"}) if "login" in r.url.path else httpx.Response(200, json=[])
        if r.url.host == "ntfy":
            return httpx.Response(200, json={"healthy": True}) if "health" in r.url.path else httpx.Response(401)
        return httpx.Response(401 if r.url.host == "sonarr" else 404)
    http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    await CONNECTIONS["qbittorrent"].check({"url": "http://qb", "user": "u", "pass": "p"}, http)
    await CONNECTIONS["ntfy"].check({"server": "http://ntfy"}, http)
    with pytest.raises(ConnectionFailed, match="API key"):
        await CONNECTIONS["sonarr"].check({"url": "http://sonarr", "key": "x"}, http)
    with pytest.raises(ConnectionFailed, match="token"):
        await CONNECTIONS["ntfy"].check({"server": "http://ntfy", "token": "tk"}, http)
    with pytest.raises(ConnectionFailed):
        await CONNECTIONS["ntfy"].check({"server": "http://otro"}, http)


def test_npm_is_checked_when_saving_and_needs_no_restart(tmp_path):
    c, _, restarts = make(tmp_path, "name: x\n")
    npm = c.app.state.ctx.npm

    class Fake:
        def __init__(self, api):
            pass

        async def login(self, email, password):
            if password != "buena":
                raise NPMError("correo y contraseña no valen")
            return "t"
    npm.make = Fake
    put = lambda p: c.put("/api/connections/npm", json={"values": {"api": "http://127.0.0.1:81", "email": "a@b.c", "pass": p}})  # noqa: E731
    assert put("mala").status_code == 400 and npm.saved() is None
    assert put("buena").json() == {"restart": False, "warnings": []} and restarts == []
    assert put("").status_code == 200  # solo cambia lo demás: la contraseña, la que había
    v = next(x for x in c.get("/api/connections").json() if x["name"] == "npm")
    assert v["connected"] and v["values"] == {"api": "http://127.0.0.1:81", "email": "a@b.c", "pass": {"set": True}}
    assert c.post("/api/connections/npm/check", json={"values": {"pass": "mala"}}).json()["ok"] is False
    assert c.delete("/api/connections/npm").json() == {"restart": False, "warnings": []} and npm.saved() is None


def test_only_with_the_pin(tmp_path):
    c, _, _ = make(tmp_path, "name: x\n")
    c.cookies.clear()
    assert c.get("/api/connections").status_code == 401
    assert c.put("/api/connections/sonarr", json={"values": {}}).status_code == 401


def test_each_part_brings_its_own():
    from app.connections import used_by
    from app.modules import PARTS
    assert {"qbittorrent", "sonarr", "radarr"} <= set(PARTS["downloads"].connections)
    assert used_by("npm") == "Archivos, Dominios y Clientes" and used_by("telegram") == "Indexador y Bolsa" and used_by("tmdb") == "Indexador" and "Descargas" in used_by("qbittorrent") and used_by("ntfy") == "ntfy"


def test_npm_password_stays_with_saved_address(tmp_path):
    c, _, _ = make(tmp_path, "name: x\n")
    npm = c.app.state.ctx.npm
    npm.store("test@example.com", "saved", "http://npm:81")
    calls = []

    class Fake:
        def __init__(self, api):
            self.api = api

        async def login(self, email, password):
            calls.append((self.api, password))

    npm.make = Fake
    path = "/api/connections/npm"
    values = {"api": "http://other:81", "pass": ""}
    result = c.post(path + "/check", json={"values": values}).json()
    assert not result["ok"] and "contraseña" in result["detail"]
    assert c.put(path, json={"values": values}).status_code == 400
    assert not calls and npm.saved()["api"] == "http://npm:81"
    assert c.put(path, json={"values": {"api": "http://npm:81/api/"}}).status_code == 200
    assert c.put(path, json={"values": {**values, "pass": "new"}}).status_code == 200
    assert calls == [("http://npm:81", "saved"), ("http://other:81", "new")]
