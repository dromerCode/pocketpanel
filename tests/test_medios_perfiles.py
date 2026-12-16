"""Medios: el idioma original según TMDB, el perfil que toca y en qué orden salen las opciones."""
import json
import logging

import httpx
import pytest

from app.config import ConfigError, load_config
from app.modules.medios.checks import http_checks
from app.modules.medios.parsers import idiomas_del_nombre, parsear
from app.modules.medios.perfiles import clasificar, decidir, marcar
from app.modules.medios.pool import ordenar
from app.modules.medios.tmdb import Tmdb, TmdbError
from app.secrets import save_secrets
from tests.medios_fakes import H1, Reloj, stream
from tests.test_medios_api import con_torrentio, espera_tarea, panel  # noqa: F401 — panel es una fixture

CLAVE = "c1a0e" + "0" * 27
INGLES = ["SubsPlease"]


def tmdb(resp, clave=CLAVE, reloj=None):
    vistas = []

    def h(r):
        vistas.append(r)
        if isinstance(resp, Exception):
            raise resp
        return resp if isinstance(resp, httpx.Response) else httpx.Response(200, json=resp)
    t = Tmdb(httpx.AsyncClient(transport=httpx.MockTransport(h)), clave, clock=reloj or Reloj())
    t.vistas = vistas
    return t


def resultado(lang, generos=(), donde="movie_results"):
    return {"movie_results": [], "tv_results": [], donde: [{"original_language": lang, "genre_ids": list(generos)}]}


# --- TMDB ---------------------------------------------------------------------------------------------------------

async def test_original_language_and_anime():
    t = tmdb(resultado("ja", [16, 10759], "tv_results"))
    assert await t.original("series", "tt0000001") == {"idioma": "ja", "anime": True}
    u = t.vistas[0].url
    assert u.path == "/3/find/tt0000001" and dict(u.params) == {"external_source": "imdb_id", "api_key": CLAVE}
    assert (await tmdb(resultado("en", [16])).original("movie", "tt0000001"))["anime"] is False  # dibujos, no anime
    assert (await tmdb(resultado("cn")).original("movie", "tt0000001"))["idioma"] == "zh"
    # En IMDb es una película y en TMDB una serie: vale igual
    assert (await tmdb(resultado("ko", donde="tv_results")).original("movie", "tt0000001"))["idioma"] == "ko"
    assert await tmdb({"movie_results": [], "tv_results": []}).original("movie", "tt0000001") is None


async def test_read_token_goes_in_the_header():
    t = tmdb(resultado("ja"), clave="eyJ" + "x" * 200)
    await t.original("movie", "tt0000001")
    assert t.vistas[0].headers["authorization"].startswith("Bearer eyJ") and "api_key" not in t.vistas[0].url.params


async def test_it_is_remembered():
    reloj = Reloj()
    t = tmdb(resultado("ja"), reloj=reloj)
    for _ in range(3):
        await t.original("movie", "tt0000001")
    assert len(t.vistas) == 1
    reloj.t += 8 * 86400
    await t.original("movie", "tt0000001")
    assert len(t.vistas) == 2


@pytest.mark.parametrize("resp, msg", [
    (httpx.Response(401, json={"status_code": 7}), "no acepta la clave"), (httpx.Response(429), "HTTP 429"),
    (httpx.Response(200, text="<html>"), "no se entiende"), (httpx.Response(200, json=[]), "HTTP 200"),
    (httpx.ConnectError(f"https://x/?api_key={CLAVE}"), "no responde")])
async def test_errors_never_carry_the_key(resp, msg):
    with pytest.raises(TmdbError, match=msg) as e:
        await tmdb(resp).original("movie", "tt0000001")
    assert CLAVE not in str(e.value) and e.value.__cause__ is None


# --- perfil -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("info, perfil, motivo", [
    ({"idioma": "ko", "anime": False}, "vos", "coreano"), ({"idioma": "en", "anime": False}, "doblaje", "inglés"),
    ({"idioma": "es", "anime": False}, "doblaje", "español"), ({"idioma": "xx", "anime": False}, "doblaje", "xx"),
    (None, "doblaje", "no conoce")])
def test_profile(info, perfil, motivo):
    p, m = decidir(info, ["ja", "ko"])
    assert p == perfil and motivo in m


def test_anime_is_subbed_even_if_japanese_is_not_in_the_list():
    assert decidir({"idioma": "ja", "anime": True}, []) == ("vos", "anime")
    assert decidir({"idioma": "ja", "anime": False}, [])[0] == "doblaje"


# --- qué es cada opción -------------------------------------------------------------------------------------------

def op(nombre, idiomas=None, subs=(), **kw):
    """Una opción tal como sale del parser, con los idiomas del nombre si no se dan."""
    o = parsear("torrentio", {"streams": [stream(H1, nombre)]}, "movie")[0][0]
    return {**o, **({} if idiomas is None else {"idiomas": idiomas}), **({"subs": list(subs)} if subs else {}), **kw}


@pytest.mark.parametrize("nombre, idiomas", [
    ("Peli.2020.Castellano.1080p", ["es"]), ("Peli 2020 [Español Latino]", ["lat"]),
    ("Peli 2020 Dual Latino Castellano", ["es", "lat"]), ("The.Spanish.Apartment.2002.1080p", []),
    ("The English Patient 1996 SPANISH", ["es"]), ("[Castellano] Peli 2020", ["es"]),
    ("Serie S01E01 VOSE 1080p", []), ("[Grupo] Serie - 01 [English Subs]", []), ("Serie.S01.Korean.1080p", ["ko"]),
    ("Serie S01E01 Jap Sub Esp", ["ja"])])
def test_languages_in_the_name(nombre, idiomas):
    assert idiomas_del_nombre(nombre) == idiomas


def test_latino_flagged_as_spanish_is_latino():
    o = parsear("torrentio", {"streams": [{"infoHash": H1, "title": "Peli 2020 Español Latino\n👤 1 💾 1 GB ⚙️ x\n🇪🇸"}]}, "movie")[0][0]
    assert o["idiomas"] == ["lat"]


@pytest.mark.parametrize("o, vo, esperado", [
    (op("X 2020", ["es", "en"]), "en", ("castellano", False)),
    (op("X 2020", ["lat", "en"]), "en", ("latino", False)),
    (op("X 2020 1080p"), "en", ("vo", True)),
    (op("X 2020 VOSE"), "en", ("vo", False)),
    (op("X 2020 MULTi-Subs"), "en", ("vo", None)),
    (op("X 2020", ["ru"]), "en", ("otro", True)),
    (op("X 2020", ["fr"]), "fr", ("vo", True)),
    (op("X 2020"), None, ("vo", True)),
    (op("X 2020", ["pt", "es", "fr", "de", "cs", "da"]), "ja", ("vo", None)),  # tantas banderas: son los subtítulos
    (op("X 2020 Castellano", ["pt", "es", "fr", "de", "cs"]), "en", ("castellano", False)),
    (op("X 2020"), "es", ("vo", False)),  # rodada en español: sin decir el idioma, no necesita nada
])
def test_dubbed_profile(o, vo, esperado):
    assert clasificar(o, "doblaje", vo, INGLES) == esperado


@pytest.mark.parametrize("o, esperado", [
    (op("X S01E01 VOSE"), ("subs", False)), (op("X.S01E01.Sub.Esp.1080p"), ("subs", False)),
    (op("X S01E01", ["ja"], subs=["es"]), ("subs", False)),
    (op("[Grupo] X - 01 [Multi-Subs]"), ("subs", None)), (op("[Grupo] X - 01 (MultiSub)"), ("subs", None)),
    (op("X.S01E01.SPANISH.1080p"), ("subs", None)),         # ¿audio o subtítulos? no lo aclara
    (op("X.S01E01.1080p"), ("vo", True)), (op("X S01E01", ["ja", "en"]), ("vo", True)),
    (op("[SubsPlease] X - 01 (1080p)"), ("solo_ingles", True)),
    (op("[SubsPlease] X - 01 [Multi-Subs]"), ("subs", None)),  # lo que dice el nombre manda sobre la lista
    (op("X S01E01", ["en"]), ("solo_ingles", True)),
    (op("X S01E01 Castellano"), ("doblaje", False)), (op("X S01E01 Latino", ["lat"]), ("doblaje", False)),
    (op("X S01E01 Castellano Japones"), ("vo", True)),      # dual: lleva el audio original
    (op("X S01E01", ["ru"]), ("otro", True)),
    (op("X 1950 1080p", ["pt", "es", "fr", "de", "cs", "da"]), ("subs", None)),
    (op("X 1950 1080p", ["pt", "en", "fr", "de", "cs", "da"]), ("vo", True)),
    (op("[Grupo] X - 01 ~ 12 [1080p][Multiple Subtitle] [ENG][SPA-LA][SPA]", ["en", "es", "fr"]), ("subs", False)),
])
def test_subtitled_profile(o, esperado):
    assert clasificar(o, "vos", "ja", INGLES) == esperado


def test_a_spanish_film_has_no_subtitled_profile():
    r = marcar([op("X 2020", seeds=90), op("X 2020 Castellano", seeds=5)], "vos", "es", [])
    assert [o["grupo"] for o in ordenar(r)] == ["castellano", "vo"]


def nombres(ops, perfil, vo, **kw):
    return [o["nombre"] for o in ordenar(marcar(ops, perfil, vo, INGLES), **kw)]


def test_order_dubbed():
    ops = [op("VO 2020 1080p", seeds=900), op("Lat 2020 Latino 1080p", seeds=50), op("Cas 2020 Castellano 720p", seeds=6),
           op("CasHD 2020 Castellano 1080p", seeds=9), op("Ru 2020 1080p", ["ru"], seeds=999),
           op("Muerta 2020 Castellano 1080p", seeds=0), op("Cine 2020 Castellano HDCAM", seeds=99),
           op("PackCas 2020 Castellano 1080p", seeds=80, pack="temporada")]
    assert [n.split()[0] for n in nombres(ops, "doblaje", "en")] == [
        "CasHD", "Cas", "PackCas", "Lat", "VO", "Ru", "Cine", "Muerta"]


def test_order_subtitled():
    ops = [op("Doblada S01E01 Castellano 1080p", seeds=900), op("[SubsPlease] Ingles - 01 (1080p)", seeds=800),
           op("Sola S01E01 1080p", seeds=20), op("Vose S01E01 VOSE 720p", seeds=7)]
    assert [n.split()[0] for n in nombres(ops, "vos", "ja")] == ["Vose", "Sola", "[SubsPlease]", "Doblada"]


def test_a_pack_only_goes_first_if_it_is_surely_better():
    ops = [op("Suelto S01E01 1080p", seeds=20), op("Quiza S01 1080p Multi-Subs", seeds=99, pack="temporada"),
           op("Seguro S01 1080p VOSE", seeds=9, pack="temporada")]
    assert [n.split()[0] for n in nombres(ops, "vos", "ja")] == ["Seguro", "Suelto", "Quiza"]
    assert [n.split()[0] for n in nombres(ops[1:], "vos", "ja", prefiere_pack=True)] == ["Quiza", "Seguro"]


# --- por la API ---------------------------------------------------------------------------------------------------

@pytest.fixture
def con_clave(tmp_path):
    """Antes que `panel`: la clave se guarda donde la deja el formulario y se lee al arrancar."""
    save_secrets(str(tmp_path / "data"), "medios", {"tmdb_key": CLAVE})


def responde_tmdb(c, resp):
    c.addons.respuestas["api"] = lambda r: resp if isinstance(resp, httpx.Response) else httpx.Response(200, json=resp)


MEZCLA = [stream("1" * 40, "Pioneer.One.S01E01.Castellano.1080p", 90), stream("2" * 40, "Pioneer.One.S01E01.VOSE.1080p", 8),
          stream("3" * 40, "Pioneer.One.S01E01.1080p", 50)]


def opciones(c, **kw):
    return c.get("/api/medios/opciones", params={"tipo": "series", "id": "tt1748166", "temporada": 1, "episodio": 1, **kw})


def test_options_follow_the_profile(con_clave, panel):  # noqa: F811
    con_torrentio(panel, MEZCLA)
    responde_tmdb(panel, resultado("ja", [16], "tv_results"))
    d = opciones(panel).json()
    assert d["perfil"] == {"id": "vos", "manual": False, "motivo": "anime", "idioma_original": "ja"}
    assert [(o["grupo"], o["necesita_subs"]) for o in d["opciones"]] == [("subs", False), ("vo", True), ("doblaje", False)]
    d = opciones(panel, perfil="doblaje").json()
    assert d["perfil"]["id"] == "doblaje" and d["perfil"]["manual"] is True
    assert [o["grupo"] for o in d["opciones"]] == ["castellano", "vo", "vo"]
    assert len(panel.addons.pedidos("torrentio")) == 1  # cambiar de perfil no vuelve a molestar a los proveedores
    assert opciones(panel, perfil="x").status_code == 400
    assert panel.get("/api/medios/titulo/series/tt1748166").json()["perfil"]["id"] == "vos"


def test_without_key_it_still_works(panel):  # noqa: F811
    con_torrentio(panel, MEZCLA)
    d = opciones(panel).json()
    assert d["perfil"]["id"] == "doblaje" and "sin clave de TMDB" in d["perfil"]["motivo"] and len(d["opciones"]) == 3
    assert not any("themoviedb" in v for v in panel.addons.vistas)
    assert opciones(panel, perfil="vos").json()["opciones"][0]["grupo"] == "subs"


def test_bad_key_does_not_stop_the_search(con_clave, panel):  # noqa: F811
    con_torrentio(panel, MEZCLA)
    responde_tmdb(panel, httpx.Response(401, json={}))
    r = opciones(panel)
    assert r.json()["perfil"]["id"] == "doblaje" and len(r.json()["opciones"]) == 3
    assert r.json()["perfil"]["motivo"] == "TMDB no acepta la clave" and CLAVE not in r.text


def test_season_by_episodes_uses_the_profile(panel):  # noqa: F811
    con_torrentio(panel, MEZCLA)
    b = {"id": "tt1748166", "temporada": 1, "perfil": "vos"}
    assert panel.post("/api/medios/temporada", json={**b, "perfil": ["x"]}).status_code == 400
    espera_tarea(panel, panel.post("/api/medios/temporada", json=b).json()["tarea"])
    assert "2" * 40 in panel.qbit.puestos[0][0]


# --- ajustes ------------------------------------------------------------------------------------------------------

def cargar(tmp_path, extra):
    p = tmp_path / "c.yml"
    p.write_text(f"modules: {{medios: {{enabled: true, {extra}}}}}")
    return load_config(str(p), {"PANEL_DATA": str(tmp_path)})


@pytest.mark.parametrize("extra", ["idiomas_vo: [japonés]", "idiomas_vo: [1]", "grupos_solo_ingles: ['']"])
def test_settings_are_validated(tmp_path, extra):
    with pytest.raises(ConfigError):
        cargar(tmp_path, extra)


def test_key_is_never_shown(con_clave, panel):  # noqa: F811
    con_torrentio(panel, MEZCLA)
    responde_tmdb(panel, resultado("ja"))
    for u in ("/api/modules", "/api/medios/estado", "/api/medios/proveedores", "/api/medios/titulo/series/tt1748166"):
        r = panel.get(u)
        assert r.status_code == 200 and CLAVE not in r.text


async def test_check_reports_a_bad_key(caplog):
    caplog.set_level(logging.DEBUG, logger="pocketpanel")

    def h(r):
        return httpx.Response(401) if "themoviedb" in r.url.host else httpx.Response(200, json={"metas": [{"id": "tt0013442", "name": "x"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as http:
        r = await http_checks({"carpeta_base": "/d", "tmdb_key": CLAVE}, http)
        assert [(x["ok"], x["level"]) for x in r] == [(True, "error"), (True, "error"), (False, "warn")]
        assert len(await http_checks({"carpeta_base": "/d"}, http)) == 2
    assert CLAVE not in json.dumps(r) + caplog.text
