import pytest
from fastapi.testclient import TestClient

from tests.test_module_api import make

YML = "name: servidor-1\nmodules:\n  servidores: {enabled: true}\n"
SAMPLE = ({"cpu": 12.5, "cores": 4, "mem": {"used": 1, "total": 4}, "load": [0.1, 0.1, 0.1], "temp": 40.0,
           "uptime": 100, "disks": [{"mount": "/", "size": 10, "used": 5, "avail": 5, "pct": 50, "local": True}]}, [])
SVCS = [{"name": "web", "title": "web", "state": "running", "status": "Up", "cpu": 1.0, "mem": 10, "id": "x",
         "up": True, "icon": None, "port": None, "url": None}]


@pytest.fixture
def app(tmp_path):
    c, _, _ = make(tmp_path, YML)
    ctx = c.app.state.ctx

    async def sample(max_age=4):
        return SAMPLE

    async def svcs():
        return SVCS
    acts = []

    async def act(name, verb):
        acts.append((name, verb))
    ctx.sampler.sample = sample
    ctx.services.get = svcs
    ctx.container_action = act
    return c, ctx, acts


def bearer(c, perm="ver"):
    tok = c.post("/api/servidores/keys", json={"name": "principal", "perm": perm}).json()["token"]
    anon = TestClient(c.app)
    anon.headers["Authorization"] = f"Bearer {tok}"
    return anon


def test_node_summary_needs_key(app):
    c, _, _ = app
    anon = TestClient(c.app)
    assert anon.get("/api/node/summary").status_code == 401
    assert c.get("/api/node/summary").status_code == 401   # la cookie NO vale
    s = bearer(c).get("/api/node/summary").json()
    assert s["api"] == 1 and s["name"] == "servidor-1" and s["cores"] == 4 and s["perm"] == "ver"
    assert bearer(c, "tocar").get("/api/node/summary").json()["perm"] == "tocar"
    assert s["containers"] == [{"name": "web", "title": "web", "state": "running", "status": "Up", "cpu": 1.0,
                                "mem": 10}]


def test_node_actions_need_tocar(app):
    c, _, acts = app
    assert bearer(c, "ver").post("/api/node/containers/web/stop").status_code == 403
    t = bearer(c, "tocar")
    assert t.post("/api/node/containers/web/stop").json() == {"ok": True}
    assert t.post("/api/node/containers/web/rm").status_code == 404
    assert acts == [("web", "stop")]


def test_revoked_key_and_rate_limit(app):
    c, _, _ = app
    b = bearer(c)
    kid = c.get("/api/servidores/keys").json()[0]["id"]
    assert c.delete(f"/api/servidores/keys/{kid}").json() == {"ok": True}
    codes = [b.get("/api/node/summary").status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_keys_list_never_shows_hash_or_token(app):
    c, _, _ = app
    bearer(c)
    txt = c.get("/api/servidores/keys").text
    assert "hash" not in txt and "pp_" not in txt


def test_app_routes_need_cookie(app):
    c, _, _ = app
    anon = TestClient(c.app)
    for path in ("/api/servidores", "/api/servidores/remotes", "/api/servidores/keys"):
        assert anon.get(path).status_code == 401


def test_remote_add_tests_first_and_hides_key(app, monkeypatch):
    c, ctx, _ = app
    from app.modules.servidores.client import NodeError

    async def bad(r):
        raise NodeError("auth", "clave incorrecta o revocada")
    monkeypatch.setattr(ctx.servidores_client, "summary", bad)
    body = {"name": "nas", "url": "http://10.0.0.30:9300", "key": "pp_x"}
    r = c.post("/api/servidores/remotes", json=body)
    assert r.status_code == 400 and "clave incorrecta" in r.json()["detail"]
    r = c.post("/api/servidores/remotes", json={**body, "force": True})
    assert r.status_code == 200 and "pp_x" not in r.text and r.json()["has_key"] is True
    assert "pp_x" not in c.get("/api/servidores/remotes").text and "pp_x" not in c.get("/api/servidores").text


def test_remote_test_uses_stored_key_when_empty(app, monkeypatch):
    c, ctx, _ = app
    got = []

    async def ok(r):
        got.append(r["key"])
        return {"api": 1, "name": "nas"}
    monkeypatch.setattr(ctx.servidores_client, "summary", ok)
    rid = c.post("/api/servidores/remotes", json={"name": "nas", "url": "http://10.0.0.30:9300",
                                                  "key": "pp_x"}).json()["id"]
    r = c.post("/api/servidores/remotes/test", json={"id": rid, "url": "http://10.0.0.30:9300", "key": ""}).json()
    assert r == {"ok": True, "name": "nas"} and got[-1] == "pp_x"


def test_edit_move_delete_remote(app, monkeypatch):
    c, ctx, _ = app

    async def ok(r):
        return {"api": 1}
    monkeypatch.setattr(ctx.servidores_client, "summary", ok)
    a = c.post("/api/servidores/remotes", json={"name": "a", "url": "http://10.0.0.2", "key": "k"}).json()["id"]
    b = c.post("/api/servidores/remotes", json={"name": "b", "url": "http://10.0.0.3", "key": "k"}).json()["id"]
    assert c.put(f"/api/servidores/remotes/{a}", json={"name": "a2", "key": ""}).json()["name"] == "a2"
    assert c.put(f"/api/servidores/remotes/{a}", json={"url": "nope"}).status_code == 400
    assert c.post(f"/api/servidores/remotes/{b}/move", json={"delta": -1}).json() == {"ok": True}
    assert [x["name"] for x in c.get("/api/servidores/remotes").json()] == ["b", "a2"]
    assert c.delete(f"/api/servidores/remotes/{a}").json() == {"ok": True}
    assert c.delete(f"/api/servidores/remotes/{a}").status_code == 404


def test_forward_action_validates_name(app, monkeypatch):
    c, ctx, acts = app
    sent = []

    async def ok(r):
        return {"api": 1}

    async def action(r, name, verb):
        sent.append((name, verb))
    monkeypatch.setattr(ctx.servidores_client, "summary", ok)
    monkeypatch.setattr(ctx.servidores_client, "action", action)
    rid = c.post("/api/servidores/remotes", json={"name": "nas", "url": "http://10.0.0.30:9300",
                                                  "key": "pp_x"}).json()["id"]
    assert c.post(f"/api/servidores/{rid}/containers/web/restart").json() == {"ok": True}
    assert c.post(f"/api/servidores/{rid}/containers/..%2Fx/restart").status_code in (400, 404, 405)  # no llega al reenvío
    assert c.post(f"/api/servidores/{rid}/containers/-x/restart").status_code == 400
    assert c.post(f"/api/servidores/{rid}/containers/web/kill").status_code == 404
    assert c.post("/api/servidores/nope/containers/web/start").status_code == 404
    assert c.post("/api/servidores/local/containers/web/start").json() == {"ok": True}
    assert sent == [("web", "restart")] and acts == [("web", "start")]


def test_forward_403_marks_read_only(app, monkeypatch):
    c, ctx, _ = app
    from app.modules.servidores.client import NodeError

    async def ok(r):
        return {"api": 1}

    async def nope(r, name, verb):
        raise NodeError("perm", "la clave es solo de lectura")
    monkeypatch.setattr(ctx.servidores_client, "summary", ok)
    monkeypatch.setattr(ctx.servidores_client, "action", nope)
    rid = c.post("/api/servidores/remotes", json={"name": "nas", "url": "http://10.0.0.30:9300",
                                                  "key": "pp_x"}).json()["id"]
    assert c.post(f"/api/servidores/{rid}/containers/web/stop").status_code == 403
    row = next(s for s in c.get("/api/servidores").json()["servers"] if s["id"] == rid)
    assert row["can_touch"] is False


def test_view_has_local_first(app):
    c, _, _ = app
    v = c.get("/api/servidores?fresh=1").json()
    assert v["servers"][0]["local"] is True and v["servers"][0]["summary"]["cores"] == 4
    assert v["servers"][0]["can_touch"] is True and v["totals"]["up"] == 1


async def test_checks_warns_on_localhost(monkeypatch):
    from app.modules.servidores.checks import http_checks
    monkeypatch.setenv("PANEL_BIND", "127.0.0.1")
    assert (await http_checks({}, None))[0]["ok"] is False
    monkeypatch.setenv("PANEL_BIND", "0.0.0.0")
    assert (await http_checks({}, None))[0]["ok"] is True


def test_probe_reports_form_problems_as_error_kind(app):
    c, _, _ = app
    r = c.post("/api/servidores/remotes/test", json={"url": "http://10.0.0.30:9300", "key": ""}).json()
    assert r["ok"] is False and r["kind"] == "error" and "clave" in r["error"]
    r = c.post("/api/servidores/remotes/test", json={"url": "nope", "key": "pp_x"}).json()
    assert r["ok"] is False and r["kind"] == "error"


def test_bad_keys_from_the_same_ip_do_not_lock_out_a_good_key(app):
    c, _, _ = app
    good = bearer(c)
    bad = TestClient(c.app)
    bad.headers["Authorization"] = "Bearer pp_mala"
    assert [bad.get("/api/node/summary").status_code for _ in range(6)][-1] == 429
    assert good.get("/api/node/summary").status_code == 200


def test_node_auth_runs_on_the_event_loop():
    import asyncio
    import inspect
    from app.modules.servidores import node_api
    src = inspect.getsource(node_api.node_router)
    assert "async def dep" in src  # síncrona iría al threadpool y keys.json se escribiría desde varios hilos
    assert asyncio  # noqa


def test_write_json_survives_concurrent_writers(tmp_path):
    import json
    import threading
    from app.modules.servidores.store import write_json
    p = tmp_path / "x.json"
    errors = []

    def w(i):
        try:
            for _ in range(30):
                write_json(p, [i] * 50)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=w, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == [] and len(json.loads(p.read_text())) == 50
