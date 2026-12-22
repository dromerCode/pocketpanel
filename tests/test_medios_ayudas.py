"""Medios: OpenSubtitles sin clave y nekoBT, que confirma los subtítulos del anime. Los dos vienen apagados."""
import httpx
import pytest

from app.modules.medios.ayudas import AYUDAS, Ayudas, NekoBT, Subtitulos, SubsStremio
from app.modules.medios.opensubtitles import OpenSubtitles, SubsError
from app.modules.medios.parsers import parsear
from app.modules.medios.perfiles import marcar
from app.modules.medios.pool import fusionar
from tests.medios_fakes import H1, H2, H3, Reloj, stream
from tests.test_medios_api import SERIE, con_torrentio, panel  # noqa: F401 — fixture
from tests.test_medios_perfiles import op, opciones

SRT = "1\n00:00:01,000 --> 00:00:02,000\n¿Qué?\n"


def sub(i, lang="spa", release="X.S01E01.1080p-GRP", url=None):
    return {"id": str(i), "lang": lang, "movieReleaseName": release, "url": url or f"https://subs5.strem.io/file/{i}"}


def cliente(resp):
    vistas = []

    def h(r):
        vistas.append(r)
        x = resp(r) if callable(resp) else resp
        if isinstance(x, Exception):
            raise x
        return x if isinstance(x, httpx.Response) else httpx.Response(200, json=x)
    http = httpx.AsyncClient(transport=httpx.MockTransport(h))
    http.vistas = vistas
    return http


# --- OpenSubtitles sin clave --------------------------------------------------------------------------------------

async def test_finds_and_downloads_without_a_key():
    http = cliente(lambda r: httpx.Response(200, text=SRT) if "/file/" in r.url.path else
                   {"subtitles": [sub(1, "eng"), sub(2, "spl"), sub(3, "spn", "Otra.Cosa"), sub(4, "est"), {"id": "x"}, None]})
    s = SubsStremio(http)
    r = await s.buscar("tt0000001", 1, 2, "X.S01E01.1080p-GRP")
    assert r["file_id"] == 3 and r["idioma"] == "es"  # el de España, aunque se parezca menos
    assert await s.bajar(3) == SRT
    assert http.vistas[0].url.path == "/subtitles/series/tt0000001:1:2.json"
    await s.buscar("tt0000001", 1, 2, "")
    assert len(http.vistas) == 2  # la lista se recuerda


async def test_only_downloads_from_its_own_site():
    s = SubsStremio(cliente({"subtitles": [sub(1, url="https://127.0.0.1/x"), sub(2, url="http://subs5.strem.io/x"), sub(3, url="https://xstrem.io/x")]}))
    assert await s.buscar("tt0000001", None, None, "") is None


@pytest.mark.parametrize("resp", [httpx.Response(500), httpx.ConnectError("x"), httpx.Response(200, text="<html>"), []])
async def test_failures_are_told(resp):
    with pytest.raises(SubsError) as e:
        await SubsStremio(cliente(resp)).buscar("tt0000001", None, None, "")
    assert e.value.hasta  # se vuelve a intentar


async def test_the_key_goes_first_and_the_other_covers_for_it(tmp_path):
    ay = Ayudas(str(tmp_path))
    s = Subtitulos(OpenSubtitles(cliente(httpx.Response(403)), "CLAVE"), SubsStremio(cliente(
        lambda r: httpx.Response(200, text=SRT) if "/file/" in r.url.path else {"subtitles": [sub(7)]})), ay)
    assert s.clave is True
    with pytest.raises(SubsError, match="API key"):
        await s.buscar("tt0000001", None, None, "")
    ay.poner("opensubtitles", True)
    r = await s.buscar("tt0000001", None, None, "")
    assert r["file_id"][1] == 7 and await s.bajar(r["file_id"]) == SRT


# --- nekoBT --------------------------------------------------------------------------------------------------------

def neko(h, audio="ja", subs="", fsubs=""):
    return {"infohash": h, "audio_lang": audio, "sub_lang": subs, "fsub_lang": fsubs}


async def test_nekobt_confirms_the_subtitles():
    http = cliente({"data": {"more": False, "results": [neko(H1, "ja,en", "fr-fr", "es-419,pt-br"), neko(H2, subs="en"), neko(H3)]}})
    n = NekoBT(http)
    sabido = await n.de("Título")
    ops = [op("[SubsPlease] X S01", hash=H1), op("X S01 Multi-Subs", hash=H2), op("X S01", hash=H3)]
    n.aplicar(ops, sabido)
    marcar(ops, "vos", "ja")
    assert [(o["grupo"], o["subs_es"], o.get("subs_por")) for o in ops] == [
        ("subs", "si", "nekoBT"), ("sin_subs", "no", "nekoBT"), ("vo", "no_dice", None)]
    await n.de("Título")
    assert len(http.vistas) == 1


@pytest.mark.parametrize("resp", [httpx.Response(500), httpx.ConnectError("x"), {"data": None}, [], {"data": {"results": [None]}}])
async def test_nekobt_down_is_not_a_problem(resp):
    reloj = Reloj()
    n = NekoBT(cliente(resp), reloj)
    assert await n.de("x") == {}


def test_who_looked_inside_the_file_wins_over_the_flags():
    claw = {"infoHash": H1, "behaviorHints": {"folderName": "X S01 Dual"}, "title": "👤 5\n✅ TrueSpec Verified\n🔊 aac · 🇯🇵🇧🇷\n💬 🇺🇸\n💾 1 GB"}
    a = parsear("torrentio", {"streams": [{"infoHash": H1, "title": "X S01 Dual\n👤 1 💾 1 GB ⚙️ x\n🇪🇸 / 🇯🇵"}]}, "series")[0]
    b = parsear("torrentclaw", {"streams": [claw]}, "series")[0]
    o = marcar(fusionar([a, b], ["Torrentio", "TorrentClaw"]), "vos", "ja")[0]
    assert (o["audio"], o["subs_es"], o["subs_por"]) == (["ja", "pt"], "no", "TorrentClaw")


# --- por la API ---------------------------------------------------------------------------------------------------

def test_off_by_default_and_kept(panel, tmp_path):  # noqa: F811
    ver = lambda: {a["id"]: a["activo"] for a in panel.get("/api/medios/proveedores").json()["ayudas"]}  # noqa: E731
    assert ver() == {a["id"]: False for a in AYUDAS}
    q = {"tipo": "series", "id": "tt1748166", "temporada": 1}
    assert panel.get("/api/medios/hay-subtitulos", params=q).json()["activo"] is False
    assert not any("opensubtitles" in v or "nekobt" in v for v in panel.addons.vistas)
    assert panel.put("/api/medios/ayudas/opensubtitles", json={"activo": True}).status_code == 200
    assert ver() == {"opensubtitles": True, "nekobt": False}
    assert panel.put("/api/medios/ayudas/x", json={"activo": True}).status_code == 400
    assert panel.put("/api/medios/ayudas/nekobt", json={"activo": 1}).status_code == 400
    assert Ayudas(str(tmp_path / "data")).on == {"opensubtitles"}
    panel.addons.respuestas["opensubtitles-v3"] = lambda r: httpx.Response(200, json={"subtitles": [sub(1)] if ":1:2" in str(r.url) else []})
    assert panel.get("/api/medios/hay-subtitulos", params=q).json() == {"activo": True, "hay": 1, "de": 3, "solos": True}
    assert panel.get("/api/medios/hay-subtitulos", params={**q, "episodio": 2}).json()["hay"] == 1
    assert panel.get("/api/medios/hay-subtitulos", params={**q, "episodio": 4}).status_code == 404  # sin emitir
    panel.addons.respuestas["opensubtitles-v3"] = 500
    assert panel.get("/api/medios/hay-subtitulos", params={"tipo": "movie", "id": "tt0063350"}).status_code == 502


def test_nekobt_is_only_asked_about_anime(panel):  # noqa: F811
    con_torrentio(panel, [stream(H1, "X.S01E01.1080p")])
    panel.put("/api/medios/ayudas/nekobt", json={"activo": True})
    panel.addons.respuestas["nekobt"] = lambda r: httpx.Response(200, json={"data": {"results": [neko(H1, fsubs="es-es")], "more": False}})
    assert opciones(panel).json()["opciones"][0]["subs_por"] is None
    assert not any("nekobt" in v for v in panel.addons.vistas)
    panel.addons.respuestas["v3-cinemeta"] = lambda r: httpx.Response(200, json={"meta": {
        **SERIE["meta"], "country": "Japan", "genres": ["Animation"]}})
    o = panel.get("/api/medios/opciones", params={"tipo": "series", "id": "tt1748167", "temporada": 1, "episodio": 1}).json()["opciones"][0]
    assert (o["subs_es"], o["subs_por"], o["audio"]) == ("si", "nekoBT", ["ja"])
