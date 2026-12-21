"""Medios por la API: buscar, elegir, mandar a qBittorrent, y lo que no puede hacer una clave de API."""
import time
import types

import anyio.from_thread
import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError, load_config
from app.modules.medios import descargas
from app.modules.medios.cinemeta import Cinemeta, CinemetaError
from app.modules.medios.descargas import Opciones, carpeta, limpio
from app.base.downloads.downloads import DownloadsError, YaEsta
from tests.medios_fakes import H1, H2, Addons, Reloj, opts, stream
from tests.test_modules import client

YML = """
connections:
  qbittorrent: {url: 'http://127.0.0.1:1'}
  telegram: {chat: '7'}
modules:
  medios: {enabled: true, carpeta_peliculas: Pelis, telegram: true, telegram_usuarios: "8, 9"%s}
  terminal: {enabled: true}
"""
SERIE = {"meta": {"name": "Pioneer One", "year": "2010–2011", "videos": [
    {"season": 0, "episode": 1, "name": "Extra"},
    *({"season": 1, "episode": n, "name": f"E{n}", "released": "2010-06-16T08:00:00.000Z"} for n in (2, 1, 3)),
    {"season": 1, "episode": 4, "name": "Futuro", "released": "2999-01-01T00:00:00.000Z"}]}}
PELI = {"meta": {"name": "Night: of the/Living Dead", "year": "1968"}}


def cinemeta(r):
    p = r.url.path
    if p.startswith("/catalog/"):
        t = p.split("/")[2]
        return httpx.Response(200, json={"metas": [
            {"id": f"tt000000{i}", "name": f"{t} {i}", "releaseInfo": "2010–2011"} for i in range(7)] + [{"id": "kitsu:1", "name": "x"}]})
    if p == "/meta/series/tt1748166.json":
        return httpx.Response(200, json=SERIE)
    if p == "/meta/movie/tt0063350.json":
        return httpx.Response(200, json=PELI)
    return httpx.Response(200, json={})


class QBit:
    def __init__(self):
        self.puestos, self.tiene, self.sitio = [], set(), 500 * 1024 ** 3
        self.red = True

    async def con_red(self):
        return self.red

    async def add_magnet(self, magnet, category, savepath, parar=False):
        if magnet in self.tiene:
            raise YaEsta("qBittorrent no lo ha añadido: seguramente ya lo tiene")
        self.tiene.add(magnet)
        self.puestos.append((magnet, category, savepath))

    async def torrents(self, category=None):
        return [{"hash": H1, "name": category}]

    async def libre(self):
        return self.sitio


@pytest.fixture
def panel(tmp_path, monkeypatch):
    addons = Addons(**{"v3-cinemeta": cinemeta, "torrentio": []})
    original = httpx.AsyncClient
    from app.modules.medios import api

    class Cliente(original):  # una clase, no una función: Python < 3.14 evalúa `httpx.AsyncClient | None` al importar
        def __new__(cls, *a, **k):
            return addons.http if "limits" in k else super().__new__(cls)
    monkeypatch.setattr(api.httpx, "AsyncClient", Cliente)
    c = client(tmp_path, YML % "")
    ctx = c.app.state.ctx
    ctx.downloads_qbit = QBit()
    c.addons, c.qbit, c.ctx = addons, ctx.downloads_qbit, ctx
    # Un solo bucle para todas las peticiones, como en el panel: si no, al acabar cada una se cancelan las tareas largas
    with anyio.from_thread.start_blocking_portal(**c.async_backend) as c.portal:
        yield c


def con_torrentio(c, streams):
    c.addons.respuestas["torrentio"] = streams
    p = c.post("/api/medios/proveedores", json={"plantilla": "torrentio"}).json()
    assert c.put(f"/api/medios/proveedores/{p['id']}", json={"activo": True}).json()["activo"] is True
    return p


def espera_tarea(c, tid):
    for _ in range(500):
        j = c.get(f"/api/medios/tareas/{tid}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.02)
    raise AssertionError(j)


# --- títulos ------------------------------------------------------------------------------------------------------

def test_search(panel):
    r = panel.get("/api/medios/buscar", params={"q": " dead ", "tipo": "movie"}).json()["resultados"]
    assert len(r) == 5 and r[0] == {"id": "tt0000000", "tipo": "movie", "titulo": "movie 0", "anio": 2010, "poster": None}
    r = panel.get("/api/medios/buscar", params={"q": "a/b?c"}).json()["resultados"]
    assert len(r) == 10 and [x["tipo"] for x in r[:2]] == ["movie", "series"]
    assert any("search=a%2Fb%3Fc.json" in v for v in panel.addons.vistas)
    assert panel.get("/api/medios/buscar", params={"q": " "}).status_code == 400
    assert panel.get("/api/medios/titulo/movie/..%2Fx").status_code in (400, 404)


def test_popular_titles(panel):
    r = panel.get("/api/medios/populares").json()["resultados"]
    assert [x["titulo"] for x in r[:3]] == ["movie 0", "series 0", "movie 1"] and len(r) == 14
    assert {x["tipo"] for x in panel.get("/api/medios/populares", params={"tipo": "series"}).json()["resultados"]} == {"series"}
    assert panel.get("/api/medios/populares", params={"tipo": "x"}).status_code == 400


def test_seasons_and_episodes(panel):
    t = panel.get("/api/medios/titulo/series/tt1748166").json()
    assert [x["temporada"] for x in t["temporadas"]] == [1, 0]  # los especiales, al final
    assert [(e["episodio"], e["emitido"]) for e in t["temporadas"][0]["episodios"]] == [(1, True), (2, True), (3, True), (4, False)]


async def test_cinemeta_down():
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(CinemetaError, match="503"):
        await Cinemeta(http).buscar("movie", "x")


# --- opciones y descarga ------------------------------------------------------------------------------------------

def test_nothing_enabled_yet(panel):
    r = panel.get("/api/medios/opciones", params={"tipo": "movie", "id": "tt0063350"})
    assert r.status_code == 409 and "ningún proveedor activo" in r.json()["detail"]


def test_movie_end_to_end(panel):
    con_torrentio(panel, [stream(f"{i:040x}", seeds=i) for i in range(1, 9)])
    r = panel.get("/api/medios/opciones", params={"tipo": "movie", "id": "tt0063350"}).json()
    assert r["total"] == 8 and [o["seeds"] for o in r["opciones"]] == [8, 7, 6, 5, 4]
    assert r["opciones"][0]["proveedores"] == ["Torrentio"] and "trackers" not in r["opciones"][0]
    r = panel.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]})
    assert r.status_code == 200
    magnet, cat, ruta = panel.qbit.puestos[0]
    assert magnet.startswith(f"magnet:?xt=urn:btih:{8:040x}&dn=") and cat == "medios"
    assert ruta == "/downloads/Pelis/Night - of the Living Dead (1968)"


def test_only_what_came_out_of_a_search_can_be_added(panel):
    for b in ({}, {"opcion": H1}, {"opcion": None}, {"opcion": ["x"]}, {"magnet": "magnet:?xt=urn:btih:" + H1}):
        assert panel.post("/api/medios/anadir", json=b).status_code == 410
    assert panel.qbit.puestos == []


def test_pack_for_one_episode_needs_confirmation(panel):
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01.1080p", seeds=50)])
    o = panel.get("/api/medios/opciones", params={"tipo": "series", "id": "tt1748166", "temporada": 1, "episodio": 2}).json()["opciones"][0]
    assert o["pack"] == "temporada"
    r = panel.post("/api/medios/anadir", json={"opcion": o["opcion"]})
    assert r.status_code == 409 and "se descargaría entero" in r.json()["detail"] and not panel.qbit.puestos
    assert panel.post("/api/medios/anadir", json={"opcion": o["opcion"], "pack": True}).status_code == 200
    assert panel.qbit.puestos[0][2] == "/downloads/Series/Pioneer One/Season 01"


def test_film_collection_needs_confirmation(panel):
    con_torrentio(panel, [stream(H1, "Horror Collection [27 Movies] 1080p")])
    o = panel.get("/api/medios/opciones", params={"tipo": "movie", "id": "tt0063350"}).json()["opciones"][0]
    r = panel.post("/api/medios/anadir", json={"opcion": o["opcion"]})
    assert r.status_code == 409 and "no solo esa película" in r.json()["detail"] and not panel.qbit.puestos
    assert panel.post("/api/medios/anadir", json={"opcion": o["opcion"], "pack": True}).status_code == 200


def test_whole_season_looks_for_packs_in_the_first_episode(panel):
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E01.1080p", seeds=90), stream(H2, "Pioneer.One.S01-03.1080p", seeds=5)])
    r = panel.get("/api/medios/opciones", params={"tipo": "series", "id": "tt1748166", "temporada": 1}).json()
    assert "tt1748166:1:1.json" in panel.addons.pedidos("torrentio")[0]
    assert [o["pack"] for o in r["opciones"]] == ["varias"]
    assert panel.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]}).status_code == 200  # ya pidió un pack
    assert panel.qbit.puestos[0][2] == "/downloads/Series/Pioneer One"  # varias temporadas: no en la de una


def test_season_episode_by_episode(panel):
    def por_episodio(r):
        n = r.url.path.rsplit(":", 1)[1].split(".")[0]
        ops = {"1": [stream("1" * 40, "P.S01.1080p", 99), stream("2" * 40, "P.S01E01.720p", 9)],
               "2": [stream("3" * 40, "P.S01E02.1080p", 0)], "3": [stream("4" * 40, "P.S01E03.1080p", 4)]}[n]
        return httpx.Response(200, json={"streams": ops})
    con_torrentio(panel, por_episodio)
    tid = panel.post("/api/medios/temporada", json={"id": "tt1748166", "temporada": 1}).json()["tarea"]
    j = espera_tarea(panel, tid)
    assert j["status"] == "ok" and "3 de 3 añadidos" in j["lines"][-1]  # el 4 no se ha emitido
    # Faltan tres: se prefiere el pack, del que se bajarán solo los que faltan. Lo que su nombre no dice se sabrá al abrirlo
    assert [m[20:60] for m, _, _ in panel.qbit.puestos] == ["1" * 40]
    assert panel.post("/api/medios/temporada", json={"id": "tt1748166", "temporada": 9}).status_code == 404


def test_without_qbittorrent_it_says_so(panel):
    con_torrentio(panel, [stream()])
    o = panel.get("/api/medios/opciones", params={"tipo": "movie", "id": "tt0063350"}).json()["opciones"][0]
    panel.ctx.downloads_qbit = None
    for r in (panel.post("/api/medios/anadir", json={"opcion": o["opcion"]}), panel.get("/api/medios/descargas"),
              panel.post("/api/medios/temporada", json={"id": "tt1748166", "temporada": 1})):
        assert r.status_code == 409 and "Conexiones" in r.json()["detail"]


def test_starts_without_qbittorrent(tmp_path):
    c = client(tmp_path, "modules: {medios: {enabled: true}}")
    assert c.get("/api/medios/estado").json()["qbit"] is False
    assert c.get("/api/medios/descargas").status_code == 409


def test_downloads_are_only_this_modules(panel):
    t = panel.get("/api/medios/descargas").json()["titulos"]
    assert len(t) == 1 and t[0]["titulo"] == "Medios" and t[0]["id"] is None and t[0]["descargas"][0]["hash"] == H1


@pytest.mark.parametrize("nombre, bien", [
    ("../../etc/passwd", "etc passwd"), ("Misión: Imposible", "Misión - Imposible"), ("...", "Sin título"),
    ("a\x00b\nc", "a b c"), ("¿Qué?", "¿Qué"), ("Fin.", "Fin")])
def test_folder_names(nombre, bien):
    assert limpio(nombre) == bien and len(limpio("ñ" * 500).encode()) <= 180


def test_folders():
    o = opts(carpeta_base="/d")
    assert carpeta(o, {"tipo": "movie", "titulo": "X", "anio": None}) == "/d/Películas/X"
    assert carpeta(o, {"tipo": "series", "titulo": "X", "anio": 2010}, 12) == "/d/Series/X/Season 12"
    assert carpeta(o, {"tipo": "series", "titulo": "X", "anio": 2010}, 0) == "/d/Series/X/Season 00"


def test_options_expire():
    reloj = Reloj()
    ops = Opciones(reloj)
    cod = ops.guardar({"hash": H1}, {}, None, None)
    assert len(cod) == 12 and ops.get(cod)  # corto: cabe en los 64 bytes de un botón de Telegram
    reloj.t += descargas.TTL
    assert ops.get(cod) is None


# --- proveedores --------------------------------------------------------------------------------------------------

def test_each_service_has_its_switch(panel):
    u = "/api/medios/proveedores"
    assert not any(s["publico"] for s in panel.get(u).json()["servicios"])
    p = panel.post(u, json={"plantilla": "comet"}).json()
    assert p["activo"] is False and next(s for s in panel.get(u).json()["servicios"] if s["id"] == "comet")["publico"] == p["id"]
    assert panel.put(f"{u}/{p['id']}", json={"activo": True}).json()["activo"] is True
    assert panel.delete(f"{u}/{p['id']}").json() == {"ok": True} and panel.get(u).json()["proveedores"] == []


# --- claves de API ------------------------------------------------------------------------------------------------

def bot(panel, **kw):
    k = panel.post("/api/keys", json={"name": "bot", "modules": ["medios"], "write": True, **kw}).json()["key"]
    return TestClient(panel.app, client=("10.0.0.7", 4000), headers={"Authorization": f"Bearer {k}"})


def test_key_can_search_and_add(panel):
    con_torrentio(panel, [stream()])
    b = bot(panel)
    o = b.get("/api/medios/opciones", params={"tipo": "movie", "id": "tt0063350"}).json()["opciones"][0]
    assert b.post("/api/medios/anadir", json={"opcion": o["opcion"]}).status_code == 200
    assert b.get("/api/medios/descargas").status_code == 200 and b.get("/api/medios/estado").status_code == 200
    assert bot(panel, write=False).post("/api/medios/anadir", json={"opcion": o["opcion"]}).status_code == 403


def test_key_cannot_manage_providers(panel):
    pid = con_torrentio(panel, [])["id"]
    b, u = bot(panel), "/api/medios/proveedores"
    for m, p in (("GET", u), ("POST", u), ("PUT", f"{u}/{pid}"), ("DELETE", f"{u}/{pid}"),
                 ("POST", f"{u}/{pid}/probar")):
        assert b.request(m, p, json={} if m != "GET" else None).status_code == 403, (m, p)


# --- manifiesto ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("extra, err", [
    ("carpeta_base: descargas", "ruta absoluta"), ("carpeta_base: /a/../b", "ruta absoluta"), ("carpeta_host: ../b", "ruta absoluta"),
    ("carpeta_series: a/b", "sin barras"), ("carpeta_anime: ..", "sin barras"), ("plantilla: '{serie}'", "plantilla"), ("plantilla: 'a/{serie} S{temporada}E{episodio}'", "plantilla"), ("calidad_max: 1440", "calidad_max"), ("por_minuto: 1000", "entre 1 y 60"), ("idiomas: []", "al menos uno")])
def test_config_is_validated(tmp_path, extra, err):
    p = tmp_path / "c.yml"
    p.write_text(f"modules: {{medios: {{enabled: true, {extra}}}}}")
    with pytest.raises(ConfigError, match=err):
        load_config(str(p), {"PANEL_DATA": str(tmp_path)})


async def test_suggest_folders():
    from app.modules.medios.suggest import suggest
    qb = types.SimpleNamespace(name="qbittorrent", mounts={"/config": "/srv/qb", "/downloads": "/srv/descargas"})

    class Env:
        async def find(self, *w):
            return qb if "qbittorrent" in w else types.SimpleNamespace(name="jellyfin", mounts={"/config": "/srv/jf"})

        async def sh(self, s):
            if "jellyfin.db" in s:
                return "" if "data/data" in s else "yes\n"
            assert "/srv/descargas" in s
            return "Anime\nPeliculas\nSeries\n"
    s = await suggest(Env())
    assert {k: v["value"] for k, v in s.items()} == {"carpeta_base": "/downloads", "carpeta_host": "/srv/descargas",
                                                     "carpeta_peliculas": "Peliculas",
                                                     "carpeta_series": "Series", "carpeta_anime": "Anime", "jellyfin_db": "/srv/jf/data/jellyfin.db"}
