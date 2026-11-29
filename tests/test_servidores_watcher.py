import asyncio

from app.modules.servidores.client import NodeError
from app.modules.servidores.watcher import Watcher


class FakeRemotes:
    def __init__(self, items):
        self.items = items

    def all(self):
        return list(self.items)


class FakeClient:
    def __init__(self, script):
        self.script, self.calls = script, []  # id -> lista de resultados (dict o NodeError); el último se repite

    async def summary(self, r):
        self.calls.append(r["id"])
        seq = self.script[r["id"]]
        res = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(res, Exception):
            raise res
        return res


S = {"api": 1, "cpu": 5.0, "cores": 2, "mem": {"used": 1, "total": 2}, "disks": [], "containers": []}


def make(script, items=None, t=None):
    t = t or [1000.0]
    items = items if items is not None else [{"id": k, "name": f"srv-{k}", "url": "http://x", "key": "k",
                                               "open_url": ""} for k in script]

    async def local():
        return S
    w = Watcher(FakeRemotes(items), FakeClient(script), local, lambda: "este", clock=lambda: t[0])
    return w, t


async def test_view_local_first_and_open_url_default():
    w, _ = make({"a": [S]})
    await w.refresh(0)
    v = w.view()
    assert [s["id"] for s in v["servers"]] == ["local", "a"]
    assert v["servers"][0]["local"] is True and v["servers"][1]["open_url"] == "http://x"
    assert v["totals"]["up"] == 2


async def test_two_fails_then_one_alert_and_back():
    w, t = make({"a": [NodeError("down", "no responde"), NodeError("down", "no responde"),
                       NodeError("down", "no responde"), S]})
    assert await w.refresh(0) == []
    notes = await w.refresh(0)
    assert notes == [("srv-a no responde (no responde)", "/#servidores")]
    assert await w.refresh(0) == []
    assert await w.refresh(0) == [("srv-a vuelve a estar en marcha", "/#servidores")]


async def test_keeps_last_good_summary_when_down():
    w, t = make({"a": [S, NodeError("auth", "clave incorrecta o revocada")]})
    await w.refresh(0)
    t[0] = 1010.0
    await w.refresh(0)
    a = w.view()["servers"][1]
    assert a["ok"] is False and a["kind"] == "auth" and a["summary"] == S and a["seen"] == 1000.0


async def test_max_age_shares_one_query():
    w, t = make({"a": [S]})
    await asyncio.gather(w.refresh(4), w.refresh(4))
    assert w.client.calls == ["a"]


async def test_removed_server_disappears_even_mid_query():
    items = [{"id": "a", "name": "a", "url": "http://x", "key": "k", "open_url": ""}]
    w, _ = make({"a": [S]}, items=items)
    await w.refresh(0)
    items.clear()
    assert [s["id"] for s in w.view()["servers"]] == ["local"]


async def test_server_removed_while_its_query_runs_does_not_come_back():
    items = [{"id": "a", "name": "a", "url": "http://x", "key": "k", "open_url": ""}]
    gate = asyncio.Event()

    class Slow(FakeClient):
        async def summary(self, r):
            await gate.wait()
            return S
    w, _ = make({"a": [S]}, items=items)
    w.client = Slow({})
    job = asyncio.create_task(w.refresh(0))
    await asyncio.sleep(0)
    items.clear()
    gate.set()
    await job
    assert "a" not in w.state


async def test_can_touch_comes_from_the_key_permission():
    w, _ = make({"a": [{**S, "perm": "ver"}], "b": [{**S, "perm": "tocar"}], "c": [S]})
    await w.refresh(0)
    rows = {r["id"]: r["can_touch"] for r in w.view()["servers"]}
    assert rows == {"local": True, "a": False, "b": True, "c": None}


async def test_cached_view_does_not_wait_for_a_slow_server():
    gate = asyncio.Event()

    class Slow(FakeClient):
        async def summary(self, r):
            await gate.wait()
            return S
    w, _ = make({"a": [S]})
    w.client = Slow({})
    job = asyncio.create_task(w.refresh(0))       # el monitor preguntando a uno que no contesta
    await asyncio.sleep(0)
    assert await asyncio.wait_for(w.refresh(1e9), 0.5) == []   # la tarjeta de Estado no espera
    assert await asyncio.wait_for(w.refresh(4), 0.5) == []     # ni la vista (fresh=1)
    gate.set()
    await job


async def test_refresh_one_only_asks_that_server():
    w, _ = make({"a": [S], "b": [S]})
    await w.refresh(0)
    w.client.calls.clear()
    await w.refresh_one("b")
    assert w.client.calls == ["b"]
