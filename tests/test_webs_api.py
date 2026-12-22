import json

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
