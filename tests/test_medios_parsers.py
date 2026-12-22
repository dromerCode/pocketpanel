"""Medios: lo que contesta cada addon (muestras de verdad, de una serie con licencia Creative Commons) → opciones."""
import pytest

from tests.medios_gustos import GUSTOS
from app.modules.medios.parsers import FORMATOS, calidad, es_pack, parsear, trackers
from app.modules.medios.pool import fusionar, ordenar

A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
GB, MB = 1024 ** 3, 1024 ** 2


def uno(formato, stream, tipo="series"):
    ops, inutiles = parsear(formato, {"streams": [{"infoHash": A, **stream}]}, tipo)
    assert inutiles == 0 and len(ops) == 1
    return ops[0]


def test_torrentio_pack():
    o = uno("torrentio", {
        "name": "Torrentio\n720p", "infoHash": A.upper(),
        "title": "Pioneer One 2010 Season 1 Complete REDUX 720p x264 [i c]\nPioneer One - S01E01 - Earthfall.mkv\n"
                 "👤 10 💾 414.25 MB ⚙️ TorrentGalaxy\n🇬🇧 / 🇪🇸",
        "behaviorHints": {"filename": "Pioneer One - S01E01 - Earthfall.mkv"}})
    assert o["hash"] == A and o["pack"] == "temporada" and o["calidad"] == "720p"
    assert o["nombre"] == "Pioneer One 2010 Season 1 Complete REDUX 720p x264 [i c]"
    assert (o["seeds"], o["fuente"], o["idiomas"]) == (10, "TorrentGalaxy", ["en", "es"])
    assert o["tamano"] == int(414.25 * MB) and o["tamano_de"] == "archivo"  # el del episodio, no el del pack


def test_spanish_flag_from_subtitles_is_not_spanish_audio():
    o = uno("torrentio", {"title": "Pioneer.One.S01E01.REFIX.Sub.Esp.SC.avi\n👤 0 💾 349 MB ⚙️ ThePirateBay\n🇪🇸"})
    assert o["idiomas"] == [] and o["subs"] == ["es"] and o["pack"] is None and o["seeds"] == 0


def test_comet():
    o = uno("comet", {
        "name": "[TORRENT🧲] Comet 720p",
        "description": "📄 Pioneer.One.S01E01.REDUX.x264-VODO.mkv\n📹 avc\n🏷️ VODO\n👤 3 💾 1.1 GB 🔎 StremThru|Knaben\n🇷🇺",
        "behaviorHints": {"filename": "Pioneer.One.S01E01.REDUX.x264-VODO.mkv", "videoSize": 1181272133},
        "sources": ["dht:" + A, "tracker:udp://t.example:1337/announce"]})
    assert o["nombre"] == "Pioneer.One.S01E01.REDUX.x264-VODO.mkv" and o["fuente"] == "StremThru|Knaben"
    assert o["tamano"] == 1181272133 and o["seeds"] == 3 and o["idiomas"] == ["ru"]
    assert o["calidad"] == "720p"  # el archivo no lo dice: de la etiqueta
    assert o["trackers"] == ["udp://t.example:1337/announce"]


def test_comet_without_seeds_is_unknown_not_zero():
    assert uno("comet", {"description": "📄 X.S01E01.mkv\n💾 1.1 GB 🔎 StremThru"})["seeds"] is None


def test_peerflix():
    o = uno("peerflix", {
        "name": "Peerflix 4K", "title": "Una película [4K][Castellano AC3 5.1-Ingles AC3 5.1+Subs]\npeli.4k.mkv\n🇪🇸\n"
                                        "  👤 3 💾 55.39 GB 🌐 UnaWeb"}, "movie")
    assert o["archivo"] == "peli.4k.mkv" and o["fuente"] == "UnaWeb" and o["calidad"] == "2160p"
    assert o["idiomas"] == ["es", "en"] and o["pack"] is None


def test_torrentclaw_audio_subs_and_pack():
    o = uno("torrentclaw", {
        "name": "🌐 720p", "title": "🟠 43/100 · 👤 5\n✅ TrueSpec Verified\n🔊 aac · 2.0 · 🇺🇸\n💬 🇩🇪🇪🇸 +2\n💾 7.4 GB\n🏷️ VODO",
        "behaviorHints": {"filename": "Pioneer.One.S01E01.720p.x264-VODO.mkv",
                          "folderName": "Pioneer.One.SEASON1.720p.x264-VODO", "videoSize": 1181272133}})
    assert o["nombre"] == "Pioneer.One.SEASON1.720p.x264-VODO" and o["pack"] == "temporada"
    assert o["idiomas"] == ["en"] and o["subs"] == ["de", "es"]
    assert o["tamano"] == int(7.4 * GB) and o["tamano_de"] == "torrent"


def test_mediafusion_default_template():
    o = uno("mediafusion", {
        "name": "MediaFusion 🧲 1080p", "description": "📺 WEB-DL 🎞️ x265 \n📦 1.2 GB / 10 GB 👤 7\n🌐 English + Spanish\n🔗 Una Web | 🧑‍💻 x",
        "behaviorHints": {"filename": "Serie.S01E01.1080p.mkv"}})
    assert (o["idiomas"], o["seeds"], o["fuente"], o["calidad"]) == (["en", "es"], 7, "Una Web", "1080p")


def test_meteor_separates_audio_and_subtitles():
    o = uno("meteor", {"name": "[P2P] Meteor\n1080p", "description": "📄 X.S01E05.1080p.CR.WEB-DL.DUAL.H.264-Grupo.mkv\n📺 1080p | webdl | h264\n"
                       "🔊 eac3 2.0\n🌐 🇯🇵 🇬🇧\n💬 🇬🇧 🇪🇸 🇫🇷\n💾 1.50 GiB   👥 74 seeders   ⚙️ Grupo", "behaviorHints": {}})
    assert (o["idiomas"], o["subs"], o["seeds"], o["tamano"], o["pack"]) == (["ja", "en"], ["en", "es", "fr"], 74, int(1.5 * GB), None)


def test_magnetio_flags_are_in_the_name():
    o = uno("magnetio", {"name": "⚡ Magnetio\n1080P 🇪🇸", "title": "Serie S01E01 1080p\nWEB · x265\n👥 12 💾 2.0 GB ⚙️ yts"})
    assert (o["idiomas"], o["seeds"], o["fuente"], o["tamano"]) == (["es"], 12, "yts", 2 * GB)


def test_unknown_addon_and_odd_streams_dont_break_the_rest():
    ops, inutiles = parsear("generico", {"streams": [
        None, "x", {"infoHash": "corto"}, {"url": "https://debrid.example/x"},                      # no sirven
        {"name": "Hazte premium", "externalUrl": "https://x.example"},                              # un aviso: ni cuenta
        {"infoHash": B, "title": None, "behaviorHints": None, "sources": "no"},
        {"infoHash": C, "title": "👤 4\nAlgo.2020.1080p.mkv\n💾 1,5 GB"}]}, "movie")
    assert [o["hash"] for o in ops] == [B, C] and inutiles == 1
    assert ops[0]["nombre"] == B and ops[1]["nombre"] == "Algo.2020.1080p.mkv" and ops[1]["tamano"] == int(1.5 * GB)


@pytest.mark.parametrize("formato", FORMATOS)
def test_every_adapter_survives_an_empty_stream(formato):
    ops, _ = parsear(formato, {"streams": [{"infoHash": A}]}, "series")
    assert ops[0]["hash"] == A


@pytest.mark.parametrize("data", [None, [], {}, {"streams": None}, {"err": "x"}])
def test_not_a_stream_list(data):
    with pytest.raises(ValueError):
        parsear("torrentio", data, "movie")


@pytest.mark.parametrize("nombre, pack", [
    ("Serie.S01E01.1080p.WEB.x264", None), ("Serie 1x01 HDTV", None), ("Serie.S01E01.Parte.2.mkv", None),
    ("Serie.S01.1080p.WEB-DL.DDP5.1.H.264", "temporada"), ("Serie Temporada 1 [1080p]", "temporada"),
    ("Serie S01E01-E10 1080p", "temporada"), ("Serie / S1E1-6 of 6 [WEB-DL]", "temporada"),
    ("Serie TV Series episodes 1-5", "temporada"), ("Serie / Сезон: 1 / Серии: 1-10 из 10", "temporada"),
    ("Serie.S01-03.2160p", "varias"), ("Serie.Complete.Series.2160p", "varias"), ("Serie Temporadas 1-3", "varias"),
    ("[Grupo] Serie - 01 (1080p) [ABCD]", None), ("Episodio suelto sin marcar.mkv", None),
])
def test_packs(nombre, pack):
    assert es_pack(nombre) == pack


@pytest.mark.parametrize("nombre, pack", [
    ("Night.of.the.Living.Dead.1968.1080p", None), ("X [1950 BDRemux 1080p] [Criterion Collection]", None),
    ("X.1950.Criterion.Collection.1080p", None), ("Horror Movies Collection (2026) [27 Movies]", "varias"),
    ("X Trilogy 1080p", "varias"), ("Trilogía X", "varias"), ("Top 263 movies", "varias")])
def test_film_collections(nombre, pack):
    assert parsear("torrentio", {"streams": [{"infoHash": A, "title": nombre}]}, "movie")[0][0]["pack"] == pack


def test_quality():
    assert calidad("X.2020.1080p.BluRay") == "1080p" and calidad("X 4K UHDremux") == "2160p"
    assert calidad("X.2020.HDCAM.1080p") == "cam" and calidad("", "", "Torrentio\n720p") == "720p"
    assert calidad("Camino a casa 2020") is None
    assert calidad("Los elegidos 6X6 HDTV XviD", "1080p") == "480p" and calidad("X 1080p XviD") == "1080p"
    assert calidad("X.2020.1440p.WEB") == calidad("X 2K HDR") == "1080p" and calidad("Y2K 2024 720p") == "720p"


def test_trackers_never_point_home():
    buenos = ["udp://t.example:80/announce", "https://t.example/a"]
    malos = ["http://127.0.0.1:8080/x", "http://10.0.0.5/x", "http://localhost/x", "http://nas.local/x",
             "file:///etc/passwd", "udp://", "http://[::1]/x", "http://a b/x",
             "http://router/x", "http://nas.lan/x", "http://nas.local./x", "http://x.internal/x", "http://x.home.arpa/x",
             "http://0.0.0.0/x", "http://169.254.1.1/x", "http://100.64.0.9/x", "http://[::ffff:10.0.0.1]/x", "http://2130706433/x",
             "http://10.0.0.5\\@t.example/x", "http://t.example\\@10.0.0.5/x", "http://a@t.example/x", "http://t.example?@10.0.0.5/x",
             "http://t.example#@10.0.0.5/x", "http://t.example\x01/x", "http://t.example:0x50/x", "http://tést.example/x"]
    assert trackers([f"tracker:{t}" for t in buenos + malos + buenos] + ["dht:x", 3, None]) == buenos
    assert trackers(None) == [] and len(trackers([f"tracker:udp://t{i}.example/" for i in range(99)])) == 20


def op(h, **kw):
    return {"hash": h, "nombre": "n", "archivo": "", "tamano": None, "tamano_de": "archivo", "seeds": None, "fuente": "",
            "calidad": "1080p", "idiomas": [], "subs": [], "trackers": [], "pack": None, **kw}


def test_merge_by_hash():
    x = op(A, seeds=5, idiomas=["en"], trackers=["t1"], tamano=10, calidad=None)
    y = op(A, seeds=9, idiomas=["es", "en"], trackers=["t2", "t1"], tamano=90, tamano_de="torrent", pack="temporada",
           nombre="Serie S01")
    r = fusionar([[x], [y, op(B)], [op(A)]], ["Uno", "Dos", "Tres"])
    assert [o["hash"] for o in r] == [A, B]
    assert r[0]["seeds"] == 9 and r[0]["idiomas"] == ["en", "es"] and r[0]["trackers"] == ["t1", "t2"]
    assert r[0]["proveedores"] == ["Uno", "Dos", "Tres"] and r[0]["calidad"] == "1080p"
    assert (r[0]["tamano"], r[0]["tamano_de"], r[0]["pack"], r[0]["nombre"]) == (90, "torrent", "temporada", "Serie S01")
    assert x["seeds"] == 5 and x["idiomas"] == ["en"] and x["trackers"] == ["t1"]  # la caché no se toca


def test_order():
    ops = [op("muerto", seeds=0), op("cam", calidad="cam", seeds=900), op("4k", calidad="2160p", seeds=500),
           op("pack", pack="temporada", seeds=999), op("poco", seeds=3), op("mucho", seeds=80), op("nose")]
    assert [o["hash"] for o in ordenar(ops, GUSTOS)] == ["mucho", "nose", "4k", "poco", "pack", "cam", "muerto"]
    packs = [op("varias", pack="varias", seeds=99), op("una", pack="temporada", seeds=1)]
    assert [o["hash"] for o in ordenar(packs, GUSTOS, prefiere_pack=True)] == ["una", "varias"]
