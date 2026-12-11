import asyncio
import io
import logging
import os
import signal
import socket
import stat
import time
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from app.modules.files.files import Files
from app.modules.files.share import ShareError, Shares, ShareServer, _HideTokens, parse_listen, public_app
from tests.test_files import LocalFS


class Clock:
    def __init__(self, t=1_800_000_000):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def tree(tmp_path):
    home, secret = tmp_path / "home", tmp_path / "secret"
    for d in (home / "fotos" / "viaje", home / "otra", secret):
        d.mkdir(parents=True)
    (home / "fotos" / "a.jpg").write_bytes(b"\xff\xd8JPEGDATA")
    (home / "fotos" / "viaje" / "b.txt").write_text("hola")
    (home / "fotos" / ".oculto").write_text("no")
    (home / "fotos" / "vacia").mkdir()
    (home / "otra" / "privado.txt").write_text("privado")
    (home / "peli.mp4").write_bytes(b"0123456789")
    (secret / "clave").write_text("no")
    os.symlink(secret, home / "fotos" / "fuera")            # sale de las carpetas permitidas
    os.symlink(home / "otra", home / "fotos" / "al-lado")   # dentro de las permitidas, pero fuera de lo compartido
    return tmp_path


def make(tree, clock=None):
    files = Files(LocalFS(tree / "home"), ["~"])
    shares = Shares(str(tree / "data"), clock=clock or Clock())
    shares.settings["url"] = "https://x.example"  # sin URL pública no se crean enlaces
    return files, shares, TestClient(public_app(files, shares, "secreto"))


# --- ajustes y enlaces ------------------------------------------------------------------------------------------
def test_listen_and_settings(tmp_path):
    assert parse_listen("0.0.0.0:9301") == ("0.0.0.0", 9301)
    assert parse_listen("[::]:9301") == ("::", 9301)
    for bad in ("9301", "localhost:9301", "1.2.3.4:0", "1.2.3.4:70000", "300.1.1.1:80", "[zz]:80"):
        with pytest.raises(ShareError):
            parse_listen(bad)
    s = Shares(str(tmp_path))
    assert s.settings == {"enabled": False, "url": "", "listen": ""}
    with pytest.raises(ShareError):  # encender sin dónde escuchar
        s.set_settings({"enabled": True})
    with pytest.raises(ShareError):
        s.set_settings({"url": "archivos.midominio.com"})
    for bad in ("https://x.example/archivos", "https://x.example:99999", "https://x:abc", "https://[bad"):
        with pytest.raises(ShareError):  # sin ruta (las páginas usan /s/… desde la raíz) y con un puerto posible
            s.set_settings({"url": bad})
    s.set_settings({"url": "https://x.example:8443"})
    s.set_settings({"url": ""})
    assert s.set_settings({"enabled": True, "listen": "0.0.0.0:9301"}) is True  # paso 1: la URL llega en el 4
    with pytest.raises(ShareError, match="URL pública"):
        s.create("/h/a.txt", False)
    s.set_settings({"enabled": False, "listen": ""})
    assert s.set_settings({"enabled": True, "listen": " 0.0.0.0:9301 ", "url": "https://x.example/"}) is True
    assert s.settings == {"enabled": True, "url": "https://x.example", "listen": "0.0.0.0:9301"}
    assert s.set_settings({"url": "https://y.example"}) is False  # la URL no reinicia el servidor
    assert Shares(str(tmp_path)).settings["url"] == "https://y.example"
    assert stat.S_IMODE(os.stat(tmp_path / "shares.json").st_mode) == 0o600


def test_links_expire_and_are_pruned(tmp_path):
    clock = Clock()
    s = Shares(str(tmp_path), clock=clock)
    s.set_settings({"url": "https://x.example"})
    perm = s.create("/h/a.txt", False)
    temp = s.create("/h/fotos", True, expires=3600, password="clave")
    assert perm["url"] == f"https://x.example/s/{perm['token']}" and perm["expires"] is None
    assert temp["password"] is True and "clave" not in (tmp_path / "shares.json").read_text()
    for bad in (30, "3600", True, 11 * 365 * 86400):
        with pytest.raises(ShareError):
            s.create("/h/a.txt", False, expires=bad)
    clock.t += 3601
    assert s.get(temp["token"]) is None and s.get(perm["token"])
    assert {v["token"]: v["expired"] for v in s.list()} == {perm["token"]: False, temp["token"]: True}
    clock.t += 8 * 86400  # una semana después de caducar desaparece de la lista
    assert [v["token"] for v in s.list()] == [perm["token"]]
    s.remove(perm["token"])
    with pytest.raises(KeyError):
        s.remove(perm["token"])
    assert Shares(str(tmp_path)).links == {}


@pytest.mark.parametrize("text", ["{roto", "[]", "null", '{"settings": [], "links": 3}',
                                  '{"links": {"' + "a" * 22 + '": "x", "' + "b" * 22 + '": {"path": 1}}}'])
def test_broken_store_starts_empty(tmp_path, text):
    (tmp_path / "shares.json").write_text(text)
    s = Shares(str(tmp_path))
    assert s.links == {} and s.settings["enabled"] is False and s.list() == []


# --- la web pública ---------------------------------------------------------------------------------------------
def test_file_link(tree):
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "peli.mp4"), False)["token"]
    r = c.get(f"/s/{tok}")
    assert r.status_code == 200 and "peli.mp4" in r.text and "<video" in r.text
    assert r.headers["referrer-policy"] == "no-referrer" and "default-src 'none'" in r.headers["content-security-policy"]
    d = c.get(f"/s/{tok}/dl")
    assert d.content == b"0123456789" and d.headers["content-disposition"].startswith("attachment")
    assert d.headers["content-security-policy"] == "sandbox"
    part = c.get(f"/s/{tok}/dl", params={"inline": 1}, headers={"Range": "bytes=2-4"})
    assert part.status_code == 206 and part.content == b"234" and part.headers["content-type"] == "video/mp4"
    assert shares.links[tok]["hits"] == 1  # solo cuenta la descarga entera, no los trozos del vídeo
    assert c.get(f"/s/{tok}", params={"p": "otra"}).status_code == 404  # un archivo no tiene «dentro»
    assert c.get(f"/s/{tok}/zip").status_code == 404


def test_folder_link_stays_inside(tree):
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "fotos"), True)["token"]
    r = c.get(f"/s/{tok}")
    assert r.status_code == 200
    assert "a.jpg" in r.text and "viaje" in r.text and "vacia" in r.text
    assert ".oculto" not in r.text and "fuera" not in r.text and "al-lado" not in r.text
    assert "b.txt" not in r.text and ">b.txt</a>" in c.get(f"/s/{tok}", params={"p": "viaje"}).text
    assert c.get(f"/s/{tok}/dl", params={"p": "viaje/b.txt"}).content == b"hola"
    for p in (".oculto", "../otra/privado.txt", "viaje/../../otra/privado.txt", "fuera/clave", "al-lado/privado.txt",
              "no-existe", "a.jpg\0"):
        assert c.get(f"/s/{tok}/dl", params={"p": p}).status_code == 404, p
    assert c.get(f"/s/{tok}", params={"p": "al-lado"}).status_code == 404
    os.symlink(tree / "home" / "fotos" / ".oculto", tree / "home" / "fotos" / "visible")  # lleva a algo oculto
    assert c.get(f"/s/{tok}/dl", params={"p": "visible"}).status_code == 404
    # la carpeta entera (o una de dentro) en .zip, sin ocultos ni enlaces
    z = c.get(f"/s/{tok}/zip")
    assert z.headers["content-type"] == "application/zip" and "fotos.zip" in z.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(z.content))
    assert sorted(zf.namelist()) == ["fotos/", "fotos/a.jpg", "fotos/vacia/", "fotos/viaje/", "fotos/viaje/b.txt"]
    assert zf.read("fotos/viaje/b.txt") == b"hola" and zf.testzip() is None
    sub = zipfile.ZipFile(io.BytesIO(c.get(f"/s/{tok}/zip", params={"p": "viaje"}).content))
    assert sub.namelist() == ["viaje/", "viaje/b.txt"]
    # pedir una carpeta en /dl lleva a su .zip
    assert c.get(f"/s/{tok}/dl", params={"p": "viaje"}, follow_redirects=False).headers["location"].endswith("/zip?p=viaje")


def test_shared_folder_replaced_by_a_link_out(tree):
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "otra"), True)["token"]
    os.rename(tree / "home" / "otra", tree / "home" / "otra2")
    os.symlink(tree / "secret", tree / "home" / "otra")  # ahora «otra» lleva fuera de las carpetas permitidas
    assert c.get(f"/s/{tok}").status_code == 404
    assert c.get(f"/s/{tok}/dl", params={"p": "clave"}).status_code == 404


def test_unknown_expired_and_other_paths(tree):
    clock = Clock()
    files, shares, c = make(tree, clock)
    tok = shares.create(str(tree / "home" / "peli.mp4"), False, expires=60)["token"]
    assert c.get(f"/s/{tok}").status_code == 200
    clock.t += 61
    for url in (f"/s/{tok}", f"/s/{tok}/dl", "/s/" + "x" * 24, "/s/corto", "/", "/api/files/list", "/api/me",
                "/s/x/../../api/me"):
        r = c.get(url)
        assert r.status_code == 404 and "no existe o ha caducado" in r.text, url
    assert c.get("/robots.txt").text.startswith("User-agent: *\nDisallow: /")
    os.remove(tree / "home" / "fotos" / "a.jpg")
    gone = shares.create(str(tree / "home" / "fotos" / "a.jpg"), False)["token"]
    assert c.get(f"/s/{gone}").status_code == 404  # el archivo ya no existe


def test_password(tree):
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "fotos"), True, password="ábrete")["token"]
    lock = c.get(f"/s/{tok}")
    assert lock.status_code == 200 and 'type="password"' in lock.text and "a.jpg" not in lock.text
    assert c.get(f"/s/{tok}/dl", params={"p": "a.jpg"}, follow_redirects=False).status_code == 303
    assert c.get(f"/s/{tok}/zip", follow_redirects=False).status_code == 303
    assert c.post(f"/s/{tok}", data={"password": "mal"}).status_code == 401
    ok = c.post(f"/s/{tok}", data={"password": "ábrete"}, follow_redirects=False)
    assert ok.status_code == 303 and "httponly" in ok.headers["set-cookie"].lower()
    assert f"Path=/s/{tok};" in ok.headers["set-cookie"]
    assert "a.jpg" in c.get(f"/s/{tok}").text
    assert c.get(f"/s/{tok}/dl", params={"p": "a.jpg"}).content == b"\xff\xd8JPEGDATA"
    # la cookie de un enlace no abre otro
    other = shares.create(str(tree / "home" / "peli.mp4"), False, password="ábrete")["token"]
    assert 'type="password"' in c.get(f"/s/{other}").text
    # demasiados intentos fallidos: espera
    c2 = TestClient(c.app)
    codes = [c2.post(f"/s/{other}", data={"password": "no"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    assert c2.post(f"/s/{other}", data={"password": "ábrete"}).status_code == 429
    assert c2.post(f"/s/{tok}", data={"password": "ábrete"}, follow_redirects=False).status_code == 303  # otro enlace
    assert c2.post(f"/s/{tok}", content=b"password=" + b"x" * 5000,
                   headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 413
    # una cookie rara no tira nada
    c3 = TestClient(c.app)
    assert 'type="password"' in c3.get(f"/s/{tok}", headers={b"cookie": "pp_share=ñé".encode("latin-1")}).text


def test_names_are_escaped(tree):
    files, shares, c = make(tree)
    (tree / "home" / "fotos" / "<img src=x onerror=alert(1)>.txt").write_text("x")
    tok = shares.create(str(tree / "home" / "fotos"), True)["token"]
    r = c.get(f"/s/{tok}")
    assert "<img src=x" not in r.text and "&lt;img src=x onerror=alert(1)&gt;.txt" in r.text


def test_names_in_headers_have_no_line_breaks():
    from app.modules.files.respond import disposition
    d = disposition("attachment", "a\r\nSet-Cookie: x=1.txt")
    assert "\r" not in d and "\n" not in d and "Set-Cookie" in d  # el nombre sigue, sin saltos de línea


def test_busy_zips(tree, monkeypatch):
    from app.modules.files import share
    monkeypatch.setattr(share, "MAX_ZIPS", 0)
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "fotos"), True)["token"]
    assert c.get(f"/s/{tok}/zip").status_code == 503
    whole = c.get(f"/s/{tok}/dl", params={"p": "a.jpg"}, headers={"Range": "bytes=-"})
    assert whole.status_code == 200 and whole.content == b"\xff\xd8JPEGDATA"


def test_access_log_hides_tokens():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:5", "GET", "/s/abcdefghijklmnopqrstuvwx/dl?p=a", "1.1", 200), None)
    _HideTokens().filter(rec)
    assert rec.getMessage() == '1.2.3.4:5 - "GET /s/…/dl?p=a HTTP/1.1" 200'


# --- el servidor en su puerto -----------------------------------------------------------------------------------
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def get_soon(h, url):
    for _ in range(100):
        try:
            return await h.get(url)
        except httpx.ConnectError:
            await asyncio.sleep(0.05)
    raise AssertionError(f"no contesta: {url}")


async def test_bad_listen_does_not_raise(tree, monkeypatch):
    from app.modules.files import share
    files, shares, c = make(tree)
    shares.settings.update(enabled=True, listen="[::1]:9301", url="https://x.example")

    def no_ipv6(*a, **kw):
        raise OSError(97, "Address family not supported by protocol")
    monkeypatch.setattr(share.socket, "socket", no_ipv6)  # un equipo sin IPv6: no tira el panel
    server = ShareServer(c.app, shares)
    await server.start()
    assert not server.status()["running"] and server.status()["error"]
    await server.stop()


async def test_server_serves_only_links_and_stops(tree):
    files, shares, c = make(tree)
    tok = shares.create(str(tree / "home" / "peli.mp4"), False)["token"]
    port = free_port()
    server = ShareServer(c.app, shares)
    await server.start()  # apagado: no hace nada
    assert server.status() == {"running": False, "listen": "", "error": None}
    handler = signal.getsignal(signal.SIGTERM)
    shares.set_settings({"enabled": True, "listen": f"127.0.0.1:{port}", "url": "https://x.example"})
    await server.start()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as h:
            r = await get_soon(h, f"/s/{tok}/dl")
            assert r.content == b"0123456789" and "server" not in r.headers
            assert (await h.get("/api/me")).status_code == 404
        assert server.status()["running"] and signal.getsignal(signal.SIGTERM) == handler  # no toca las señales
        # otro en el mismo puerto: no arranca, lo dice y no tira nada
        other = ShareServer(c.app, shares)
        await other.start()
        assert not other.status()["running"] and "no se puede escuchar" in other.status()["error"]
    finally:
        await server.stop()
    assert not server.status()["running"]
    with pytest.raises(httpx.ConnectError):
        async with httpx.AsyncClient() as h:
            await h.get(f"http://127.0.0.1:{port}/s/{tok}")


# --- la API del panel -------------------------------------------------------------------------------------------
@pytest.fixture
def api(tree, monkeypatch):
    from app.modules.files import api as files_api
    monkeypatch.setattr(files_api, "SftpFS", lambda ssh: LocalFS(tree / "home"))
    from tests.test_modules import client
    (tree / "app").mkdir()
    with client(tree / "app", "modules:\n  files:\n    enabled: true\n") as c:
        yield c


def test_panel_api(api, tree):
    home = tree / "home"
    v = api.get("/api/files/shares").json()
    assert v["settings"]["enabled"] is False and v["links"] == [] and v["status"]["running"] is False
    r = api.post("/api/files/shares", json={"path": str(home / "peli.mp4")})
    assert r.status_code == 400 and "apagado" in r.json()["detail"]
    assert api.put("/api/files/shares/settings", json={"enabled": True}).status_code == 400
    port = free_port()
    v = api.put("/api/files/shares/settings",
                json={"enabled": True, "listen": f"127.0.0.1:{port}", "url": "https://x.example"}).json()
    assert v["status"]["running"] and v["status"]["listen"] == f"127.0.0.1:{port}"
    assert api.post("/api/files/shares", json={"path": str(tree / "secret" / "clave")}).status_code == 400
    assert api.post("/api/files/shares", json={"path": str(home / "nada")}).status_code == 404
    assert api.post("/api/files/shares", json={"path": str(home / "peli.mp4"), "expires": 5}).status_code == 400
    link = api.post("/api/files/shares", json={"path": str(home / "fotos"), "expires": 3600, "password": "x"}).json()
    assert link["dir"] and link["password"] and link["url"].startswith("https://x.example/s/")
    for _ in range(100):  # de verdad, en su puerto
        try:
            assert httpx.get(f"http://127.0.0.1:{port}/s/{link['token']}").status_code == 200
            break
        except httpx.ConnectError:
            time.sleep(0.05)
    else:
        raise AssertionError("el servidor de enlaces no contesta")
    assert [x["token"] for x in api.get("/api/files/shares").json()["links"]] == [link["token"]]
    assert api.delete(f"/api/files/shares/{link['token']}").status_code == 200
    assert api.delete(f"/api/files/shares/{link['token']}").status_code == 404
    v = api.put("/api/files/shares/settings", json={"enabled": False}).json()
    assert not v["status"]["running"]
    # sin sesión, nada
    api.cookies.clear()
    assert api.get("/api/files/shares").status_code == 401
    assert api.put("/api/files/shares/settings", json={"enabled": True}).status_code == 401


def test_starts_with_the_panel_when_on(tree, monkeypatch):
    """Encendido en data/shares.json: arranca con el panel (lifespan) y se para con él."""
    from app.modules.files import api as files_api
    monkeypatch.setattr(files_api, "SftpFS", lambda ssh: LocalFS(tree / "home"))
    from tests.test_modules import client
    (tree / "app").mkdir()
    port = free_port()
    s = Shares(str(tree / "app" / "data"))
    s.set_settings({"enabled": True, "listen": f"127.0.0.1:{port}", "url": "https://x.example"})
    tok = s.create(str(tree / "home" / "peli.mp4"), False)["token"]
    with client(tree / "app", "modules:\n  files:\n    enabled: true\n") as c:
        assert c.get("/api/files/shares").json()["status"]["running"]
        for _ in range(100):
            try:
                assert httpx.get(f"http://127.0.0.1:{port}/s/{tok}/dl").content == b"0123456789"
                break
            except httpx.ConnectError:
                time.sleep(0.05)
        else:
            raise AssertionError("no contesta")
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{port}/s/{tok}")


def test_firewall_hint_only_with_ufw_and_a_proxy_in_docker():
    from app.modules.files.share import firewall_hint, proxies_in_docker
    containers = [
        {"Names": ["/nginxproxymanager"], "Image": "f44e23f5e4d7", "State": "running",
         "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.3"}}}},
        {"Names": ["/caddy"], "Image": "caddy:2", "State": "exited",
         "NetworkSettings": {"Networks": {"bridge": {"IPAddress": ""}}}},
        {"Names": ["/jellyfin"], "Image": "linuxserver/jellyfin", "State": "running",
         "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.4"}}}},
        {"Names": ["/web"], "Image": "jc21/nginx-proxy-manager:2", "State": "running",
         "NetworkSettings": {"Networks": {"host": {"IPAddress": ""}}}},  # en la red del host: no le hace falta
    ]
    found = proxies_in_docker(containers)
    assert found == [{"name": "nginxproxymanager", "ip": "172.17.0.3", "gateway": ""}]
    hint = firewall_hint(True, found, "172.17.0.1:9301")
    assert hint["port"] == 9301 and hint["command"] == (
        "sudo ufw allow from 172.17.0.3 to any port 9301 proto tcp comment 'PocketPanel: enlaces (nginxproxymanager)'")
    assert firewall_hint(False, found, "172.17.0.1:9301") is None
    assert firewall_hint(True, [], "172.17.0.1:9301") is None
    assert firewall_hint(True, found, "") is None


def test_panel_api_guide(api):
    ctx = api.app.state.ctx

    async def broken(*a, **kw):
        raise ConnectionError("sin Docker ni SSH")
    ctx.docker.containers = broken
    ctx.ssh.run = broken
    # sin SSH ni Docker la guía sale sin pistas, pero sale; y solo si se pide (Archivos no pregunta a Docker siempre)
    assert "guide" not in api.get("/api/files/shares").json()
    g = api.put("/api/files/shares/settings", json={"listen": "0.0.0.0:9301"}).json()["guide"]
    assert g == {"ufw": False, "proxies": [], "suggest_listen": "0.0.0.0:9301",
                 "forward": "http://<IP de este servidor>:9301", "firewall": None}

    async def npm():
        return [{"Names": ["/proxy"], "Image": "jc21/nginx-proxy-manager", "State": "running",
                 "Ports": [{"PublicPort": 443}],
                 "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.3", "Gateway": "172.17.0.1"}}}}]

    async def ufw(cmd, **kw):
        return "on\n"
    ctx.docker.containers, ctx.ssh.run = npm, ufw
    g = api.get("/api/files/shares", params={"guide": 1}).json()["guide"]
    assert g["suggest_listen"] == "172.17.0.1:9301" and g["forward"] == "http://172.17.0.1:9301"
    assert g["firewall"]["command"].startswith("sudo ufw allow from 172.17.0.3 to any port 9301 proto tcp")
    # comprobar: apagado da 400 (con el mensaje), no 500
    r = api.post("/api/files/shares/check")
    assert r.status_code == 400 and "paso 1" in r.json()["detail"]


def test_proxies_prefer_the_ones_publishing_web_ports():
    from app.modules.files.share import proxies_in_docker

    def c(name, ports, ip):
        return {"Names": [f"/{name}"], "Image": "x", "State": "running", "Ports": ports,
                "NetworkSettings": {"Networks": {"n": {"IPAddress": ip, "Gateway": "10.0.0.1"}}}}
    both = [c("npm-tools", [], "10.0.0.5"), c("caddy", [{"PublicPort": 443}, {"PublicPort": 80}], "10.0.0.6")]
    assert proxies_in_docker(both) == [{"name": "caddy", "ip": "10.0.0.6", "gateway": "10.0.0.1"}]
    assert proxies_in_docker(both[:1]) == [{"name": "npm-tools", "ip": "10.0.0.5", "gateway": "10.0.0.1"}]


async def test_check_overlapping_and_stale(tree):
    from app.modules.files.share import check_public
    files, shares, c = make(tree)
    shares.settings.update(enabled=True, listen="127.0.0.1:9301")
    gate = asyncio.Event()

    class Slow(FakeHTTP):
        async def get(self, url):
            await gate.wait()
            return await super().get(url)
    first = asyncio.create_task(check_public(shares, Slow(c.app)))
    await asyncio.sleep(0)
    second = await check_public(shares, FakeHTTP(c.app))  # mientras la otra espera: cada una con su código
    gate.set()
    assert second["ok"] and (await first)["ok"] and shares.challenges == set()
    # si cambian los ajustes mientras se comprueba, el resultado no se guarda
    gate.clear()
    shares.check = None
    late = asyncio.create_task(check_public(shares, Slow(c.app)))
    await asyncio.sleep(0)
    shares.settings["listen"] = "127.0.0.1:9302"
    gate.set()
    assert (await late)["ok"] and shares.check is None


def test_forward_target():
    from app.modules.files.share import forward_target
    npm = [{"name": "npm", "ip": "172.17.0.3", "gateway": "172.17.0.1"}]
    assert forward_target("0.0.0.0:9301", npm) == "http://172.17.0.1:9301"
    assert forward_target("192.0.2.5:9301", npm) == "http://192.0.2.5:9301"
    assert forward_target("[::]:9301", []) == "http://<IP de este servidor>:9301"


class FakeHTTP:
    """Hace de internet: lleva la petición a `app` (lo que habría detrás del proxy) o falla como se le diga."""

    def __init__(self, app=None, status=None, error=None):
        self.app, self.status, self.error, self.urls = app, status, error, []

    async def get(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        if self.status:
            return httpx.Response(self.status, text="otra cosa")
        path = "/" + url.split("/", 3)[3]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://t") as c:
            return await c.get(path)


async def test_check_public_end_to_end(tree):
    from app.modules.files.share import check_public
    files, shares, c = make(tree)
    shares.settings.update(enabled=False)
    with pytest.raises(ShareError):  # apagado: nada que comprobar
        await check_public(shares, FakeHTTP(c.app))
    shares.settings.update(enabled=True, listen="127.0.0.1:9301")
    fake = FakeHTTP(c.app)
    r = await check_public(shares, fake)
    assert r["ok"] and fake.urls[0].startswith("https://x.example/.well-known/pocketpanel-share/")
    assert shares.challenges == set() and Shares(str(tree / "data")).check["ok"]  # se guarda
    # el código no sirve dos veces, ni uno inventado: contesta como un enlace que no existe
    assert c.get("/" + fake.urls[0].split("/", 3)[3]).status_code == 404
    assert c.get("/.well-known/pocketpanel-share/inventado").status_code == 404
    # lo que dice cuando falla
    cases = [(FakeHTTP(status=502), "cortafuegos"), (FakeHTTP(status=403), "lista de acceso"),
             (FakeHTTP(status=200), "otra cosa"), (FakeHTTP(error=httpx.ReadTimeout("t")), "a tiempo"),
             (FakeHTTP(error=httpx.ConnectError("[Errno -2] Name or service not known")), "DNS"),
             (FakeHTTP(error=httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")), "certificado"),
             (FakeHTTP(error=httpx.ConnectError("Connection refused")), "443")]
    for fake, words in cases:
        r = await check_public(shares, fake)
        assert not r["ok"] and words in r["detail"], (words, r["detail"])
    # cambiar la URL obliga a comprobar otra vez
    shares.set_settings({"url": "https://y.example"})
    assert shares.check is None
