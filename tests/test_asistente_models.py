import json

import pytest

from app.modules.asistente.models import ModelCache


async def test_cache_refresh_and_fallback(tmp_path):
    c = ModelCache(str(tmp_path / "models.json"), ttl=100)
    calls = []

    async def ok():
        calls.append(1)
        return [{"id": "a", "label": "A", "efforts": []}]

    async def bad():
        raise RuntimeError("sin red")

    assert (await c.get("agy", ok))["models"][0]["id"] == "a"
    await c.get("agy", ok)
    assert len(calls) == 1  # de la caché
    await c.get("agy", ok, refresh=True)
    assert len(calls) == 2
    r = await c.get("agy", bad, refresh=True)
    assert r["models"][0]["id"] == "a" and "sin red" in r["error"]  # lo viejo antes que nada
    assert await c.get("claude", bad) == {"models": [], "error": "RuntimeError: sin red"}
    assert "agy" in json.loads((tmp_path / "models.json").read_text())


async def test_expired_entries_are_fetched_again(tmp_path):
    c = ModelCache(str(tmp_path / "m.json"), ttl=0)
    n = []

    async def ok():
        n.append(1)
        return []

    await c.get("x", ok)
    await c.get("x", ok)
    assert len(n) == 2


async def test_empty_list_is_not_cached(tmp_path):
    from app.modules.asistente.models import ModelCache
    c, answers = ModelCache(str(tmp_path / "m.json")), [[], [{"id": "a", "label": "A"}]]

    async def fetch():
        return answers.pop(0)

    assert (await c.get("agy", fetch))["models"] == []
    assert (await c.get("agy", fetch))["models"] == [{"id": "a", "label": "A"}]


@pytest.mark.asyncio
async def test_forget(tmp_path):
    from app.modules.asistente.models import ModelCache
    c = ModelCache(str(tmp_path / "m.json"))

    async def f():
        return [{"id": "a"}]

    await c.get("opencode", f)
    await c.get("agy", f)
    c.forget("opencode")
    import json
    assert list(json.loads((tmp_path / "m.json").read_text())) == ["agy"]
    c.forget("nada")  # no falla
