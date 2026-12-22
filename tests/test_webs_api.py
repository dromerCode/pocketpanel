import json

import httpx

from tests.test_module_api import make


def test_webs_api(tmp_path):
    c, _, _ = make(tmp_path)
    r = c.get("/api/webs").json()
    assert r == {"sites": [], "settings": {"extra": [], "interval": 5, "cert_warn_days": 14, "muted": [],
                                           "strict_http": False}, "npm": False}
    assert c.put("/api/webs/settings", json={"extra": ["ftp://x"]}).status_code == 400
    assert c.put("/api/webs/settings", json=[]).status_code == 400
    r = c.put("/api/webs/settings", json={"extra": ["https://a.example.com"], "interval": 5, "cert_warn_days": 14})
    assert r.status_code == 200 and r.json()["sites"][0]["source"] == "extra"
    assert c.get("/api/webs").json()["sites"][0]["url"] == "https://a.example.com"


def test_mute_api(tmp_path):
    c, _, _ = make(tmp_path)
    url = "https://a.example.com"
    c.put("/api/webs/settings", json={"extra": [url]})
    r = c.put("/api/webs/muted", json={"url": url, "muted": True})
    assert r.status_code == 200 and r.json()["sites"][0]["muted"] is True
    assert json.loads((tmp_path / "data" / "webs.json").read_text())["muted"] == [url]
    for bad in ({}, {"url": url}, {"url": url, "muted": 1}, {"url": "https://b.example.com", "muted": True}, []):
        assert c.put("/api/webs/muted", json=bad).status_code == 400
    assert c.put("/api/webs/muted", json={"url": url, "muted": False}).json()["sites"][0]["muted"] is False


def test_webs_api_requires_auth(tmp_path):
    c, _, _ = make(tmp_path)
    c.post("/api/logout")
    c.cookies.clear()
    assert c.get("/api/webs").status_code == 401
    assert c.put("/api/webs/settings", json={}).status_code == 401
    assert c.put("/api/webs/muted", json={}).status_code == 401


def test_old_sites_urls_are_migrated_on_start(tmp_path):
    make(tmp_path, "modules:\n  sites: {enabled: true, urls: ['https://a.example.com'], interval: 10}\n")
    data = json.loads((tmp_path / "data" / "webs.json").read_text())
    assert data == {"extra": ["https://a.example.com"], "interval": 10, "cert_warn_days": 14, "muted": [], "strict_http": False}


def test_webs_finds_module_account(tmp_path):
    c, _, _ = make(tmp_path)

    async def source():
        return {"email": "test@example.com", "password": "test"}

    c.app.state.ctx.npm.sources.append(source)
    assert c.get("/api/webs").json()["npm"] is True


def test_npm_hosts_without_front_page_do_not_alert(tmp_path):
    """Al conectar NPM: un host que da 404 en la raíz o pide contraseña se ve con su código y no avisa."""
    c, _, _ = make(tmp_path)
    ctx = c.app.state.ctx
    codes = {"api.example.com": 404, "privada.example.com": 401, "rota.example.com": 502}
    sent = []

    class NPM:
        async def _req(self, method, path, token):
            return [{"domain_names": [d], "enabled": True, "certificate_id": 0} for d in codes]

    async def get():
        return {"email": "test@example.com"}

    async def session():
        return NPM(), "token"

    async def send(title, body, url):
        sent.append(body)

    ctx.npm.get, ctx.npm.session, ctx.push.send = get, session, send
    ctx.webs.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(codes[r.url.host])))
    for _ in range(3):
        r = c.post("/api/webs/check").json()
    assert {s["name"]: (s["ok"], s["status"]) for s in r["sites"]} == {
        "api.example.com": (True, 404), "privada.example.com": (True, 401), "rota.example.com": (False, 502)}
    assert sent == ["rota.example.com no responde (HTTP 502)"]
