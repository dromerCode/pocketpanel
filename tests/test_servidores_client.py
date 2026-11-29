import httpx
import pytest

from app.modules.servidores.client import NodeClient, NodeError

R = {"url": "http://10.0.0.20:9300", "key": "pp_k", "insecure": False}
SUM = {"api": 1, "name": "servidor-1", "cores": 4, "cpu": 10.0, "mem": {"used": 1, "total": 2}, "disks": [],
       "containers": [], "load": None, "temp": None, "uptime": 5, "sampled": 1}


def cli(handler):
    return NodeClient(transport=httpx.MockTransport(handler))


async def test_summary_sends_bearer_and_builds_url():
    seen = {}

    def h(req):
        seen["url"], seen["auth"] = str(req.url), req.headers.get("authorization")
        return httpx.Response(200, json=SUM)
    assert (await cli(h).summary(R))["name"] == "servidor-1"
    assert seen == {"url": "http://10.0.0.20:9300/api/node/summary", "auth": "Bearer pp_k"}


async def test_summary_keeps_path_prefix():
    seen = {}

    def h(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json=SUM)
    await cli(h).summary({**R, "url": "https://nas.example.com/panel"})
    assert seen["url"] == "https://nas.example.com/panel/api/node/summary"


@pytest.mark.parametrize("resp,kind,text", [
    (httpx.Response(401, json={"detail": "x"}), "auth", "clave incorrecta o revocada"),
    (httpx.Response(403, json={"detail": "x"}), "perm", "la clave es solo de lectura"),
    (httpx.Response(429, json={"detail": "x"}), "limit", "demasiados intentos"),
    (httpx.Response(200, text="<html>login</html>"), "notpanel", "no parece un pocketpanel"),
    (httpx.Response(200, json={"hola": 1}), "notpanel", "no parece un pocketpanel"),
    (httpx.Response(404, text="Not Found"), "notpanel", "no parece un pocketpanel"),
    (httpx.Response(200, json={**SUM, "api": 2}), "version", "versión distinta"),
    (httpx.Response(500, json={"detail": "docker caído"}), "error", "docker caído"),
])
async def test_summary_errors(resp, kind, text):
    with pytest.raises(NodeError) as e:
        await cli(lambda req: resp).summary(R)
    assert e.value.kind == kind and text in str(e.value)


async def test_unreachable_is_down():
    def h(req):
        raise httpx.ConnectError("refused")
    with pytest.raises(NodeError) as e:
        await cli(h).summary(R)
    assert e.value.kind == "down" and "no responde" in str(e.value)


async def test_action_posts_and_maps_403():
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200, json={"ok": True}) if "restart" in req.url.path else httpx.Response(403)
    c = cli(h)
    await c.action(R, "web", "restart")
    assert seen[0] == ("POST", "/api/node/containers/web/restart")
    with pytest.raises(NodeError) as e:
        await c.action(R, "web", "stop")
    assert e.value.kind == "perm"


@pytest.mark.parametrize("name,verb", [("../x", "stop"), ("a/b", "stop"), ("", "stop"), ("web", "rm")])
async def test_action_rejects_bad_name_or_verb_before_sending(name, verb):
    sent = []
    with pytest.raises(NodeError) as e:
        await cli(lambda req: sent.append(req) or httpx.Response(200, json={"ok": True})).action(R, name, verb)
    assert e.value.kind == "error" and sent == []


async def test_panel_without_the_module_is_notpanel():
    with pytest.raises(NodeError) as e:
        await cli(lambda req: httpx.Response(404, json={"detail": "Not Found"})).summary(R)
    assert e.value.kind == "notpanel"
