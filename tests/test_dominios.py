"""El módulo Dominios: la API sobre un NPM falso, las sugerencias de contenedores y la comprobación de un dominio."""
import asyncio
import datetime
import shutil
import ssl
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.modules.dominios import check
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
    return SimpleNamespace(npm=npm, docker=Docker(), key_notes={}, cfg=SimpleNamespace(panel_port=9300, allowed_hosts="PANEL.example.com.; reserved.example.com"))


@pytest.fixture
def client(ctx, fake):
    from app.modules.dominios.api import setup
    app = FastAPI()
    app.include_router(setup(ctx))
    app.dependency_overrides[auth.require_auth] = lambda: None
    c = TestClient(app)
    c.npm = ctx.npm
    return c


def connect(client):
    client.npm.store("yo@example.com", "bien")
    r = client.get("/api/dominios")
    assert r.status_code == 200
    return r


def test_without_account(client):
    r = client.get("/api/dominios").json()
    assert r == {"connected": False, "hosts": [], "certs": [], "suggestions": [], "panel_port": 9300}


def test_one_host_list_per_refresh(client, fake):
    paths = []
    handler = fake.handler

    def record(req):
        paths.append(req.url.path)
        return handler(req)

    fake.handler = record
    connect(client)
    assert sum(p.endswith("/proxy-hosts") for p in paths) == 1


def test_lists(client, ctx):
    r = connect(client).json()
    assert r["connected"] is True
    assert [h["id"] for h in r["hosts"]] == [2, 7] and r["certs"] and r["suggestions"][0]["container"] == "jellyfin"
    assert "yo@example.com" not in str(r) and "bien" not in str(r)  # la cuenta no sale de Conexiones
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


def test_invalid_saved_account(client, fake):
    connect(client)
    fake.handler = lambda req: httpx.Response(401)
    for r in (client.get("/api/dominios"), client.delete("/api/dominios/hosts/7")):
        assert r.status_code == 400 and "cuenta de NPM" in r.json()["detail"]
        assert "Conexiones" in r.json()["detail"]  # ahí se cambia, desde cualquier módulo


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
    assert {c["id"] for c in r.json()["certs"]} == {3, 5, 9}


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


# --- Comprobar un dominio -----------------------------------------------------------------------------------------

def world(monkeypatch, ips=("203.0.113.5",), days=60, code=200):
    """Lo que vería la comprobación: a dónde apunta, el certificado y lo que contesta (o el error que dé cada uno)."""
    asked = []

    def give(v):
        if isinstance(v, BaseException):
            raise v
        return v

    async def resolve(domain):
        return list(give(ips))

    async def cert_days(domain):
        return give(days)

    async def status(url):
        asked.append(url)
        return give(code)
    for name, fn in (("resolve", resolve), ("cert_days", cert_days), ("status", status)):
        monkeypatch.setattr(check, name, fn)
    return asked


def verify_error(code):
    e = ssl.SSLCertVerificationError("no")
    e.verify_code = code
    return e


@pytest.mark.parametrize("seen, state, last, text", [
    ({}, "ok", "Web", "Contesta (200)"),
    ({"code": 401}, "ok", "Web", "Contesta (401)"),
    ({"ips": ("10.0.0.4",)}, "ok", "DNS", "red privada"),
    ({"ips": OSError("no existe")}, "bad", "DNS", "No apunta a ningún sitio"),
    ({"ips": TimeoutError()}, "bad", "DNS", "No apunta a ningún sitio"),
    ({"days": 9}, "warn", "Certificado", "le quedan 9 días"),
    ({"days": 0}, "warn", "Certificado", "caduca hoy"),
    ({"days": verify_error(10)}, "bad", "Certificado", "ha caducado"),
    ({"days": verify_error(62)}, "bad", "Certificado", "es de otro dominio"),
    ({"days": verify_error(18)}, "bad", "Certificado", "no es de confianza"),
    ({"days": ssl.SSLError("no es TLS")}, "bad", "Certificado", "no por HTTPS"),
    ({"days": ConnectionRefusedError()}, "bad", "Certificado", "No conecta por el puerto 443"),
    ({"code": 502}, "bad", "Web", "http://192.0.2.9:8096 no (error 502)"),
    ({"code": 500}, "warn", "Web", "error suyo"),
    ({"code": httpx.ReadTimeout("lento")}, "bad", "Web", "No contesta"),
])
async def test_check_says_what_is_wrong(monkeypatch, seen, state, last, text):
    world(monkeypatch, **seen)
    r = await check.check_domain("app.example.com", True, "http://192.0.2.9:8096")
    assert r["domain"] == "app.example.com" and r["state"] == state
    assert text in next(s for s in r["steps"] if s["name"] == last)["detail"]


async def test_check_stops_where_it_makes_no_sense_to_go_on(monkeypatch):
    asked = world(monkeypatch, days=ConnectionRefusedError())
    r = await check.check_domain("app.example.com", True, "http://x:1")
    assert [s["name"] for s in r["steps"]] == ["DNS", "Certificado"] and asked == []
    asked = world(monkeypatch, days=verify_error(10))  # con el certificado mal, la web se mira igual
    assert len((await check.check_domain("app.example.com", True, "http://x:1"))["steps"]) == 3 and asked == ["https://app.example.com/"]
    asked = world(monkeypatch)
    r = await check.check_domain("*.example.com", True, "http://x:1")
    assert r["state"] == "warn" and "comodín" in r["steps"][0]["detail"] and asked == []


async def test_check_without_https(monkeypatch):
    asked = world(monkeypatch)
    r = await check.check_domain("app.example.com", False, "http://x:1")
    assert r["state"] == "warn" and asked == ["http://app.example.com/"]


def test_check_api(client, fake, monkeypatch):
    connect(client)
    world(monkeypatch)
    r = client.get("/api/dominios/hosts/7/check")
    assert r.status_code == 200 and [d["domain"] for d in r.json()] == ["a.example.com", "b.example.com"]
    fake.hosts[1]["enabled"] = False
    r = client.get("/api/dominios/hosts/7/check")
    assert r.status_code == 400 and "apagado" in r.json()["detail"]
    assert client.get("/api/dominios/hosts/99/check").status_code == 400


async def test_cert_days_with_a_real_server(tmp_path, monkeypatch):
    """Los códigos de OpenSSL de verdad, con un servidor TLS local: fiable, de otro nombre y de nadie conocido."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    now = datetime.datetime.now(datetime.timezone.utc)
    real = ssl.create_default_context

    async def ask(name, starts, ends, trusted=True):
        key = ec.generate_private_key(ec.SECP256R1())
        who = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
        cert = (x509.CertificateBuilder().subject_name(who).issuer_name(who).public_key(key.public_key())
                .serial_number(1).not_valid_before(now + datetime.timedelta(days=starts))
                .not_valid_after(now + datetime.timedelta(days=ends, hours=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
                .sign(key, hashes.SHA256()))
        pem = tmp_path / "c.pem"
        pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(pem)
        monkeypatch.setattr(check.ssl, "create_default_context", lambda: real(cafile=str(pem) if trusted else None))
        srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0, ssl=server_ctx)
        async with srv:
            return await check.cert_days("localhost", srv.sockets[0].getsockname()[1])

    assert await ask("localhost", -1, 30) == 30
    for args, code in ((("localhost", -9, -2), 10), (("otro.example.com", -1, 30), 62), (("localhost", -1, 30, False), 18)):
        with pytest.raises(ssl.SSLCertVerificationError) as e:
            await ask(*args)
        assert e.value.verify_code == code, args


# --- La interfaz --------------------------------------------------------------------------------------------------

CERTS_JS = r"""
import assert from "node:assert/strict";
import { usable, daysText, certCls } from "./certs.js";
const certs = [{ id: 1, domains: ["*.example.com"], days: 40 }, { id: 2, domains: ["a.example.com"], days: 5 },
               { id: 3, domains: ["a.example.com"], days: -1 }, { id: 4, domains: ["x.example.org"], days: null }];
const ids = (domains, current) => usable(certs, domains, current).map((c) => c.id);
assert.deepEqual(ids(["a.example.com"]), [1, 2]);                    // el caducado no
assert.deepEqual(ids(["a.example.com", "b.example.com"]), [1]);      // tiene que valer para todos
assert.deepEqual(ids(["example.com"]), []);                          // el comodín no cubre el de arriba
assert.deepEqual(ids(["b.a.example.com"]), []);                      // ni dos niveles
assert.deepEqual(ids([]), []);
assert.deepEqual(ids(["x.example.org"]), [4]);
assert.deepEqual(ids(["otro.example.net"], 3), [3]);                 // el que ya tiene, siempre
assert.deepEqual([null, -1, 0, 7].map(daysText), ["sin fecha", "caducado", "caduca hoy", "7 d"]);
assert.deepEqual([null, -1, 3, 14, 15].map(certCls), ["", "bad", "bad", "warn", "ok"]);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="sin node")
def test_which_certificates_are_offered(tmp_path):
    shutil.copy(Path(check.__file__).parent / "web" / "certs.js", tmp_path)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "t.mjs").write_text(CERTS_JS)
    r = subprocess.run(["node", "t.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


def test_reserved_domains(client, fake):
    fake.hosts[1]["domain_names"].append("Panel.example.com")
    assert connect(client).json()["hosts"][1]["protected"]
    path = "/api/dominios/hosts"
    body = {"domains": ["other.example.com"], "forward": "http://192.0.2.9:80"}
    assert client.put(path + "/7", json=body).status_code == 400
    assert client.post(path + "/7/disable").status_code == 400
    assert client.delete(path + "/7").status_code == 400
    fake.hosts[1]["domain_names"].pop()
    body["domains"].append("https://Reserved.example.com/")
    assert client.put(path + "/7", json=body).status_code == 400
    assert client.post(path, json=body).status_code == 400


def test_check_all(client, fake, monkeypatch):
    connect(client)
    fake.calls.clear()
    fake.hosts[0]["domain_names"].extend(["missing.example.com", "*.example.com"])
    fake.hosts[1]["enabled"] = False

    async def resolve(domain):
        return [] if domain.startswith("missing") else ["192.0.2.1"]

    async def days(domain):
        return 60

    async def status(url):
        return 200

    monkeypatch.setattr(check, "resolve", resolve)
    monkeypatch.setattr(check, "cert_days", days)
    monkeypatch.setattr(check, "status", status)
    data = client.get("/api/dominios/check").json()
    assert data["disabled"] == 1
    assert [(r["domain"], r["state"]) for r in data["results"]] == [
        ("missing.example.com", "bad"), ("*.example.com", "warn"), ("archivos.example.com", "ok")]
    assert [s["name"] for s in data["results"][-1]["steps"]] == ["DNS", "Certificado", "Web"]
    assert sum(path.endswith("/proxy-hosts") for _, path, _ in fake.calls) == 1
    fake.hosts[0]["enabled"] = False
    assert client.get("/api/dominios/check").json() == {"disabled": 2, "results": []}


async def test_check_all_limits_concurrency_without_losing_aliases(monkeypatch):
    running = peak = 0

    async def probe(domain, https, forward):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        if domain.startswith("0."):
            raise ValueError()
        return {"domain": domain, "state": "ok", "steps": []}

    monkeypatch.setattr(check, "check_domain", probe)
    names = [f"{i}.example.com" for i in range(check.MAX_DOMAINS + 5)]
    data = await check.check_all([{"enabled": True, "domains": names, "cert_id": 0, "forward": "http://web:80"}])
    assert [r["domain"] for r in data["results"]] == names
    assert data["results"][0]["state"] == "bad"
    assert 1 < peak <= check.MAX_DOMAINS


def test_host_and_certificate_lifecycle(client):
    connect(client)
    hosts = "/api/dominios/hosts"
    body = {"domains": ["web.example.com"], "forward": "http://web:80", "cert": "new"}
    state = client.post(hosts, json=body).json()
    host = next(h for h in state["hosts"] if h["domains"] == body["domains"])
    path = f"{hosts}/{host['id']}"
    cert_path = f"/api/dominios/certs/{host['cert_id']}"

    def certificate(data):
        return next(c for c in data["certs"] if c["id"] == host["cert_id"])

    assert certificate(state)["used_by"] == [host["id"]]
    assert certificate(state)["domains"] == body["domains"]
    assert client.delete(cert_path).status_code == 400
    assert client.post(path + "/disable").status_code == 200
    body.update(cert=host["cert_id"], forward="http://web:8080", websockets=True)
    edited = client.put(path, json=body).json()
    assert {**host, "enabled": False, "forward": body["forward"], "port": 8080, "websockets": True} in edited["hosts"]
    active = client.post(path + "/enable").json()
    assert any(h["id"] == host["id"] and h["enabled"] for h in active["hosts"])
    renewed = client.post(cert_path + "/renew").json()
    assert certificate(renewed)["expires"] > certificate(state)["expires"]
    deleted = client.delete(path).json()
    assert certificate(deleted)["used_by"] == []
    assert client.delete(cert_path).status_code == 200
    final = client.get("/api/dominios").json()
    assert all(h["id"] != host["id"] for h in final["hosts"])
    assert all(c["id"] != host["cert_id"] for c in final["certs"])


def test_failed_writes_leave_state_intact(client, fake):
    before = connect(client).json()
    real = fake.handler

    def reject(req):
        if req.url.path.endswith("/certificates") and req.method == "POST":
            return httpx.Response(500, json={"error": {"message": "Challenge failed"}})
        if req.method == "PUT":
            raise httpx.ReadTimeout("timeout")
        if req.method == "DELETE":
            return httpx.Response(502, text="Bad Gateway")
        return real(req)

    fake.handler = reject
    path = "/api/dominios/hosts"
    body = {"domains": ["web.example.com"], "forward": "http://web:80", "cert": "new"}
    for response, message in [(client.post(path, json=body), "validar el dominio"),
                              (client.put(path + "/7", json={**body, "cert": 0}), "a tiempo"),
                              (client.delete(path + "/7"), "502"),
                              (client.post("/api/dominios/certs/4/renew"), "tipo de certificado")]:
        assert response.status_code == 400 and message in response.json()["detail"]
    assert client.get("/api/dominios").json() == before


@pytest.mark.parametrize("status, hint", [(403, "permisos"), (404, "actualiza"), (500, "registro")])
def test_npm_error_keeps_upstream_details_private(client, fake, status, hint):
    connect(client)
    real = fake.handler

    def reject(req):
        if req.url.path.endswith("/disable"):
            return httpx.Response(status, json={"error": {"message": "already failed: token=private-marker"}})
        return real(req)

    fake.handler = reject
    response = client.post("/api/dominios/hosts/7/disable")
    assert response.status_code == 400
    assert hint in response.json()["detail"]
    assert "private-marker" not in response.text


async def test_invalid_npm_name_is_not_probed(monkeypatch):
    async def unexpected(domain):
        pytest.fail("un nombre no válido no se debe resolver")

    monkeypatch.setattr(check, "resolve", unexpected)
    for name in ("bad.example.com:81", "bad.example.com/path", "not a name"):
        result = await check.check_domain(name, True, "http://web:80")
        assert result["state"] == "bad" and len(result["steps"]) == 1
