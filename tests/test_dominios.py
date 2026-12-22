"""El módulo Dominios: la API sobre un NPM falso y las sugerencias de contenedores."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.npm import NPM, NPMAccount
from tests.test_files_share import FakeNPM

CONTAINERS = [
    {"Names": ["/jellyfin"], "Image": "jellyfin/jellyfin", "State": "running", "Ports": [{"PrivatePort": 8096, "PublicPort": 8096}]},
    {"Names": ["/web"], "Image": "nginx", "State": "running", "Ports": [{"PrivatePort": 80, "PublicPort": 8799}]},
    {"Names": ["/npm"], "Image": "jc21/nginx-proxy-manager", "State": "running", "Ports": [{"PrivatePort": 81, "PublicPort": 81}]},
    {"Names": ["/pocketpanel"], "Image": "pocketpanel", "State": "running", "Ports": [{"PrivatePort": 9300, "PublicPort": 9300}]},
    {"Names": ["/parado"], "Image": "x", "State": "exited", "Ports": [{"PrivatePort": 1, "PublicPort": 1234}]},
    {"Names": ["/interno"], "Image": "x", "State": "running", "Ports": [{"PrivatePort": 5000}]},
]


def test_suggestions():
    from app.modules.dominios.suggest import suggestions
    hosts = [{"forward": "http://192.0.2.9:8799", "port": 8799}, {"forward": "http://192.0.2.9:80", "port": 80}]
    assert suggestions(CONTAINERS, hosts, 9300) == [
        {"container": "jellyfin", "port": 8096, "forward": "http://192.0.2.9:8096"}]
    assert suggestions(CONTAINERS, [], 9300)[0]["forward"] == ""  # sin hosts no sé la IP
    # un host que lleva al contenedor por su nombre también cuenta
    assert suggestions(CONTAINERS, [*hosts, {"forward": "http://jellyfin:8096", "port": 8096}], 9300) == []


@pytest.fixture
def fake():
    return FakeNPM()


class Docker:
    def __init__(self):
        self.fail = False

    async def containers(self):
        if self.fail:
            raise RuntimeError("sin docker")
        return CONTAINERS


@pytest.fixture
def ctx(tmp_path, fake):
    npm = NPMAccount(str(tmp_path))
    npm.make = lambda api: NPM(api, httpx.AsyncClient(transport=httpx.MockTransport(lambda r: fake.handler(r))))
    return SimpleNamespace(npm=npm, docker=Docker(), cfg=SimpleNamespace(panel_port=9300))


@pytest.fixture
def client(ctx):
    from app.modules.dominios.api import setup
    app = FastAPI()
    app.include_router(setup(ctx))
    app.dependency_overrides[auth.require_auth] = lambda: None
    return TestClient(app)


def connect(client):
    r = client.post("/api/dominios/account", json={"email": "yo@example.com", "password": "bien"})
    assert r.status_code == 200
    return r


def test_without_account(client):
    r = client.get("/api/dominios").json()
    assert r == {"account": None, "hosts": [], "certs": [], "suggestions": [], "panel_port": 9300}


def test_account_and_lists(client, ctx):
    assert client.post("/api/dominios/account", json={"email": "yo@example.com", "password": "mal"}).status_code == 400
    assert client.post("/api/dominios/account", json=["x"]).status_code == 400
    r = connect(client)
    assert r.json()["account"]["email"] == "yo@example.com" and r.json()["warnings"] == []
    r = client.get("/api/dominios").json()
    assert [h["id"] for h in r["hosts"]] == [2, 7] and r["certs"] and r["suggestions"][0]["container"] == "jellyfin"
    assert "password" not in str(r)
    ctx.docker.fail = True  # sin Docker, sin sugerencias, pero lo demás sale
    r = client.get("/api/dominios")
    assert r.status_code == 200 and r.json()["suggestions"] == [] and r.json()["hosts"]


def test_actions(client, fake):
    connect(client)
    r = client.post("/api/dominios/hosts", json={"domains": ["n.example.com"], "forward": "http://192.0.2.9:8096",
                                                 "cert": 0, "websockets": False})
    assert r.status_code == 200 and any(h["domains"] == ["n.example.com"] for h in r.json()["hosts"])
    assert client.post("/api/dominios/hosts", json={"domains": ["x"], "forward": "nope"}).status_code == 400
    for bad in ({"domains": "a.example.com", "forward": "http://192.0.2.9:1"},
                {"domains": ["z.example.com"], "forward": "http://192.0.2.9:1", "cert": True},
                {"domains": ["z.example.com"], "forward": "http://192.0.2.9:1", "websockets": "sí"}, []):
        assert client.post("/api/dominios/hosts", json=bad).status_code == 400
    assert client.put("/api/dominios/hosts/7", json={"domains": ["a.example.com"], "forward": "http://192.0.2.9:81",
                                                     "cert": 0}).status_code == 200
    assert client.put("/api/dominios/hosts/2", json={"domains": ["archivos.example.com"],
                                                     "forward": "http://192.0.2.9:1", "cert": 3}).status_code == 400
    assert client.post("/api/dominios/hosts/7/disable").status_code == 200
    assert client.post("/api/dominios/hosts/7/enable").status_code == 200
    assert client.post("/api/dominios/hosts/7/rarito").status_code == 404
    assert client.post("/api/dominios/certs/3/renew").status_code == 200
    assert client.delete("/api/dominios/certs/3").status_code == 400  # en uso
    assert client.delete("/api/dominios/hosts/7").status_code == 200
    assert [h["id"] for h in fake.hosts] == [2, 8]


def test_panel_host_is_protected(client, fake):
    fake.hosts[1]["forward_port"] = 9300
    connect(client)
    assert client.delete("/api/dominios/hosts/7").status_code == 400
    assert client.post("/api/dominios/hosts/7/disable").status_code == 400
    assert client.put("/api/dominios/hosts/7", json={"domains": ["a.example.com"], "forward": "http://192.0.2.9:81",
                                                     "cert": 0}).status_code == 400
    assert [h["id"] for h in fake.hosts] == [2, 7] and fake.hosts[1]["enabled"]


def test_npm_down_is_400_not_500(client, fake):
    connect(client)

    def down(req):
        raise httpx.ConnectError("refused")
    fake.handler = down
    r = client.get("/api/dominios")
    assert r.status_code == 400 and "NPM" in r.json()["detail"]


def test_odd_npm_answer_is_400(client, fake):
    connect(client)
    real = fake.handler
    fake.handler = lambda req: httpx.Response(200, json=[{"raro": 1}]) if req.url.path.endswith("proxy-hosts") \
        else real(req)
    assert client.get("/api/dominios").status_code == 400


def test_requires_auth(client, ctx):
    client.app.state.cfg = SimpleNamespace(secret="secreto-de-prueba")
    client.app.dependency_overrides.clear()
    assert client.get("/api/dominios").status_code == 401
    assert client.delete("/api/dominios/hosts/7").status_code == 401


@pytest.mark.parametrize("api", ["http://[x:81", "http://192.0.2.9:99999", "http://192.0.2.9:abc", []])
def test_bad_account_address(client, fake, api):
    r = client.post("/api/dominios/account", json={"email": "yo@example.com", "password": "bien", "api": api})
    assert r.status_code == 400 and "NPM" in r.json()["detail"]
    assert not fake.calls


def test_invalid_saved_account(client, fake):
    connect(client)
    fake.handler = lambda req: httpx.Response(401)
    for r in (client.get("/api/dominios"), client.delete("/api/dominios/hosts/7")):
        assert r.status_code == 400 and "cuenta de NPM" in r.json()["detail"]


def test_unmanaged_toggle(client):
    connect(client)
    for verb, enabled in (("disable", False), ("enable", True)):
        r = client.post(f"/api/dominios/hosts/2/{verb}")
        host = next(h for h in r.json()["hosts"] if h["id"] == 2)
        assert not host["managed"] and host["enabled"] is enabled


def test_create_and_delete_cert(client):
    connect(client)
    body = {"domains": ["nuevo.example.com"], "forward": "https://web:443", "cert": "new", "websockets": True}
    r = client.post("/api/dominios/hosts", json=body)
    host = next(h for h in r.json()["hosts"] if h["domains"] == body["domains"])
    assert host["cert_id"] == 9 and host["websockets"]
    assert client.post("/api/dominios/hosts", json=body).status_code == 400
    r = client.delete("/api/dominios/certs/4")
    assert {c["id"] for c in r.json()["certs"]} == {3, 5}


def test_suggestions_by_name_and_most_common_host():
    from app.modules.dominios.suggest import suggestions
    hosts = [{"forward": "http://web:80", "port": 80},
             {"forward": "http://192.0.2.9:3000", "port": 3000},
             {"forward": "https://192.0.2.9:443", "port": 443}]
    assert suggestions(CONTAINERS, hosts, 9300) == [
        {"container": "jellyfin", "port": 8096, "forward": "http://192.0.2.9:8096"}]


def test_malformed_forward_does_not_break_lists(client, fake):
    fake.hosts[0]["forward_host"] = "[x"
    assert connect(client).json()["suggestions"][0]["forward"] == "http://192.0.2.9:8096"
