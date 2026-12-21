"""Cosas que han fallado, una por test, y lo que se prefiere al elegir."""
import asyncio

import httpx
import pytest

from app.base.downloads.downloads import DownloadsError, NoAceptado, QBit, YaEsta
from app.modules.medios.almacen import Almacen
from app.modules.medios.avisos import GB, Avisos
from app.modules.medios.biblioteca import Biblioteca, Indice, de_archivos, de_jellyfin
from app.modules.medios.fichas import Fichas
from app.modules.medios.gestor import Gestor
from app.modules.medios.pool import ordenar, ordenar_solo
from app.modules.medios.preferencias import Gustos, leer
from app.modules.medios.subtitulos import Post
from app.ssh import SSHError
from tests.medios_gustos import OPTS
from tests.test_medios_almacen import pedida
from tests.test_medios_api import panel  # noqa: F401
from tests.test_medios_seguir import DIA, HORA, IID, cap, casa  # noqa: F401


# ---------- dos series que se llaman igual ----------

VIEJA = {"id": "tt0388629", "tipo": "series", "titulo": "One Piece", "anio": 1999}
NUEVA = {"id": "tt11737520", "tipo": "series", "titulo": "One Piece", "anio": 2023}


def test_two_series_with_the_same_name():
    jf, ar = Indice(), Indice()
    de_jellyfin(jf, [{"t": "E", "i": VIEJA["id"], "n": "One Piece", "o": None, "a": 1999, "s": 1, "e": e} for e in (1, 2)])
    de_archivos(ar, ["Series/One Piece (2023)/Season 01/One Piece S01E05.mkv", "Series/One Piece/Season 01/One Piece S01E03.mkv"], OPTS)
    b = Biblioteca(OPTS, None)

    async def indices():
        return jf, ar
    b.indices = indices
    assert asyncio.run(b.hay_otra(NUEVA)) and not asyncio.run(b.hay_otra(VIEJA))
    assert asyncio.run(b.de(NUEVA, aparte=True)) == {(1, 5)} and asyncio.run(b.de(VIEJA)) == {(1, 1), (1, 2), (1, 3)}
    # Jellyfin con otro identificador, pero del mismo año: es la misma
    assert asyncio.run(b.de({**VIEJA, "id": "tt9999999", "anio": 2000})) == {(1, 1), (1, 2), (1, 3)}


def test_the_year_of_a_season_is_not_another_series():
    ar = Indice()
    de_archivos(ar, ["Series/One Piece S06 (2023)/One Piece S06E01.mkv", "Series/One Piece - Season 7 (2024)/One Piece S07E01.mkv"], OPTS)
    b = Biblioteca(OPTS, None)

    async def indices():
        return Indice(), ar
    b.indices = indices
    assert asyncio.run(b.de(VIEJA)) == {(6, 1), (7, 1)}


def test_the_second_one_gets_its_own_folder(casa):  # noqa: F811
    casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    otra = {"opcion": {"hash": "f" * 40, "nombre": "X", "pack": None}, "temporada": 6, "episodio": 1,
            "titulo": {"id": "tt0000009", "tipo": "series", "titulo": "Mi serie", "anio": 1990}}
    casa.hook.fichas.apuntar(otra)
    casa.seguir()
    casa.pasa()
    assert casa.qb.ts["a" * 40]["_dir"] == "/downloads/Series/Mi Serie (2020)/Season 06"
    del casa.hook.fichas.d["f" * 40]  # aunque la otra se olvide, esta no cambia de carpeta
    assert casa.p.portal.call(casa.hook.aparte, {"id": IID, "tipo": "series", "titulo": "Mi Serie", "anio": 2020})


# ---------- sin red ----------

def test_without_network_nothing_is_dead(casa):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.ofrece("b", "Mi Serie S06E01 1080p-H", [cap(1)], [(6, 1)], seeds=20)
    casa.qb.mudos.add(h)
    casa.seguir()
    casa.pasa()
    casa.qb.red, avisos = False, []
    for _ in range(12):
        avisos += casa.pasa(HORA)
    assert not casa.hook.muertos.d and set(casa.bajando) == {"a"} and not casa.hook.fichas.d[h]["parado"]
    assert sum("no tiene conexión" in str(a) for a in avisos) == 1
    casa.qb.red = True
    assert "vuelve a tener conexión" in str(casa.pasa())
    for _ in range(3):
        casa.pasa(HORA)
    assert h in casa.hook.muertos and "b" in casa.bajando  # ahora sí


def test_pausing_everything_without_network_is_not_being_back(casa):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.seguir()
    casa.pasa()
    casa.qb.red = False
    assert "no tiene conexión" in str(casa.pasa() + casa.pasa(HORA))
    casa.p.portal.call(casa.qb.set_paused, h, True)
    assert casa.pasa(HORA) == []
    casa.p.portal.call(casa.qb.set_paused, h, False)
    casa.qb.red = True
    assert "vuelve a tener conexión" in str(casa.pasa())


def test_an_error_in_qbittorrent_is_told_once_and_not_changed(casa):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.ofrece("b", "Mi Serie S06E01 1080p-H", [cap(1)], [(6, 1)], seeds=20)
    casa.seguir()
    casa.pasa()
    casa.qb.ts[h]["state"] = "error"
    avisos = [a for _ in range(12) for a in casa.pasa(HORA)]
    assert set(casa.bajando) == {"a"} and sum("por un error" in str(a) for a in avisos) == 1


@pytest.mark.parametrize("info, dht, hay", [
    ({"connection_status": "connected", "dht_nodes": 0}, False, True), ({"connection_status": "disconnected"}, True, False),
    ({"connection_status": "firewalled", "dht_nodes": 0}, True, False), ({"connection_status": "firewalled", "dht_nodes": 90}, True, True),
    ({"connection_status": "connected", "dht_nodes": 0, "dl_info_speed": 5}, True, True)])
def test_is_qbittorrent_online(info, dht, hay):
    def web(r):
        return httpx.Response(200, json=info if r.url.path.endswith("transfer/info") else {"dht": dht}) if "auth" not in r.url.path else httpx.Response(200, text="Ok.")

    async def va():
        async with httpx.AsyncClient(transport=httpx.MockTransport(web)) as c:
            return await QBit("http://q", "u", "p", c).con_red()
    assert asyncio.run(va()) is hay


# ---------- uno que qBittorrent no quiere ----------

@pytest.mark.parametrize("error, queda", [(YaEsta("ya lo tiene"), {"b"}), (NoAceptado("no vale"), {"b", "c"})])
def test_one_refused_does_not_stop_the_series(casa, error, queda):  # noqa: F811
    a = casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.ofrece("c", "Mi Serie S06E01 1080p-H", [cap(1)], [(6, 1)], seeds=20)
    casa.ofrece("b", "Mi Serie S06E02 1080p-G", [cap(2)], [(6, 2)])
    casa.qb.no_quiere[a] = error
    casa.seguir()
    casa.pasa()
    assert set(casa.bajando) == queda


def test_qbittorrent_down_does_stop_it(casa):  # noqa: F811
    casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.qb.no_quiere["a" * 40] = DownloadsError("no responde")
    casa.seguir()
    casa.pasa()
    assert not casa.bajando and "6x01" not in casa.s.d[IID]["hechos"]


# ---------- un corte al mirar los subtítulos ----------

def test_a_cut_is_retried(tmp_path):
    ahora, roto = [1e9], [True]

    class S:
        async def run(self, *a, **k):
            raise SSHError("no llega")

    class Q:
        async def torrents(self, category=None):
            return [{"hash": "a", "done": True, "state": "stalledUP", "progress": 1}]

        async def archivos(self, h):
            if roto[0]:
                raise DownloadsError("no llega")
            return "/downloads", []
    f = Fichas(Almacen(str(tmp_path)))
    x = f.apuntar(pedida("a"))
    p = Post(OPTS, f, lambda: Q(), S(), None, clock=lambda: ahora[0])
    esperas = []
    for _ in range(12):
        asyncio.run(p.mirar(["a"]))
        assert x["estado"] == "pendiente"
        esperas.append(x["cuando"] - ahora[0])
        ahora[0] = x["cuando"]
    assert esperas[:3] == [300, 600, 1200] and max(esperas) == 6 * 3600
    asyncio.run(p.mirar(["a"]))
    assert x["estado"] == "error"


# ---------- quitar mientras se añade ----------

def test_removing_while_another_is_added(tmp_path):
    f = Fichas(Almacen(str(tmp_path)))
    for h in "ab":
        f.apuntar(pedida(h))

    class Q:
        fuera = []

        async def torrents(self, category=None):
            return [{"hash": h, "name": h, "done": False} for h in "ab"]

        async def archivos(self, h):
            if h == "b" and "c" not in f.d:
                f.apuntar(pedida("c"))
            return "/downloads/X", [{"nombre": f"{h}.mkv", "tamano": 1, "indice": 0, "bajado": False}]

        async def quitar(self, h, archivos):
            self.fuera.append(h)
    b = Biblioteca(OPTS, None)
    g = Gestor(OPTS, Post(OPTS, f, lambda: Q(), None, None), lambda: Q(), b, None, None)
    asyncio.run(g.quitar("a", True))
    assert Q.fuera == ["a"] and f.d["a"].fuera


# ---------- lo que gasta un invitado ----------

def test_a_replacement_counts_for_the_guest(tmp_path):
    a = Almacen(str(tmp_path))
    f = Fichas(a)
    av = Avisos({**OPTS, "telegram_gb": 25}, a, f, None)
    f.apuntar(pedida("a"))["de"] = "9"
    av.reservar("9", "a", 10 * GB)
    f.apuntar(pedida("b"), sustituye="a")["de"] = "9"
    av.releva("9", "a", "b", 12 * GB)
    f.d["a"].pasa("quitado")
    av._medir()
    assert av.queda("9") == 13 * GB


# ---------- torrents falsos ----------

@pytest.mark.parametrize("trae", [["Mi.Serie.S06E01.mkv.exe"], [cap(1), "codec.exe"], ["leeme.txt", "pelicula.zip"]])
def test_a_fake_is_changed_for_another(casa, trae):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", trae, [(6, 1)])
    casa.ofrece("b", "Mi Serie S06E01 1080p-H", [cap(1), "RARBG_DO_NOT_MIRROR.exe"], [(6, 1)], seeds=20)
    casa.seguir()
    casa.pasa()
    casa.pasa()
    assert set(casa.bajando) == {"b"} and casa.hook.fichas.d[h]["estado"] == "descartado" and h in casa.s.d[IID]["malos"]


def test_a_fake_picked_by_hand_is_paused_and_told(casa):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", ["x.exe"], [(6, 1)])
    r = casa.p.get(f"/api/medios/opciones?tipo=series&id={IID}&temporada=6&episodio=1").json()
    assert casa.p.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]}).status_code == 200
    avisos = casa.pasa() + casa.pasa()
    assert casa.qb.ts[h]["paused"] and sum("trae un programa (x.exe)" in str(a) for a in avisos) == 1
    d = casa.p.get("/api/medios/descargas").json()["titulos"][0]["descargas"][0]
    assert "programa" in d["sospecha"]
    casa.p.portal.call(casa.qb.set_paused, h, False)  # la persona insiste
    casa.pasa()
    assert not casa.qb.ts[h]["paused"] and not casa.hook.fichas.d[h]["sospecha"]


def test_a_fake_that_cannot_be_paused_is_tried_again(casa):  # noqa: F811
    h = casa.ofrece("a", "Mi Serie S06E01 1080p-G", ["x.exe"], [(6, 1)])
    r = casa.p.get(f"/api/medios/opciones?tipo=series&id={IID}&temporada=6&episodio=1").json()
    casa.p.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]})
    bien, veces = casa.qb.set_paused, []

    async def falla(h_, p):
        veces.append(h_)
        raise DownloadsError("no responde")
    casa.qb.set_paused = falla
    casa.pasa()
    casa.pasa()
    assert len(veces) > 1 and not casa.hook.fichas.d[h]["sospecha"]
    casa.qb.set_paused = bien
    assert "trae un programa" in str(casa.pasa()) and casa.qb.ts[h]["paused"]


# ---------- sitio en el disco ----------

def test_nothing_alone_when_the_disk_is_nearly_full(casa):  # noqa: F811
    casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.qb.sitio = 20 * GB
    casa.seguir()
    avisos = [a for _ in range(4) for a in casa.pasa(DIA)]
    assert not casa.bajando and sum("menos de 20 GB libres" in str(a) for a in avisos) == 1
    casa.qb.sitio = 60 * GB
    casa.pasa(DIA)
    assert set(casa.bajando) == {"a"}


def test_what_has_no_size_yet_counts(casa):  # noqa: F811
    casa.hook.opts["libre_min"] = 20
    f = casa.hook.fichas
    f.apuntar(pedida("a" * 40))["previsto"] = 10 * GB
    casa.qb.ts["a" * 40] = {"hash": "a" * 40, "done": False, "progress": 0}
    casa.qb.sitio = 33 * GB
    casa.p.portal.call(casa.hook.hay_sitio, 2 * GB)
    with pytest.raises(DownloadsError):
        casa.p.portal.call(casa.hook.hay_sitio, 4 * GB)
    f.d["a" * 40]["bytes"] = 9 * GB  # qBittorrent ya lo sabe, y lo descuenta él
    casa.p.portal.call(casa.hook.hay_sitio, 4 * GB)


# ---------- preferencias ----------

def op(nombre="X", calidad="1080p", gb=2, seeds=50, **k):
    return {"hash": nombre, "nombre": nombre, "pack": None, "calidad": calidad, "tamano": gb * GB, "tamano_de": "archivo", "seeds": seeds,
            "tramo": None, "raro": False, "puesto": 0, **k}


def gustos(propias=None, **k):
    return Gustos({**OPTS, **k}, propias)


@pytest.mark.parametrize("opts, orden", [
    ({}, ["1080p", "720p", "2160p", "480p"]), ({"calidad_pref": 720}, ["720p", "1080p", "480p", "2160p"]),
    ({"calidad_pref": 2160, "calidad_max": 0}, ["2160p", "1080p", "720p", "480p"]),
    ({"calidad_pref": 2160, "calidad_max": 1080}, ["1080p", "720p", "2160p", "480p"])])  # el máximo manda
def test_quality_order(opts, orden):
    ops = [op(c, c) for c in ("480p", "2160p", "720p", "1080p")]
    for r in (ordenar(ops, gustos(**opts)), ordenar_solo(ops, gustos(**opts), False)):
        assert [o["calidad"] for o in r] == orden


def test_codec_and_hdr():
    a, b, c = op("X.1080p.x264-A"), op("X.1080p.HEVC-B", seeds=20), op("X.1080p.HDR.x265-C", seeds=10)
    def primero(**k): return ordenar([a, b, c], gustos(**k))[0]["nombre"][-1]
    assert (primero(), primero(codec="x265"), primero(hdr="mejor con HDR"), primero(codec="x265", hdr="mejor sin HDR")) == ("A", "B", "C", "B")


@pytest.mark.parametrize("o, tipo, eps, por_que", [
    (op(gb=9), "series", 0, "pasa de 8 GB por capítulo"), (op(gb=9), "movie", 0, ""), (op(gb=30), "movie", 0, "pasa de 25 GB"),
    (op(gb=40, pack="temporada", tamano_de="torrent"), "series", 10, ""), (op(gb=90, pack="temporada", tamano_de="torrent"), "series", 10, "pasa de 8 GB por capítulo"),
    (op(gb=40, pack="temporada", tamano_de="torrent", tramo=[1, 4]), "series", 10, "pasa de 8 GB por capítulo"),
    (op(gb=900, pack="varias", tamano_de="torrent"), "series", 10, ""), (op("Mi.Peli.MicroHD.1080p"), "movie", 0, "lleva «microhd»"),
    (op("Tsunami"), "movie", 0, ""), ({**op(), "tamano": None}, "series", 0, "")])
def test_what_is_wrong_with_one(o, tipo, eps, por_que):
    assert gustos(vetadas="MicroHD, sun").pega(o, tipo, eps) == por_que


def test_of_the_series_itself():
    g = gustos(leer({"calidad": 2160, "gb": 20}))
    assert (g.calidad, g.tope, g.meta, g.pega(op(gb=19), "series")) == (2160, 4, 4, "")
    assert leer({"calidad": None, "gb": 0}) == {}
    for mal in ([], {"x": 1}, {"calidad": 480}, {"gb": -1}, {"gb": True}, {"gb": "3"}):
        with pytest.raises(ValueError):
            leer(mal)


def test_too_big_is_not_chosen_alone_but_can_be_picked(casa):  # noqa: F811
    for letra, gb, seeds in (("a", 12, 90), ("b", 2, 20)):
        casa.ofrece(letra, f"Mi Serie S06E01 1080p-{letra}", [cap(1)], [(6, 1)], seeds=seeds)
        casa.hay[(6, 1)][-1]["title"] = casa.hay[(6, 1)][-1]["title"].replace("💾 1 GB", f"💾 {gb} GB")
    ops = casa.p.get(f"/api/medios/opciones?tipo=series&id={IID}&temporada=6&episodio=1").json()["opciones"]
    assert [(o["hash"][0], o["pega"]) for o in ops] == [("b", ""), ("a", "pasa de 8 GB por capítulo")]
    q = f"/api/medios/opciones?tipo=series&id={IID}&temporada=6&episodio=1"
    assert casa.p.get(q + "&gb=15&calidad=0").json()["opciones"][0]["hash"][0] == "a"  # lo que se está eligiendo, sin guardar
    assert casa.p.get(q + "&calidad=5").status_code == 400
    casa.seguir()
    casa.pasa()
    assert set(casa.bajando) == {"b"}


def test_a_series_with_its_own(casa):  # noqa: F811
    casa.ofrece("a", "Mi Serie S06E01 1080p-G", [cap(1)], [(6, 1)])
    casa.ofrece("b", "Mi Serie S06E01 720p-G", [cap(1)], [(6, 1)])
    casa.seguir(400, prefs={"calidad": 5})
    casa.seguir(prefs={"calidad": 720})
    casa.pasa()
    assert set(casa.bajando) == {"b"} and casa.p.get("/api/medios/seguidas").json()["series"][0]["prefs"] == {"calidad": 720}
    casa.seguir()  # si no se dicen, se quedan
    assert casa.s.d[IID]["prefs"] == {"calidad": 720}
