"""Medios: dar de alta proveedores sin que se escape su config, y preguntarles sin abusar."""
import asyncio
import json
import logging
import os
import stat

import httpx
import pytest

from app.modules.medios.parsers import FORMATOS
from app.modules.medios.pool import Fallo, Pool
from app.modules.medios.proveedores import PLANTILLAS, ProveedorError, Proveedores, separar_url
from tests.medios_fakes import H1, H2, Addons, Reloj, opts, stream

SECRETO = "realdebrid=CLAVE-SECRETA-123"


def armar(tmp_path, addons, reloj=None, **o):
    provs = Proveedores(str(tmp_path))
    reloj = reloj or Reloj()
    return provs, Pool(provs, opts(**o), addons.http, clock=reloj, sleep=reloj.sleep), reloj


def alta(provs, host, **kw):
    p = provs.crear({"url": f"https://{host}.example/manifest.json", "nombre": host, "formato": "torrentio"}, FORMATOS)
    return provs.editar(p["id"], {"activo": True, **kw}, FORMATOS)


# --- alta y secretos ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, base, cfg", [
    ("https://torrentio.strem.fun/manifest.json", "https://torrentio.strem.fun", ""),
    ("stremio://torrentio.strem.fun/providers=yts|sort=seeders/manifest.json", "https://torrentio.strem.fun",
     "providers=yts|sort=seeders"),
    ("https://torrentclaw.com/api/stremio/manifest.json", "https://torrentclaw.com/api/stremio", ""),
    ("https://torrentclaw.com/api/stremio/abc/manifest.json", "https://torrentclaw.com/api/stremio", "abc"),
    ("http://10.0.0.5:7000/eyJhIjoxfQ==/configure", "http://10.0.0.5:7000", "eyJhIjoxfQ=="),
])
def test_split_url(url, base, cfg):
    assert separar_url(url) == (base, cfg)


@pytest.mark.parametrize("url", ["", "ftp://x/y", "https://", "https://u:p@x.example/", "https://x.example/?k=1",
                                 "https://x.example/a/../b", "javascript:alert(1)", "https://x.example:nope/"])
def test_bad_urls(url):
    with pytest.raises(ProveedorError):
        separar_url(url)


def test_nothing_comes_enabled(tmp_path):
    provs = Proveedores(str(tmp_path))
    assert provs.lista == []
    for t in PLANTILLAS:
        assert provs.crear({"plantilla": t["id"]}, FORMATOS)["activo"] is False
        assert t["formato"] in FORMATOS
    assert provs.activos() == []


async def test_config_segment_never_leaves(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # como app/main.py: httpx apunta las URLs enteras
    addons = Addons(x=httpx.ConnectError(f"no llego a https://x.example/{SECRETO}/stream"))
    provs, pool, _ = armar(tmp_path, addons)
    p = provs.crear({"url": f"https://x.example/{SECRETO}/manifest.json"}, FORMATOS)
    provs.editar(p["id"], {"activo": True}, FORMATOS)
    _, quien = await pool.buscar("movie", "tt0063350")
    assert SECRETO.split("=")[1] in addons.vistas[0]  # a quien sí le llega
    visible = json.dumps([provs.vista(p), provs.lista, quien, pool.vista(p), await pool.vigilar(0)]) + caplog.text
    assert "CLAVE-SECRETA" not in visible and provs.vista(p)["config"] is True
    assert "CLAVE-SECRETA" not in (tmp_path / "medios" / "proveedores.json").read_text()
    f = tmp_path / "secrets.json"
    assert "CLAVE-SECRETA" in f.read_text() and stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert Proveedores(str(tmp_path)).url(p, "manifest.json") == f"https://x.example/{SECRETO}/manifest.json"
    provs.quitar(p["id"])
    assert "CLAVE-SECRETA" not in f.read_text()


@pytest.mark.parametrize("b", [{"nombre": ""}, {"nombre": "a\nb"}, {"timeout": 1}, {"timeout": True}, {"prioridad": -1},
                               {"formato": "x"}, {"activo": "sí"}])
def test_edit_validates(tmp_path, b):
    provs = Proveedores(str(tmp_path))
    p = provs.crear({"plantilla": "torrentio"}, FORMATOS)
    with pytest.raises(ProveedorError):
        provs.editar(p["id"], b, FORMATOS)


# --- preguntar ----------------------------------------------------------------------------------------------------

async def test_one_down_does_not_hide_the_rest(tmp_path):
    addons = Addons(a=[stream(H1, seeds=3)], b=500, c=[stream(H1, seeds=8), stream(H2)],
                    d=lambda r: httpx.Response(200, text="<html>"), e=httpx.ReadTimeout("x"))
    provs, pool, _ = armar(tmp_path, addons)
    for h in "abcde":
        alta(provs, h)
    ops, quien = await pool.buscar("movie", "tt0063350")
    assert {o["hash"]: o["seeds"] for o in ops} == {H1: 8, H2: 5}
    assert ops[0]["proveedores"] == ["a", "c"]
    assert {q["nombre"]: q["error"] for q in quien} == {
        "a": None, "c": None, "b": "HTTP 500", "d": "ha contestado algo que no es JSON", "e": "no ha contestado en 8 s"}


async def test_total_timeout_not_per_read(tmp_path):
    class Goteo(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                yield b" "
                await asyncio.sleep(0.01)
    provs, pool, _ = armar(tmp_path, Addons(a=lambda r: httpx.Response(200, stream=Goteo())), timeout=0.1)
    with pytest.raises(Fallo, match="no ha contestado"):
        await pool.streams(alta(provs, "a"), "movie", "tt0063350")


async def test_cache(tmp_path):
    addons = Addons(a=[stream()], b=[])
    provs, pool, reloj = armar(tmp_path, addons, cache_min=12)
    alta(provs, "a"), alta(provs, "b")
    await pool.buscar("movie", "tt0063350")
    _, quien = await pool.buscar("movie", "tt0063350")
    assert len(addons.pedidos("a")) == 1 and quien[0]["cache"] is True
    reloj.t += 3 * 60
    await pool.buscar("movie", "tt0063350")
    assert len(addons.pedidos("a")) == 1 and len(addons.pedidos("b")) == 2  # «nada» se recuerda menos
    reloj.t += 10 * 60
    await pool.buscar("movie", "tt0063350")
    assert len(addons.pedidos("a")) == 2


async def test_same_search_twice_at_once_is_one_request(tmp_path):
    addons = Addons(a=[stream()])
    provs, pool, _ = armar(tmp_path, addons)
    alta(provs, "a")
    r = await asyncio.gather(*(pool.buscar("movie", "tt0063350") for _ in range(5)))
    assert len(addons.pedidos("a")) == 1 and all(len(ops) == 1 for ops, _ in r)


async def test_rate_limit(tmp_path):
    addons = Addons(a=[stream()])
    provs, pool, reloj = armar(tmp_path, addons, por_minuto=2)
    p = alta(provs, "a")
    for i in range(3):
        _, quien = await pool.buscar("movie", f"tt000000{i}")
    assert len(addons.pedidos("a")) == 2 and "tope de 2" in quien[0]["error"] and quien[0]["saltado"]
    assert pool.estado(p["id"]).fallos == 0  # no es culpa suya
    assert "tope de 2" in (await pool.probar(p, "movie", "tt0000009"))["error"]  # «Probar» también cuenta
    t = reloj.t
    _, quien = await pool.buscar("movie", "tt0000002", esperar=True)  # una temporada entera: espera su turno
    assert quien[0]["ok"] and reloj.t - t == pytest.approx(60)


async def test_circuit_breaker(tmp_path):
    addons = Addons(a=500)
    provs, pool, reloj = armar(tmp_path, addons, fallos_max=3, pausa_min=10, comprobar_min=0)
    alta(provs, "a")
    for i in range(5):
        _, quien = await pool.buscar("movie", f"tt000000{i}")
    assert len(addons.pedidos("a")) == 3 and "apartado 10 min" in quien[0]["error"]
    assert await pool.vigilar(reloj.t) == ["a no funciona: HTTP 500"]
    reloj.t += 601
    await pool.buscar("movie", "tt0000007")  # un intento; si falla, otra vez fuera, sin volver a avisar
    await pool.buscar("movie", "tt0000008")
    assert len(addons.pedidos("a")) == 4 and await pool.vigilar(reloj.t) == []
    reloj.t += 601
    addons.respuestas["a"] = [stream()]
    ops, _ = await pool.buscar("movie", "tt0000009")
    assert len(ops) == 1 and await pool.vigilar(reloj.t) == ["a vuelve a contestar"]


async def test_429_stops_at_once(tmp_path):
    addons = Addons(a=httpx.Response(429, headers={"retry-after": "120"}))
    provs, pool, reloj = armar(tmp_path, addons)
    alta(provs, "a")
    await pool.buscar("movie", "tt0000001")
    await pool.buscar("movie", "tt0000002")
    assert len(addons.pedidos("a")) == 1
    reloj.t += 121
    await pool.buscar("movie", "tt0000002")
    assert len(addons.pedidos("a")) == 2


async def test_background_check_only_asks_for_the_manifest(tmp_path):
    addons = Addons(a=[stream()])
    provs, pool, reloj = armar(tmp_path, addons, comprobar_min=15, fallos_max=2)
    p = alta(provs, "a")
    for _ in range(31):  # un cuarto de hora, cada 30 s
        assert await pool.vigilar(reloj.t) == []
        reloj.t += 30
    assert [v.rsplit("/", 1)[1] for v in addons.vistas] == ["manifest.json"] * 2
    addons.respuestas["a"] = 502
    avisos = []
    for _ in range(60):
        avisos += await pool.vigilar(reloj.t)
        reloj.t += 30
    assert avisos == ["a no funciona: HTTP 502"] and pool.vista(p)["ok"] is False
    addons.respuestas["a"] = []
    for _ in range(40):
        avisos += await pool.vigilar(reloj.t)
        reloj.t += 30
    assert avisos[1:] == ["a vuelve a contestar"]


async def test_manifest_ok_does_not_hide_failing_searches(tmp_path):
    addons = Addons(a=lambda r: (
        httpx.Response(200, json={"id": "x"}) if r.url.path == "/manifest.json" else 403))
    provs, pool, reloj = armar(tmp_path, addons, fallos_max=1, pausa_min=1, comprobar_min=1)
    alta(provs, "a")
    await pool.buscar("movie", "tt0000001")
    avisos = []
    for _ in range(10):
        avisos += await pool.vigilar(reloj.t)
        reloj.t += 30
    assert avisos == ["a no funciona: HTTP 403"]


async def test_try_button_counts_useless_streams(tmp_path):
    addons = Addons(a=[stream(H1, "Peli Castellano 1080p"), {"url": "https://debrid.example/1"}])
    provs, pool, _ = armar(tmp_path, addons)
    r = await pool.probar(alta(provs, "a"), "movie", "tt0063350")
    assert (r["ok"], r["streams"], r["con_hash"], r["inutiles"], r["idiomas"]) == (True, 2, 1, 1, ["es"])


async def test_peerflix_moves_to_the_address_that_answers(tmp_path):
    (tmp_path / "medios").mkdir()
    (tmp_path / "medios" / "proveedores.json").write_text(json.dumps([
        {"id": "peerflix", "nombre": "Peerflix", "formato": "peerflix", "base": "https://addon.peerflix.mov", "activo": True, "prioridad": 50,
         "timeout": None}]))
    provs, pool, _ = armar(tmp_path, Addons(peerflix=httpx.Response(404)))
    assert provs.lista[0]["base"] == "https://peerflix.mov"
    _, quien = await pool.buscar("series", "tt1:1:1")
    assert quien[0]["error"] is None, quien  # 404: no tiene nada, no es que falle
