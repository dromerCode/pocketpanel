"""Claves de API para agentes (app/apikeys.py): solo lo que se les da, nunca ajustes ni claves, Archivos solo en su
carpeta, y la cookie como siempre."""
import errno
import json
import os
import stat
import threading

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect

from app import apikeys as apikeys_mod
from app import auth
from app.apikeys import ApiKeys, forwarded_ips, private_ip
from app.config import ConfigError, load_config
from app.main import create_app
from tests.test_modules import ReadyDeps

LAN, INTERNET, DOCKER = ("10.0.0.7", 40000), ("203.0.113.9", 40000), ("172.17.0.3", 40000)
EVERYTHING = ["estado", "files", "cobros", "clientes", "servidores", "backups", "jellyfin", "dominios"]
CONFIG = """
name: x
modules:
  files: {{enabled: true, roots: ['/']{agent}}}
  cobros: {{enabled: true}}
  clientes: {{enabled: true}}
  servidores: {{enabled: true}}
  backups: {{enabled: true, source: /srv/appdata, dest: 'bk@nas:/backups'}}
  jellyfin: {{enabled: true}}
  dominios: {{enabled: true}}
  terminal: {{enabled: true}}
  asistente: {{enabled: false}}
"""


def home_tree(tmp_path):
    """Una carpeta personal como la de verdad: la del panel con su secreto, secretos sueltos, ocultos y enlaces."""
    home = tmp_path / "home"
    ag, panel = home / "agentes", home / "pocketpanel"
    for d in (ag / "sub", panel / "data", home / ".ssh", home / ".config" / "clientes" / "env"):
        d.mkdir(parents=True)
    (ag / "informe.pdf").write_bytes(b"%PDF-1.4 hola")
    (ag / "sub" / "nota.txt").write_text("nota")
    (ag / ".oculto").write_text("oculto")
    (ag / "sub" / ".env").write_text("TOKEN=1")
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (home / ".config" / "clientes" / "env" / "web.env").write_text("DB_PASS=x")
    (home / "secreto.txt").write_text("secreto")
    (panel / ".env").write_text("PANEL_SECRET=nope")
    os.symlink(home / "secreto.txt", ag / "escape")             # sale de la carpeta
    os.symlink(panel, ag / "al-panel")                          # lleva a la carpeta del panel
    os.symlink(ag / ".oculto", ag / "a-oculto")                 # un nombre normal que lleva a algo oculto
    os.symlink(home / ".ssh", ag / "llaves")                    # a una carpeta oculta de fuera
    return home


def make_panel(tmp_path, monkeypatch, agent="", files_fs=None, config=None):
    from app.modules.files import api as files_api
    from tests.test_files import LocalFS

    home = tmp_path / "home" if (tmp_path / "home").exists() else home_tree(tmp_path)
    monkeypatch.setattr(files_api, "SftpFS", files_fs or (lambda ssh: LocalFS(home)))
    data = home / "pocketpanel" / "data"
    from app.modules.files.share import Shares
    if not (data / "shares.json").exists():
        Shares(str(data)).set_settings({"enabled": True, "listen": "127.0.0.1:9", "url": "https://x.example"})
    cfgfile = tmp_path / "config.yml"
    cfgfile.write_text(config or CONFIG.format(agent=agent))
    # Sin PANEL_SECRET: el secreto de las cookies queda en data/auth.json, como en una instalación de verdad
    cfg = load_config(str(cfgfile), {"PANEL_PIN_HASH": auth.hash_pin("1234"), "PANEL_DATA": str(data),
                                     "PANEL_UPLOADS": str(tmp_path / "up"), "PANEL_HOST_DIR": str(home / "pocketpanel")})
    cfg.secret = ""
    c = TestClient(create_app(cfg, deps=ReadyDeps(str(data))))
    assert c.post("/api/login", json={"pin": "1234"}).status_code == 200
    c.home = home
    return c


@pytest.fixture
def panel(tmp_path, monkeypatch):
    """El panel con la cookie del PIN, Archivos con «/» de carpeta de inicio (como en casa) y compartir encendido."""
    return make_panel(tmp_path, monkeypatch)


def agent(panel, key, where=LAN, headers=None) -> TestClient:
    """Lo que ve un agente: el mismo panel, sin cookie, con su clave, desde `where`."""
    h = {"Authorization": f"Bearer {key}"} if key else {}
    return TestClient(panel.app, client=where, headers={**h, **(headers or {})})


def new_key(panel, **body) -> str:
    r = panel.post("/api/keys", json={"name": "agente", "modules": ["files"], **body})
    assert r.status_code == 200, r.text
    return r.json()["key"]


# --- crear, guardar, revocar --------------------------------------------------------------------------------------

def test_created_once_and_only_its_hash_is_stored(panel):
    r = panel.post("/api/keys", json={"name": "Muse", "modules": ["files", "cobros"], "write": True}).json()
    key = r["key"]
    assert key.startswith(f"ppk_{r['id']}_") and len(key) >= 50
    listed = panel.get("/api/keys").json()
    assert [k["name"] for k in listed["keys"]] == ["Muse"]
    assert "key" not in listed["keys"][0] and "hash" not in listed["keys"][0]
    names = {s["name"] for s in listed["scopes"]}
    assert set(EVERYTHING) <= names and not {"terminal", "actions"} & names  # ejecutan órdenes: nunca con clave
    f = panel.home / "pocketpanel" / "data" / "api_keys.json"
    secret = key.split("_", 2)[2]  # el secreto puede llevar «_» (token_urlsafe): todo lo que va tras el id
    assert len(secret) == 43 and key not in f.read_text() and secret not in f.read_text()
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    # Tras reiniciar el panel, la misma clave sigue valiendo
    assert ApiKeys(str(f.parent)).find(key)["name"] == "Muse"


def test_scopes_tell_what_each_module_means(panel):
    scopes = {s["name"]: s for s in panel.get("/api/keys").json()["scopes"]}
    assert "~/agentes" in scopes["files"]["note"]
    assert "producción" in scopes["clientes"]["write_warning"]
    w = scopes["jellyfin"]["write_warning"]
    assert all(x in w for x in ("crear", "desactivar", "borrar", "usuarios", "invitaciones"))
    assert "solo desde el panel" in scopes["dominios"]["note"] and "renovar" in scopes["dominios"]["note"]
    assert not scopes["dominios"].get("write_warning")


@pytest.mark.parametrize("body, err", [
    ({"name": "", "modules": ["files"]}, "nombre"),
    ({"name": "a\nb", "modules": ["files"]}, "nombre"),
    ({"name": "a", "modules": []}, "al menos un módulo"),
    ({"name": "a", "modules": ["terminal"]}, "no puede usar terminal"),
    ({"name": "a", "modules": ["actions"]}, "no puede usar actions"),
    ({"name": "a", "modules": ["asistente"]}, "no puede usar asistente"),
    ({"name": "a", "modules": ["stocks"]}, "solo módulos activos"),   # apagado: ni se ofrece ni se acepta
    ({"name": "a", "modules": ["noexiste"]}, "no puede usar"),
    ({"name": "a", "modules": ["files"], "write": "sí"}, "true o false"),
])
def test_create_validates(panel, body, err):
    r = panel.post("/api/keys", json=body)
    assert r.status_code == 400 and err in r.json()["detail"]


def test_valid_key_works_and_records_last_use(panel):
    key = new_key(panel)
    a = agent(panel, key)
    assert a.get("/api/files/shares").status_code == 200
    me = a.get("/api/agent").json()
    assert {k: me[k] for k in ("via", "server", "name", "modules", "write", "anywhere")} == {
        "via": "api_key", "server": "x", "name": "agente", "modules": ["files"], "write": False, "anywhere": False}
    assert "~/agentes" in me["notes"]["files"]
    k = panel.get("/api/keys").json()["keys"][0]
    assert k["last_used"] and k["last_ip"] == LAN[0]


@pytest.mark.parametrize("header", [
    "Bearer ppk_00000000_" + "A" * 43,   # con forma de clave, pero no existe
    "Bearer nada",
    "Bearer ",
    "Basic dXNlcjpwYXNz",
])
def test_invalid_key(panel, header):
    new_key(panel)
    a = TestClient(panel.app, client=LAN, headers={"Authorization": header})
    assert a.get("/api/files/shares").status_code == 401


def test_tampered_key_is_rejected(panel):
    key = new_key(panel)
    other = key[:-1] + ("A" if key[-1] != "A" else "B")
    assert agent(panel, other).get("/api/files/shares").status_code == 401
    kid = key.split("_")[1]
    fake_id = ("0" if kid[0] != "0" else "1") + kid[1:]
    assert agent(panel, key.replace(f"ppk_{kid}_", f"ppk_{fake_id}_")).get("/api/files/shares").status_code == 401


def test_revoked_key_stops_working_at_once_and_others_keep_working(panel):
    k1, k2 = new_key(panel, name="uno"), new_key(panel, name="dos", modules=["cobros"])
    a1, a2 = agent(panel, k1), agent(panel, k2)
    assert a1.get("/api/files/shares").status_code == 200 and a2.get("/api/cobros").status_code == 200
    kid = next(k["id"] for k in panel.get("/api/keys").json()["keys"] if k["name"] == "uno")
    assert panel.delete(f"/api/keys/{kid}").status_code == 200
    r = a1.get("/api/files/shares")
    assert r.status_code == 401 and "revocada" in r.json()["detail"]
    assert a2.get("/api/cobros").status_code == 200
    assert panel.delete(f"/api/keys/{kid}").status_code == 404
    assert [k["name"] for k in panel.get("/api/keys").json()["keys"]] == ["dos"]


# --- guardar: con varios hilos a la vez y con el disco fallando ---------------------------------------------------

def data_dir(panel) -> str:
    return str(panel.home / "pocketpanel" / "data")


@pytest.fixture
def full_disk(monkeypatch):
    """Un disco que falla al guardar las claves (solo ellas) hasta que se llama a lo que devuelve."""
    real, state = os.replace, {"broken": True}

    def replace(src, dst, *a, **kw):
        if state["broken"] and str(dst).endswith("api_keys.json"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, dst, *a, **kw)

    def switch(broken: bool):
        state["broken"] = broken
    switch(False)
    monkeypatch.setattr(apikeys_mod.os, "replace", replace)
    return switch


def test_create_while_another_request_saves_its_last_use(tmp_path, monkeypatch):
    """El solape de la review: `used` (en el threadpool) guarda justo entre que el alta escribe el .tmp y lo mueve a
    su sitio. Compartían el .tmp: el alta daba error, pero la clave quedaba guardada."""
    store = ApiKeys(str(tmp_path))
    _, old = store.create("vieja", ["files"], allowed=["files"])
    real, in_replace, used_done, first = os.replace, threading.Event(), threading.Event(), threading.Lock()

    def replace(src, dst, *a, **kw):
        if first.acquire(blocking=False):  # el alta se para aquí, con el .tmp ya escrito
            in_replace.set()
            used_done.wait(0.5)            # con el lock, `used` no puede acabar hasta que el alta termine
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(apikeys_mod.os, "replace", replace)
    out = {}

    def create():
        try:
            out["key"] = store.create("nueva", ["files"], allowed=["files"])[1]
        except Exception as e:  # noqa: BLE001
            out["error"] = e

    def use():
        in_replace.wait(5)
        store.used(store.find(old), "10.0.0.7")
        used_done.set()
    threads = [threading.Thread(target=f) for f in (create, use)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert "error" not in out, out
    again = ApiKeys(str(tmp_path))  # tras reiniciar están las dos, y el último uso apuntado
    assert again.find(out["key"])["name"] == "nueva" and again.find(old)["last_ip"] == "10.0.0.7"


def test_many_threads_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(apikeys_mod, "SAVE_EVERY", 0)  # cada uso guarda
    store = ApiKeys(str(tmp_path))
    keep = store.create("fija", ["files"], allowed=["files"])[1]
    errors, stop = [], threading.Event()

    def use():
        try:
            while not stop.is_set():
                store.used(store.find(keep), "10.0.0.7")
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    users = [threading.Thread(target=use) for _ in range(4)]
    [t.start() for t in users]
    try:
        for n in range(30):
            view, key = store.create(f"k{n}", ["files"], allowed=["files"])
            if n % 2:
                store.revoke(view["id"])
    finally:
        stop.set()
        [t.join(10) for t in users]
    assert errors == []
    want = ["fija"] + [f"k{n}" for n in range(0, 30, 2)]
    assert [k["name"] for k in store.list()] == want
    assert [k["name"] for k in ApiKeys(str(tmp_path)).list()] == want


def test_revoke_with_a_broken_disk_says_so_and_can_be_retried(panel, full_disk):
    """Antes: 500, desaparecía de la lista y volvía a valer al reiniciar."""
    key = new_key(panel)
    kid = key.split("_")[1]
    full_disk(True)
    r = panel.delete(f"/api/keys/{kid}")
    assert r.status_code == 500 and "NO está revocada" in r.json()["detail"]
    # lo que se ve es lo que hay, ahora y tras reiniciar: sigue en la lista y valiendo
    assert [k["id"] for k in panel.get("/api/keys").json()["keys"]] == [kid]
    assert agent(panel, key).get("/api/files/shares").status_code == 200
    assert ApiKeys(data_dir(panel)).find(key)
    full_disk(False)
    assert panel.delete(f"/api/keys/{kid}").status_code == 200
    assert agent(panel, key).get("/api/files/shares").status_code == 401
    assert ApiKeys(data_dir(panel)).list() == []


def test_create_with_a_broken_disk_leaves_nothing(panel, full_disk):
    full_disk(True)
    r = panel.post("/api/keys", json={"name": "a medias", "modules": ["files"]})
    assert r.status_code == 500 and "no se ha creado" in r.json()["detail"]
    assert panel.get("/api/keys").json()["keys"] == []
    full_disk(False)
    new_key(panel, name="buena")  # lo siguiente que se guarda no arrastra la que falló
    assert [k["name"] for k in ApiKeys(data_dir(panel)).list()] == ["buena"]


def test_last_use_with_a_broken_disk_does_not_stop_the_agent(panel, full_disk):
    key = new_key(panel)
    full_disk(True)
    assert agent(panel, key).get("/api/files/shares").status_code == 200


def test_a_request_in_flight_does_not_bring_back_a_revoked_key(tmp_path):
    store = ApiKeys(str(tmp_path))
    view, key = store.create("x", ["files"], allowed=["files"])
    k = store.find(key)          # una petición ya la ha encontrado…
    store.revoke(view["id"])     # …y se revoca antes de que apunte el uso
    store.used(k, "10.0.0.7")
    assert store.list() == [] and ApiKeys(str(tmp_path)).list() == []


def test_module_switched_off_after_creating_the_key(tmp_path, monkeypatch):
    p = make_panel(tmp_path, monkeypatch)
    key = new_key(p, modules=["files", "cobros"])
    assert agent(p, key).get("/api/cobros").status_code == 200
    # Cobros se apaga (el panel se reinicia con la config nueva): la clave sigue, pero sin él
    p2 = make_panel(tmp_path, monkeypatch, config=CONFIG.format(agent="").replace("cobros: {enabled: true}",
                                                                                  "cobros: {enabled: false}"))
    a = agent(p2, key)
    assert a.get("/api/agent").json()["modules"] == ["files"]
    assert a.get("/api/cobros").status_code in (403, 404)
    assert a.get("/api/files/shares").status_code == 200


# --- lo que puede y lo que no ---------------------------------------------------------------------------------------

def test_only_its_modules(panel):
    a = agent(panel, new_key(panel, modules=["cobros"]))
    assert a.get("/api/cobros").status_code == 200
    r = a.get("/api/files/shares")
    assert r.status_code == 403 and "no tiene permiso" in r.json()["detail"]


def test_read_only_key_cannot_change(panel):
    a = agent(panel, new_key(panel, modules=["files", "cobros"]))
    r = a.post("/api/files/shares", json={"path": str(panel.home / "agentes" / "informe.pdf")})
    assert r.status_code == 403 and "solo puede leer" in r.json()["detail"]
    assert a.post("/api/cobros/clients", json={"name": "Ana"}).status_code == 403


def test_cobros_write_with_a_key(panel):
    a = agent(panel, new_key(panel, modules=["cobros"], write=True))
    c = a.post("/api/cobros/clients", json={"name": "Cliente SL"})
    assert c.status_code == 200, c.text
    assert any(x["name"] == "Cliente SL" for x in panel.get("/api/cobros").json()["clients"])


def test_clientes_actions_with_a_key_and_write(panel):
    """Lanzar acciones de Clientes y cambiar sus cron sí se puede con clave y «Puede cambiar cosas» (lo quiere así),
    con aviso al concederlo; sin «Puede cambiar cosas», no."""
    ro = agent(panel, new_key(panel, modules=["clientes"]))
    assert ro.post("/api/clientes/run", json={}).status_code == 403
    rw = agent(panel, new_key(panel, name="rw", modules=["clientes"], write=True))
    for path in ("/api/clientes/run", "/api/clientes/cron"):
        r = rw.post(path, json={})
        assert r.status_code not in (401, 403), (path, r.status_code, r.text)  # llega al módulo (sin SSH, falla allí)


JELLYFIN = [  # todo Jellyfin se puede gestionar con clave y «Puede cambiar cosas»
    ("post", "/api/jfa/users", {"username": "ana", "password": "p"}, ("create_user", "ana")),
    ("post", "/api/jfa/invites", {"label": "amigos"}, ("create_invite", "amigos")),
    ("post", "/api/jfa/users/u1/disable", None, ("enable", ["u1"], False)),
    ("post", "/api/jfa/users/u1/delete", None, ("delete", ["u1"])),
    ("post", "/api/jfa/users/u1/extend", {"months": 1}, ("extend", ["u1"])),
    ("delete", "/api/jfa/invites/c1", None, ("delete_invite", "c1")),
]


@pytest.fixture
def jfa_calls(monkeypatch):
    """jfa-go de mentira: apunta lo que le piden."""
    from app.modules.jellyfin.jfa import Jfa
    calls = []

    def fake(name):
        async def f(self, *a, **kw):
            calls.append((name, *a[:2]) if name == "enable" else (name, a[0]))
            return {"ok": True}
        return f
    for name in ("create_user", "create_invite", "enable", "delete", "extend", "delete_invite"):
        monkeypatch.setattr(Jfa, name, fake(name))
    return calls


@pytest.mark.parametrize("method, path, body, call", JELLYFIN)
def test_jellyfin_fully_manageable_with_write(panel, jfa_calls, method, path, body, call):
    rw = agent(panel, new_key(panel, name="muse", modules=["jellyfin"], write=True))
    r = rw.request(method.upper(), path, json=body)
    assert r.status_code == 200, r.text
    assert jfa_calls == [call]


@pytest.mark.parametrize("method, path, body, call", JELLYFIN)
def test_jellyfin_needs_write_and_the_module(panel, jfa_calls, method, path, body, call):
    ro = agent(panel, new_key(panel, name="ro", modules=["jellyfin"]))
    r = ro.request(method.upper(), path, json=body)
    assert r.status_code == 403 and "solo puede leer" in r.json()["detail"]
    other = agent(panel, new_key(panel, name="otro", modules=[m for m in EVERYTHING if m != "jellyfin"], write=True))
    r = other.request(method.upper(), path, json=body)
    assert r.status_code == 403 and "no tiene permiso" in r.json()["detail"]
    assert jfa_calls == []


def test_agent_shares_a_file_with_password_and_expiry(panel):
    """El caso de uso: un agente crea un enlace con contraseña y caducidad de algo de su carpeta, y luego lo quita."""
    a = agent(panel, new_key(panel, modules=["files"], write=True))
    r = a.post("/api/files/shares", json={"path": str(panel.home / "agentes" / "informe.pdf"), "password": "s3creta",
                                          "expires": 7 * 86400})
    assert r.status_code == 200, r.text
    link = r.json()
    assert link["url"].startswith("https://x.example/s/") and link["password"] is True and link["expires"]
    assert a.delete(f"/api/files/shares/{link['token']}").status_code == 200


NEVER = [
    # ajustes generales, módulos y las propias claves: nunca con una clave, aunque lo tenga todo
    ("put", "/api/settings", {"values": {"name": "otro"}}),
    ("put", "/api/modules/files", {"enabled": False}),
    ("get", "/api/modules", None),
    ("get", "/api/keys", None),
    ("post", "/api/keys", {"name": "otra", "modules": ["files"], "write": True}),
    ("delete", "/api/keys/whatever", None),
    ("get", "/api/me", None),
    ("put", "/api/layout", {"widgets": []}),
    ("post", "/api/push/subscribe", {}),
    ("post", "/api/containers/web/stop", None),
    ("get", "/api/processes", None),
    ("post", "/api/processes/1/KILL", None),
    ("post", "/api/units/system/ssh.service/stop", None),
    # dentro de módulos que sí puede usar: lo que guarda cuentas, claves o cambia cómo se publica
    ("put", "/api/files/shares/settings", {"enabled": False}),
    ("post", "/api/files/shares/npm/connect", {"domain": "a.example", "email": "a@b.c", "password": "x"}),
    ("post", "/api/files/shares/npm/apply", {"domain": "a.example"}),
    ("post", "/api/dominios/hosts", {"domains": ["a.example"], "forward": "http://x:1"}),
    ("put", "/api/dominios/hosts/1", {"domains": ["a.example"], "forward": "http://x:1"}),
    ("post", "/api/dominios/hosts/1/disable", None),
    ("delete", "/api/dominios/hosts/1", None),
    ("delete", "/api/dominios/certs/1", None),
    ("post", "/api/webs/check", None),
    ("put", "/api/webs/settings", {"extra": []}),
    ("post", "/api/clientes/npm", {"email": "a@b.c", "password": "x"}),
    ("get", "/api/servidores/keys", None),
    ("post", "/api/servidores/keys", {"name": "x"}),
    ("post", "/api/servidores/remotes", {"name": "x", "url": "https://a.example", "key": "k"}),
    ("post", "/api/servidores/remotes/test", {"url": "https://a.example", "key": "k"}),
    ("put", "/api/servidores/remotes/r1", {"name": "y"}),
    # servidores: actuar sobre otros paneles, borrar y reordenar conexiones
    ("delete", "/api/servidores/remotes/r1", None),
    ("post", "/api/servidores/remotes/r1/move", {"delta": 1}),
    ("post", "/api/servidores/r1/containers/web/restart", None),
    ("post", "/api/servidores/local/containers/web/stop", None),
    # restaurar copias y actualizar paquetes del sistema
    ("post", "/api/restore", {"snapshot": "s", "app": "a"}),
    ("post", "/api/packages/run", {"upgrade": True}),
    # módulos que ejecutan órdenes en el host
    ("get", "/api/actions", None),
]


@pytest.mark.parametrize("method, path, body", NEVER)
def test_never_with_a_key(panel, method, path, body):
    a = agent(panel, new_key(panel, modules=EVERYTHING, write=True, anywhere=True))
    r = a.request(method.upper(), path, json=body)
    assert r.status_code == 403, (path, r.status_code, r.text)
    assert len(panel.get("/api/keys").json()["keys"]) == 1  # y nada ha cambiado: sigue habiendo una sola clave


@pytest.mark.parametrize("path, call", [
    ("/api/updates-all", "start_all"), ("/api/updates/web", "start"), ("/api/backup", "backup")])
def test_updates_and_backups_are_launched_only_from_the_panel(tmp_path, monkeypatch, path, call):
    """Actualizar recrea contenedores y copiar mueve todos los datos: ni con «Puede cambiar cosas»."""
    from app.jobs import Job
    from app.modules.backups.backup import Backup
    from app.base.updates.updater import Updater
    calls = []

    async def run(self, label=""):
        calls.append("backup")
    monkeypatch.setattr(Updater, "start_all", lambda self: calls.append("start_all") or Job("todas"))
    monkeypatch.setattr(Updater, "start", lambda self, name, force=False: calls.append("start") or Job(name))
    monkeypatch.setattr(Backup, "run", run)
    p = make_panel(tmp_path, monkeypatch, config=CONFIG.format(agent=""))
    a = agent(p, new_key(p, modules=["estado", "backups"], write=True))
    r = a.post(path)
    assert r.status_code == 403 and "desde el panel" in r.json()["detail"], (r.status_code, r.text)
    assert calls == []
    assert a.get("/api/updates").status_code == 200 and a.get("/api/backup").status_code == 200  # leer, sí
    assert p.post(path).status_code == 200 and calls == [call]                                    # y el panel, todo


def test_invite_codes_only_for_keys_that_can_change(panel, monkeypatch):
    from app.modules.jellyfin.jfa import Jfa

    async def req(self, method, path, body=None):
        return {"invites": [{"code": "c0d1go", "label": "amigos", "created": 1, "remaining_uses": 1}]}
    monkeypatch.setattr(Jfa, "_req", req)
    r = agent(panel, new_key(panel, modules=["jellyfin"])).get("/api/jfa/invites")
    assert r.status_code == 200 and "c0d1go" not in r.text
    assert [(i["label"], i["remaining"], i["code"], i["link"]) for i in r.json()] == [("amigos", 1, None, None)]
    rw = agent(panel, new_key(panel, name="rw", modules=["jellyfin"], write=True))
    for who in (rw, panel):  # quien las gestiona las ve enteras
        i = who.get("/api/jfa/invites").json()[0]
        assert i["code"] == "c0d1go" and i["link"].endswith("/invite/c0d1go")


def test_share_urls_only_for_keys_that_can_change(panel):
    path = str(panel.home / "agentes" / "informe.pdf")
    link = panel.post("/api/files/shares", json={"path": path}).json()
    r = agent(panel, new_key(panel, modules=["files"])).get("/api/files/shares")
    assert r.status_code == 200 and link["token"] not in r.text
    assert [(x["path"], x["token"], x["url"]) for x in r.json()["links"]] == [(path, None, None)]
    rw = agent(panel, new_key(panel, name="rw", modules=["files"], write=True))
    for who in (rw, panel):
        x = who.get("/api/files/shares").json()["links"][0]
        assert x["token"] == link["token"] and x["url"] == link["url"]


def test_servidores_can_be_read_with_its_key(panel, monkeypatch):
    """Sus rutas van en un router anidado: antes daban 403 aunque la clave llevara el módulo."""
    from app.modules.servidores import api as servidores_api

    async def summary(ctx):
        return {"cpu": 1}
    monkeypatch.setattr(servidores_api, "build_summary", summary)
    a = agent(panel, new_key(panel, modules=["servidores"]))
    for path in ("/api/servidores", "/api/servidores/remotes"):
        assert a.get(path).status_code == 200, path
        assert agent(panel, new_key(panel, name="otra", modules=["files"])).get(path).status_code == 403
    assert a.get("/api/node/summary").status_code == 401  # eso es solo con clave de enlace, como siempre


def test_estado_is_read_only(panel):
    a = agent(panel, new_key(panel, modules=["estado"], write=True))
    assert a.get("/api/history").status_code == 200
    assert a.post("/api/containers/web/stop").status_code == 403


def test_websockets_only_with_cookie(panel):
    a = agent(panel, new_key(panel, modules=["estado", "files"], write=True))
    with pytest.raises(WebSocketDisconnect) as e:
        with a.websocket_connect("/ws/logs/web") as ws:
            ws.receive_text()
    assert e.value.code == 4401


# --- Archivos: con clave, solo la carpeta para agentes ------------------------------------------------------------

def test_agent_sees_only_its_folder_and_nothing_hidden(panel):
    ag = str(panel.home / "agentes")
    a = agent(panel, new_key(panel, modules=["files"]))
    assert a.get("/api/files/roots").json()["roots"] == [{"path": ag, "name": "Agentes"}]
    names = [i["name"] for i in a.get("/api/files/list", params={"path": ag}).json()["items"]]
    assert "informe.pdf" in names and "sub" in names and ".oculto" not in names
    assert a.get("/api/files/list", params={"path": "/"}).status_code == 400
    assert a.get("/api/files/list", params={"path": str(panel.home)}).status_code == 400
    assert a.get("/api/files/text", params={"path": f"{ag}/sub/nota.txt"}).json()["content"] == "nota"


def test_cookie_still_sees_its_roots(panel):
    """El panel con su PIN no cambia: sus carpetas de inicio (aquí /) y lo que haya, oculto o no."""
    assert panel.get("/api/files/roots").json()["roots"][0]["path"] == "/"
    assert panel.get("/api/files/text", params={"path": str(panel.home / "secreto.txt")}).json()["content"] == "secreto"
    names = [i["name"] for i in panel.get("/api/files/list", params={"path": str(panel.home / "agentes")}).json()["items"]]
    assert ".oculto" in names


def outside(home):
    ag = home / "agentes"
    return [
        home / "pocketpanel" / "data" / "auth.json",   # el secreto de las cookies
        home / "pocketpanel" / ".env",
        home / ".ssh" / "id_ed25519",
        home / ".config" / "clientes" / "env" / "web.env",
        home / "secreto.txt",
        ag / ".oculto",
        ag / "sub" / ".env",
        ag / "escape",                                 # enlace que sale de la carpeta
        ag / "al-panel" / "data" / "auth.json",       # enlace a la carpeta del panel
        ag / "a-oculto",                               # enlace con nombre normal a algo oculto
        ag / "llaves" / "id_ed25519",                  # enlace a una carpeta oculta de fuera
        f"{ag}/../secreto.txt",
    ]


def test_agent_cannot_read_outside_hidden_or_the_panel(panel):
    a = agent(panel, new_key(panel, modules=["files"]))
    for p in outside(panel.home):
        for path, params in (("/api/files/text", {"path": str(p)}), ("/api/files/download", {"path": str(p)}),
                             ("/api/files/list", {"path": str(p)})):
            r = a.get(path, params=params)
            assert r.status_code in (400, 404), (path, p, r.status_code)
            assert b"secreto" not in r.content and b"PRIVATE" not in r.content and b"PASS" not in r.content


def test_agent_cannot_change_outside_hidden_or_the_panel(panel):
    home, ag = panel.home, panel.home / "agentes"
    a = agent(panel, new_key(panel, modules=["files"], write=True))
    for p in outside(home):
        assert a.put("/api/files/text", json={"path": str(p), "content": "x"}).status_code in (400, 404), p
        assert a.post("/api/files/delete", json={"paths": [str(p)]}).status_code in (400, 404), p
        assert a.post("/api/files/rename", json={"path": str(p), "name": "x"}).status_code in (400, 404), p
        assert a.post("/api/files/paste", json={"sources": [str(p)], "dest": str(ag)}).status_code in (400, 404), p
        assert a.post("/api/files/shares", json={"path": str(p)}).status_code in (400, 404), p
    # ni crear ni renombrar a algo oculto, ni subir con nombre oculto, ni pegar/mover fuera
    assert a.post("/api/files/new", json={"path": str(ag), "name": ".bashrc"}).status_code == 400
    assert a.post("/api/files/rename", json={"path": str(ag / "informe.pdf"), "name": ".x"}).status_code == 400
    assert a.put("/api/files/upload", params={"path": str(ag), "name": ".profile"}, content=b"x").status_code == 400
    assert a.post("/api/files/paste", json={"sources": [str(ag / "informe.pdf")], "dest": str(home)}).status_code == 400
    assert a.post("/api/files/paste", json={"sources": [str(ag / "informe.pdf")],
                                            "dest": str(home / "pocketpanel")}).status_code == 400
    assert a.post("/api/files/new", json={"path": str(home), "name": "x"}).status_code == 400
    # y nada de eso ha cambiado nada
    assert (home / "secreto.txt").read_text() == "secreto" and (ag / ".oculto").read_text() == "oculto"
    assert not (ag / ".bashrc").exists() and not (home / "x").exists()


def test_agent_works_inside_its_folder(panel):
    ag = panel.home / "agentes"
    a = agent(panel, new_key(panel, modules=["files"], write=True))
    assert a.post("/api/files/new", json={"path": str(ag), "name": "nuevo", "dir": True}).status_code == 200
    up = a.put("/api/files/upload", params={"path": str(ag / "nuevo"), "name": "doc.txt"}, content=b"hola")
    assert up.status_code == 200 and (ag / "nuevo" / "doc.txt").read_bytes() == b"hola"
    assert a.post("/api/files/rename", json={"path": str(ag / "nuevo" / "doc.txt"), "name": "doc2.txt"}).status_code == 200


def test_agent_tar_leaves_out_hidden_files(panel):
    import io
    import tarfile
    a = agent(panel, new_key(panel, modules=["files"]))
    r = a.get("/api/files/download", params={"path": str(panel.home / "agentes" / "sub")})
    assert r.status_code == 200
    names = tarfile.open(fileobj=io.BytesIO(r.content)).getnames()
    assert "sub/nota.txt" in names and not [n for n in names if "/." in n]


def test_agent_tar_leaves_out_links_and_survives_odd_names(panel):
    import io
    import tarfile
    ag = panel.home / "agentes"
    (ag / "-delete").mkdir()
    (ag / "-delete" / "dentro.txt").write_text("x")
    os.symlink(panel.home / "secreto.txt", ag / "-delete" / "fuera")
    a = agent(panel, new_key(panel, modules=["files"]))
    for folder, want in ((ag, "agentes/informe.pdf"), (ag / "-delete", "-delete/dentro.txt")):
        r = a.get("/api/files/download", params={"path": str(folder)})
        assert r.status_code == 200, r.text
        members = tarfile.open(fileobj=io.BytesIO(r.content)).getmembers()
        names = [m.name for m in members]
        assert want in names and not [m for m in members if m.issym() or m.islnk()], names
        assert not [n for n in names if "/." in n or n.startswith(".")], names
    assert (ag / "-delete" / "dentro.txt").exists() and (ag / "informe.pdf").exists()  # find no ha borrado nada


class StrictFS:
    """Como LocalFS, pero realpath falla con un enlace roto, como hace el sftp-server de OpenSSH."""
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def realpath(self, path):
        p = self.inner.home if path == "." else path
        if os.path.islink(p) and not os.path.exists(p):
            from app.modules.files.fs import NotFound
            raise NotFound(f"no existe: {path}")
        return await self.inner.realpath(path)


def test_agent_cannot_write_through_a_broken_link(tmp_path, monkeypatch):
    from tests.test_files import LocalFS
    home = home_tree(tmp_path)
    os.symlink(home / "creado_fuera.txt", home / "agentes" / "roto")      # apunta fuera, a algo que no existe
    os.symlink(home / "nueva_dir", home / "agentes" / "roto-dir")
    p = make_panel(tmp_path, monkeypatch, files_fs=lambda ssh: StrictFS(LocalFS(home)))
    a = agent(p, new_key(p, modules=["files"], write=True))
    ag = home / "agentes"
    for req in (lambda: a.post("/api/files/new", json={"path": str(ag), "name": "roto"}),
                lambda: a.put("/api/files/text", json={"path": str(ag / "roto"), "content": "x"}),
                lambda: a.post("/api/files/new", json={"path": str(ag / "roto-dir"), "name": "x"}),
                lambda: a.put("/api/files/upload", params={"path": str(ag / "roto-dir"), "name": "x"}, content=b"x"),
                lambda: a.post("/api/files/rename", json={"path": str(ag / "informe.pdf"), "name": "roto"})):
        assert req().status_code in (400, 404)
    assert not (home / "creado_fuera.txt").exists() and not (home / "nueva_dir").exists()
    assert (ag / "informe.pdf").exists()


def test_agent_lists_and_removes_only_its_own_links(panel):
    mine_path, other = panel.home / "agentes" / "informe.pdf", panel.home / "secreto.txt"
    theirs = panel.post("/api/files/shares", json={"path": str(other)}).json()  # uno del panel, fuera de su carpeta
    a = agent(panel, new_key(panel, modules=["files"], write=True))
    mine = a.post("/api/files/shares", json={"path": str(mine_path)}).json()
    seen = [x["token"] for x in a.get("/api/files/shares").json()["links"]]
    assert seen == [mine["token"]]                                   # ni ve el otro ni su URL
    assert a.delete(f"/api/files/shares/{theirs['token']}").status_code == 404
    assert {x["token"] for x in panel.get("/api/files/shares").json()["links"]} == {mine["token"], theirs["token"]}


def test_the_hole_is_closed(tmp_path, monkeypatch):
    """La prueba del agujero de la revisión: una clave de solo lectura de Archivos (con «/» de carpeta de inicio)
    leía data/auth.json, fabricaba la cookie del panel y con ella creaba claves desde internet."""
    p = make_panel(tmp_path, monkeypatch)
    auth_json = p.home / "pocketpanel" / "data" / "auth.json"
    secret = json.loads(auth_json.read_text())["secret"]  # existe: el panel lo ha creado al arrancar
    a = agent(p, new_key(p, modules=["files"]))
    r = a.get("/api/files/text", params={"path": str(auth_json)})
    assert r.status_code == 400 and secret not in r.text
    assert a.get("/api/files/download", params={"path": str(auth_json)}).status_code == 400
    assert a.post("/api/files/shares", json={"path": str(auth_json)}).status_code == 403  # solo lectura
    w = agent(p, new_key(p, name="rw", modules=["files"], write=True))
    assert w.post("/api/files/shares", json={"path": str(auth_json)}).status_code == 400
    assert w.post("/api/files/shares", json={"path": str(p.home / "agentes" / "al-panel" / "data" / "auth.json")}
                  ).status_code == 400
    assert secret not in json.dumps(p.get("/api/files/shares").json())


@pytest.mark.parametrize("agent_root", ["/", "~", "~/", "agentes", "~/.agentes", "~/x/../y", ""])
def test_agent_root_must_be_a_real_folder(tmp_path, agent_root):
    p = tmp_path / "c.yml"
    p.write_text(f"modules:\n  files: {{enabled: true, agent_root: '{agent_root}'}}\n")
    with pytest.raises(ConfigError, match="agent_root"):
        load_config(str(p), {"PANEL_DATA": str(tmp_path)})


@pytest.mark.parametrize("agent_root, why", [
    ("~/pocketpanel", "carpeta del panel"),             # la del panel
    ("~/pocketpanel/data", "carpeta del panel"),        # dentro de la del panel
    ("~/../..", None),                                  # no pasa ni la config (..)
])
def test_agent_root_cannot_be_the_panel(tmp_path, monkeypatch, agent_root, why):
    if why is None:
        with pytest.raises(ConfigError):
            make_panel(tmp_path, monkeypatch, agent=f", agent_root: '{agent_root}'")
        return
    p = make_panel(tmp_path, monkeypatch, agent=f", agent_root: '{agent_root}'")
    r = agent(p, new_key(p, modules=["files"])).get("/api/files/roots")
    assert r.status_code == 400 and why in r.json()["detail"]


def test_agent_root_containing_the_panel_or_home(tmp_path, monkeypatch):
    from app.modules.files.agent import AgentFiles
    from app.modules.files.fs import FilesError
    from tests.test_files import LocalFS
    import asyncio
    home = home_tree(tmp_path)
    for root, panel_dir, why in [(str(tmp_path), str(home / "pocketpanel"), "contiene la carpeta personal"),
                                 (str(home / "w"), str(home / "w" / "pocketpanel"), "contiene la carpeta del panel")]:
        os.makedirs(panel_dir, exist_ok=True)
        with pytest.raises(FilesError, match=why):
            asyncio.run(AgentFiles(LocalFS(home), root, panel_dir).roots())


def test_agent_root_is_created_when_missing(tmp_path, monkeypatch):
    p = make_panel(tmp_path, monkeypatch, agent=", agent_root: '~/para-muse'")
    r = agent(p, new_key(p, modules=["files"])).get("/api/files/roots")
    assert r.status_code == 200 and (p.home / "para-muse").is_dir()


# --- red privada ----------------------------------------------------------------------------------------------------

def test_private_network_only_unless_allowed(panel):
    key = new_key(panel)
    assert agent(panel, key, LAN).get("/api/files/shares").status_code == 200
    r = agent(panel, key, INTERNET).get("/api/files/shares")
    assert r.status_code == 403 and "red privada" in r.json()["detail"]
    open_key = new_key(panel, anywhere=True)
    assert agent(panel, open_key, INTERNET).get("/api/files/shares").status_code == 200


@pytest.mark.parametrize("headers, ok", [
    ({}, True),                                                     # un proxy en Docker sin más: de la red privada
    ({"X-Forwarded-For": "10.0.0.5"}, True),                        # por el proxy, desde la LAN
    ({"X-Forwarded-For": "100.101.102.103"}, True),                 # por el proxy, desde Tailscale
    ({"X-Forwarded-For": "203.0.113.9"}, False),                    # por el proxy, desde internet
    ({"X-Forwarded-For": "10.0.0.5, 203.0.113.9"}, False),          # con un XFF inventado delante: cuenta todo
    ({"X-Forwarded-For": "unknown"}, False),
    ({"X-Real-IP": "203.0.113.9"}, False),
    ({"Forwarded": 'for="203.0.113.9:4711";proto=https'}, False),
    ({"Forwarded": "for=10.0.0.5"}, True),
])
def test_through_a_proxy_every_hop_must_be_private(panel, headers, ok):
    key = new_key(panel)
    r = agent(panel, key, DOCKER, headers).get("/api/files/shares")
    assert (r.status_code == 200) is ok, (headers, r.status_code)
    # con «También desde internet», da igual
    assert agent(panel, new_key(panel, name="abierta", anywhere=True), DOCKER, headers).get(
        "/api/files/shares").status_code == 200


def test_forwarded_ips_parsing():
    h = Headers(raw=[(b"x-forwarded-for", b"1.2.3.4:5678, [2001:db8::1]:80"), (b"x-forwarded-for", b"10.0.0.1"),
                     (b"x-real-ip", b"9.9.9.9"), (b"forwarded", b'for="[::1]:3";by=x, for=8.8.8.8')])
    assert forwarded_ips(h) == ["1.2.3.4", "2001:db8::1", "10.0.0.1", "9.9.9.9", "::1", "8.8.8.8"]


@pytest.mark.parametrize("ip, ok", [
    ("127.0.0.1", True), ("::1", True), ("10.1.2.3", True), ("172.17.0.2", True), ("100.101.102.103", True),
    ("fd7a:115c:a1e0::1", True), ("::ffff:10.0.0.1", True),
    ("203.0.113.9", False), ("8.8.8.8", False), ("2a00:1450::1", False), ("testclient", False), (None, False),
])
def test_private_ip(ip, ok):
    assert private_ip(ip) is ok


# --- la cookie, como siempre ---------------------------------------------------------------------------------------

def test_cookie_still_does_everything(panel):
    assert panel.get("/api/me").status_code == 200
    assert panel.get("/api/agent").json() == {"via": "panel", "server": "x"}
    assert panel.get("/api/modules").status_code == 200
    # con la cookie, una clave mala en la cabecera no estorba
    panel.headers["Authorization"] = "Bearer ppk_00000000_" + "A" * 43
    try:
        assert panel.get("/api/files/shares").status_code == 200
    finally:
        del panel.headers["Authorization"]


def test_without_cookie_or_key(panel):
    a = TestClient(panel.app, client=LAN)
    assert a.get("/api/files/shares").status_code == 401
    assert a.get("/api/keys").status_code == 401


def test_broken_file_means_no_keys(tmp_path):
    (tmp_path / "api_keys.json").write_text("{no es json")
    assert ApiKeys(str(tmp_path)).list() == []
    (tmp_path / "api_keys.json").write_text(json.dumps({"keys": [{"id": "x"}]}))
    assert ApiKeys(str(tmp_path)).list() == []


@pytest.mark.parametrize("content", [
    {"keys": None}, {"keys": 5}, {"keys": {"id": "x"}}, {}, [], None,
    {"keys": [None, "x", {"hash": "a"}, {"id": "x", "name": "x", "hash": "a", "modules": None},
              {"id": "x", "name": "x", "hash": "ñ", "modules": ["files"]}]},
])
def test_odd_file_still_starts_and_good_keys_survive(tmp_path, content):
    """`"keys": null` no dejaba arrancar el panel; y una entrada a medias daba 500 al usar cualquier otra."""
    f = tmp_path / "api_keys.json"
    f.write_text(json.dumps(content))
    store = ApiKeys(str(tmp_path))
    assert store.list() == []
    _, key = store.create("buena", ["files"], allowed=["files"])
    assert store.find(key)["name"] == "buena" and ApiKeys(str(tmp_path)).find(key)


def test_domain_checks_require_module_access(panel):
    other = agent(panel, new_key(panel, modules=["estado"], write=True))
    reader = agent(panel, new_key(panel, modules=["dominios"]))
    for path in ("/api/dominios", "/api/dominios/check", "/api/dominios/hosts/1/check"):
        assert other.get(path).status_code == 403
    assert reader.post("/api/dominios/certs/1/renew").status_code == 403


def test_agents_never_renew_certificates(panel):
    """NPM ya renueva solo; un agente en bucle agotaría los intentos de Let's Encrypt."""
    writer = agent(panel, new_key(panel, modules=["dominios"], write=True))
    assert writer.post("/api/dominios/certs/1/renew").status_code == 403


def test_webs_hide_query_strings_from_agents(panel):
    """En los parámetros de una dirección puede ir un token."""
    url = "https://a.example.com/salud?token=secreto"
    assert panel.put("/api/webs/settings", json={"extra": [url]}).json()["sites"][0]["url"] == url
    panel.put("/api/webs/muted", json={"url": url, "muted": True})
    r = agent(panel, new_key(panel, modules=["estado"])).get("/api/webs")
    assert r.status_code == 200 and "secreto" not in r.text
    assert r.json()["sites"][0]["url"] == "https://a.example.com/salud" and r.json()["sites"][0]["muted"] is True
    assert panel.get("/api/webs").json()["sites"][0]["url"] == url
