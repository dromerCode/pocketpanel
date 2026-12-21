"""Medios: seguir temporadas. Cada caso, de punta a punta, con un qBittorrent de mentira que se porta como el de verdad:
no sabe qué archivos trae un magnet hasta que alguien se lo dice, y entonces se para si se le ha pedido."""
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs

import httpx
import pytest

from app.base.downloads.downloads import DownloadsError, YaEsta
from app.modules.medios.gestor import INSISTIR, PARADO, SIN_METADATOS, episodios_en
from app.modules.medios.nombres import PLANTILLA, nombre, plan
from app.modules.medios.parsers import episodios_de, es_pack, version
from app.modules.medios.seguidas import DIA, HORA
from app.modules.medios.subtitulos import episodio_de
from tests.medios_fakes import MB, Reloj, stream
from tests.test_medios_api import bot, con_torrentio, panel  # noqa: F401 — fixture
from tests.test_medios_biblioteca import SSH, video
from tests.test_medios_bot import habla, pulsa

IID = "tt7654321"


@pytest.mark.parametrize("nombre, esperado", [
    ("Mi Serie [HDTV 720p][Cap.604]", (6, 4, 4)), ("Mi Serie - Temporada 6 [HDTV 720p][Cap.601_608]", (6, 1, 8)),
    ("Mi serie (Other) 6X6 HDTV XviD Castellano", (6, 6, 6)), ("Mi.Serie.S06E01-02-03.1080p.WEB-DL", (6, 1, 3)),
    ("Mi Serie S06E02 - 1080p", (6, 2, 2)), ("Mi Serie S06E02-720p", (6, 2, 2)), ("Mi Serie S01E01-E10", (1, 1, 10)),
    ("Mi Serie S01E01E02 x264", (1, 1, 2)), ("Mi Serie 1x01 - 1x08", (1, 1, 8)), ("Mi Serie S01E01-S01E04", (1, 1, 4)),
    ("Mi Serie S06 1080p", None), ("Mi Serie 1920x1080 x264", None), ("Mi.Serie.S01E1-6 of 6", (1, 1, 6))])
def test_episodes_in_a_name(nombre, esperado):
    assert episodios_de(nombre) == esperado
    assert es_pack(nombre) == ("temporada" if not esperado or esperado[2] > esperado[1] else None)


@pytest.mark.parametrize("nombre, fuente, esperado", [
    ("[Grupo] X - S01E08 [1080p] [WEB-DL]", "NyaaSi", "Grupo"), ("【字幕组】X [08][1080p]", "NyaaSi", "字幕组"),
    ("The.X.S06E05.1080p.10bit.x265.HEVC-PSA.mkv", "EZTV", "PSA"), ("the.x.s06e02.1080p.web.h264-cakes[EZTVx.to].mkv", "", "cakes"),
    ("X S06E05 1080p WEB-DL", "", ""), ("X [HDTV 720p][Cap.604]", "Lobo", "Lobo"), ("[1080p] X S01E01", "", "")])
def test_who_made_it(nombre, fuente, esperado):
    assert version({"nombre": nombre, "fuente": fuente, "calidad": "1080p"}) == (esperado, "1080p")


@pytest.mark.parametrize("nombre, pack, ep", [
    ("[云] X! [08][简体双语][1080p]", None, (1, 8)), ("【喵】★10月新番★[X][01][1080p]", None, (1, 1)), ("[G] X [01-12][1080p]", "temporada", (1, 1)),
    ("[G] X [720][x264]", "temporada", None), ("[G] X - 03 Uncensored (WEB-DL 1280x720)", None, (1, 3)), ("X - EP03 [1080p]", None, (1, 3)),
    ("X E01-E06 WEB-DL 1080p", "temporada", (1, 1))])
def test_number_between_brackets(nombre, pack, ep):
    assert es_pack(nombre) == pack and episodio_de(nombre, 1) == ep


def test_the_range_is_not_lost_when_merging():
    from app.modules.medios.parsers import parsear
    from app.modules.medios.pool import fusionar
    uno, otro = (parsear("torrentio", {"streams": [stream(nombre=n)]}, "series")[0] for n in ("X.S06E03.mkv", "X.S06E01-02-03"))
    for listas in ([uno, otro], [otro, uno]):
        o = fusionar(listas, ["a", "b"])[0]
        assert (o["pack"], o["tramo"], o["nombre"]) == ("temporada", [1, 3], "X.S06E01-02-03")


def test_a_pack_numbered_another_way():
    fs = [{"nombre": f"[G] X - {n}.mkv"} for n in (28, 29, 30)]
    x = {"temporada": 2, "pista": ["[G] X - 29.mkv", 2, 1]}
    assert episodios_en(fs, x) == {"[G] X - 29.mkv": (2, 1), "[G] X - 30.mkv": (2, 2)}
    fs = [{"nombre": f"Los elegidos 1X{n} HDTV.avi"} for n in (8, 9)]  # el proveedor dice que el 1X9 es el 2x01: no
    assert episodios_en(fs, {"temporada": 2, "pista": ["Los elegidos 1X9 HDTV.avi", 2, 1]}) == {
        "Los elegidos 1X8 HDTV.avi": (1, 8), "Los elegidos 1X9 HDTV.avi": (1, 9)}
    fs = [{"nombre": f"Los elegidos 1X{n} HDTV.avi"} for n in (8, 9)]  # el proveedor dice que el 1X9 es el 2x01: no
    assert episodios_en(fs, {"temporada": 2, "pista": ["Los elegidos 1X9 HDTV.avi", 2, 1]}) == {
        "Los elegidos 1X8 HDTV.avi": (1, 8), "Los elegidos 1X9 HDTV.avi": (1, 9)}


class QB:
    def __init__(self, disco):
        self.disco, self.ts, self.trae, self.mudos, self.caido, self.fallos = disco, {}, {}, set(), False, 0
        self.red, self.sitio, self.no_quiere = True, 500 * 1024 ** 3, {}

    async def con_red(self):
        return self.red

    async def libre(self):
        return self.sitio

    def _esta(self):
        if self.caido:
            raise DownloadsError("qBittorrent no responde")

    async def add_magnet(self, magnet, category="", savepath="", parar=False):
        self._esta()
        h = parse_qs(magnet[8:])["xt"][0][9:]
        if h in self.no_quiere:
            raise self.no_quiere[h]
        if h in self.ts:
            raise YaEsta("seguramente ya lo tiene")
        self.ts[h] = {"hash": h, "name": parse_qs(magnet[8:])["dn"][0], "state": "metaDL", "paused": False, "progress": 0, "done": False,
                      "dl": 0, "eta": None, "size": 1, "_dir": savepath, "_parar": parar, "_prio": {}}

    def conecta(self):
        """Alguien contesta: los que esperaban saben ya qué traen."""
        for h, t in self.ts.items():
            if t["state"] == "metaDL" and h not in self.mudos:
                t.update(state="stoppedDL" if t["_parar"] else "downloading", paused=t["_parar"])

    def baja(self, h, p=1.0):
        t = self.ts[h]
        assert t["state"] in ("downloading", "stalledDL"), t["state"]
        t.update(progress=p, done=p >= 1, state="uploading" if p >= 1 else "downloading")
        for i, n in enumerate(self.trae[h]):
            if t["_prio"].get(i, 1):
                video(self.disco, f"{t['_dir'].removeprefix('/downloads/')}/{n}")

    async def torrents(self, category=None):
        self._esta()
        return [dict(t) for t in self.ts.values()]

    async def archivos(self, h):
        t = self.ts[h]
        fs = [] if t["state"] == "metaDL" else self.trae[h]
        return t["_dir"], [{"nombre": n, "tamano": 300 * MB, "indice": i, "bajado": t["done"] and t["_prio"].get(i, 1) != 0} for i, n in enumerate(fs)]

    async def elegir_archivos(self, h, indices, si):
        self.ts[h]["_prio"].update(dict.fromkeys(indices, int(si)))

    async def renombrar(self, h, viejo, nuevo):
        t, fs = self.ts[h], self.trae[h]
        base = self.disco / t["_dir"].removeprefix("/downloads/")
        assert not (base / nuevo).exists(), "pisaría otro"
        (base / nuevo).parent.mkdir(parents=True, exist_ok=True)
        (base / viejo).rename(base / nuevo)
        fs[fs.index(viejo)] = nuevo

    async def mover(self, h, carpeta):
        t = self.ts[h]
        for n in self.trae[h]:
            viejo, nuevo = (self.disco / c.removeprefix("/downloads/") / n for c in (t["_dir"], carpeta))
            if viejo.exists():
                nuevo.parent.mkdir(parents=True, exist_ok=True)
                viejo.rename(nuevo)
        t["_dir"] = carpeta

    async def set_paused(self, h, p):
        self.ts[h].update(paused=p, state="stoppedDL" if p else "downloading")

    async def quitar(self, h, archivos):
        t = self.ts.pop(h)
        for n in self.trae.get(h, []) if archivos else []:
            (self.disco / t["_dir"].removeprefix("/downloads/") / n).unlink(missing_ok=True)

    def elegidos(self, h):
        return [n for i, n in enumerate(self.trae[h]) if self.ts[h]["_prio"].get(i, 1)]


class Casa:
    """El panel con una serie: la temporada 5 entera y la 6 con cuatro episodios fuera y el quinto, mañana."""
    def __init__(self, p, tmp_path):
        self.p, self.disco, self.reloj = p, tmp_path / "v", Reloj(time.time())
        self.disco.mkdir()
        self.qb = p.ctx.downloads_qbit = QB(self.disco)
        p.ctx.ssh.run = SSH().run
        p.ctx.cfg.mod("medios").update(carpeta_base="/downloads", carpeta_host=str(self.disco), subtitulos=False, por_minuto=1000)
        self.hook = next(h for h in p.ctx.hooks if hasattr(h, "seguidas"))
        self.s, self.g = self.hook.seguidas, self.hook.gestor
        self.s.clock = self.g.clock = self.g.biblio.clock = self.reloj
        self.fechas = {(5, 1): -300, (5, 2): -300, (6, 1): -20, (6, 2): -20, (6, 3): -15, (6, 4): -8, (6, 5): 1}
        self.hay = {}
        cine = p.addons.respuestas["v3-cinemeta"]
        p.addons.respuestas["v3-cinemeta"] = lambda r: httpx.Response(200, json=self.meta()) if IID in r.url.path else cine(r)
        con_torrentio(p, self.streams)
        p.portal.call(self.sin_cache)

    async def sin_cache(self):
        """Los proveedores y el catálogo se preguntan cada vez: aquí pasan días en un momento."""
        self.hook.pool._cache.clear()
        self.hook.cine._cache.clear()

    def meta(self):
        f = {k: datetime.fromtimestamp(self.base + d * DIA, timezone.utc).isoformat() for k, d in self.fechas.items()}
        return {"meta": {"name": "Mi Serie", "year": "2020", "country": "Spain", **self.ficha,
                         "videos": [{"season": s, "episode": e, "name": "x", "released": x} for (s, e), x in f.items()]}}

    base, ficha = time.time(), {}

    def streams(self, r):
        s, e = r.url.path.split(":")[1], r.url.path.split(":")[2].split(".")[0]
        return httpx.Response(200, json={"streams": self.hay.get((int(s), int(e)), [])})

    def ofrece(self, letra, nombre, trae, eps, seeds=50, idioma=" Castellano"):
        """Un torrent: sale al buscar esos episodios, y dentro trae esos archivos."""
        h = letra * 40
        self.qb.trae[h] = trae
        for ep in eps:
            suyo = next((n for n in trae if (x := episodios_de(n)) and x[:2] == ep), trae[0])
            x = stream(h, f"{nombre}{idioma}\n{suyo}", seeds)
            self.hay.setdefault(ep, []).append(x)
        return h

    def seguir(self, estado=200, **b):
        r = self.p.put(f"/api/medios/seguidas/{IID}", json={"temporadas": [6], "nuevas": False, "faltan": True, **b})
        assert r.status_code == estado, r.text
        self.p.portal.call(self._acaba)

    async def _acaba(self):
        """Seguir una serie la mira ya, por detrás: que termine antes de que el test mueva el reloj."""
        if self.s.tarea:
            await self.s.tarea

    def tengo(self, *eps):
        for s, e in eps:
            video(self.disco, f"Series/Mi Serie/Season {s:02d}/Mi.Serie.S{s:02d}E{e:02d}.mkv")

    async def _pasa(self, segundos):
        self.reloj.t += segundos
        await self.sin_cache()
        avisos = []
        for _ in range(4):  # lo que hace uno da trabajo al otro
            for x in (self.s, self.g):
                avisos += await x.tick(self.reloj.t)
                if x.tarea:
                    await x.tarea
            self.qb.conecta()
        avisos += await self.s.tick(-1) + await self.g.tick(self.reloj.t)
        if self.g.tarea:
            await self.g.tarea  # si no, sigue mientras el test cambia cosas desde su hilo
        return self.hook.avisos.tick(avisos)

    def pasa(self, segundos=0):
        return self.p.portal.call(self._pasa, segundos)

    @property
    def bajando(self):
        return {h[0]: self.qb.elegidos(h) if h in self.qb.trae and t["state"] != "metaDL" else None for h, t in self.qb.ts.items()}

    @property
    def buscando(self):
        return self.s.d[IID]["buscando"]


@pytest.fixture
def casa(panel, tmp_path):  # noqa: F811
    return Casa(panel, tmp_path)


def cap(n, s=6):
    return f"Mi.Serie.S{s:02d}E{n:02d}.mkv"


def suyo(n, s=6):
    return f"Mi Serie S{s:02d}E{n:02d}.mkv"


def test_only_that_season_and_only_what_is_missing(casa):
    casa.tengo((6, 1), (6, 2))
    for n in (1, 2, 3, 4):
        casa.ofrece(str(n), f"Mi Serie [HDTV 1080p][Cap.60{n}]", [f"Mi Serie [HDTV 1080p][Cap.60{n}].mkv", "web.url"], [(6, n)])
    casa.ofrece("5", "Mi.Serie.S05E01", [cap(1, 5)], [(5, 1)])
    casa.seguir()
    avisos = casa.pasa()
    assert set(casa.bajando) == {"3", "4"} and casa.buscando == []  # ni la quinta, ni lo que ya está
    assert avisos == ["⬇ Mi Serie 6x03, 6x04 · descargando"]
    casa.ofrece("6", "Mi.Serie.S06E05", [cap(5)], [(6, 5)])
    assert casa.pasa(HORA) == []
    casa.pasa(DIA)
    assert set(casa.bajando) == {"3", "4", "6"}  # el que salía mañana


def test_a_season_pack_gives_only_what_is_missing(casa):
    casa.tengo((6, 1), (6, 2))
    h = casa.ofrece("a", "Mi.Serie.S06.1080p", [*(f"S6/{cap(n)}" for n in (1, 2, 3, 4)), "S6/Subs/x.srt", "S6/web.url"], [(6, n) for n in (1, 2, 3, 4)])
    casa.seguir()
    casa.pasa()
    assert casa.bajando == {"a": [f"S6/{cap(3)}", f"S6/{cap(4)}", "S6/Subs/x.srt"]} and casa.qb.ts[h]["state"] == "downloading"
    d = casa.p.get("/api/medios/descargas").json()["titulos"][0]
    assert d["descargas"][0]["episodios"] == [[6, 3], [6, 4]] and d["siguiendo"]["temporadas"] == [6]
    casa.qb.baja(h)
    casa.pasa(HORA)
    assert casa.p.portal.call(casa.s.tengo, {"id": IID, "tipo": "series", "titulo": "Mi Serie", "temporadas": []}) == {(6, n) for n in (1, 2, 3, 4)}
    # El siguiente capítulo viene en ese mismo torrent: se le pide también, sin soltar lo demás
    casa.hay[6, 5], casa.qb.trae[h] = casa.hay[6, 4], [*casa.qb.trae[h], f"S6/{cap(5)}"]
    casa.qb.ts[h]["_prio"][6] = 0
    casa.pasa(DIA)
    assert casa.bajando["a"][:2] == [suyo(3), suyo(4)] and f"S6/{cap(5)}" in casa.bajando["a"]  # los que ya estaban, renombrados
    casa.qb.ts[h].update(state="downloading")
    casa.qb.baja(h)
    casa.pasa()
    assert {suyo(3), suyo(4), suyo(5)} < set(casa.bajando["a"]) and len(list(casa.disco.rglob("*.mkv"))) == 5


def test_a_range_covers_what_it_says_and_the_rest_comes_from_others(casa):
    casa.ofrece("a", "Mi.Serie.S06E01-02-03.1080p", [cap(n) for n in (1, 2, 3)], [(6, 1), (6, 2), (6, 3)], 147)
    casa.ofrece("b", "Mi Serie [HDTV 720p][Cap.602]", [cap(2)], [(6, 2)])
    casa.ofrece("c", "Mi serie 6X4 HDTV", [cap(4)], [(6, 4)])
    casa.seguir()
    casa.pasa()
    assert casa.bajando == {"a": [cap(1), cap(2), cap(3)], "c": [cap(4)]}


def test_a_pack_that_lacks_one_is_completed_with_another(casa):
    casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(1), cap(2), cap(3)], [(6, n) for n in (1, 2, 3, 4)])
    casa.ofrece("c", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)], 9)
    casa.seguir()
    casa.pasa()
    assert casa.bajando == {"a": [cap(1), cap(2), cap(3)], "c": [cap(4)]}


def test_a_pack_that_is_something_else_is_dropped(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.ofrece("a", "Mi.Serie.S06.1080p", ["Otra cosa.mkv"], [(6, 4)], 900)
    casa.seguir()
    casa.pasa()
    assert casa.bajando == {} and casa.buscando == ["6x04"]
    casa.ofrece("c", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)], 9)
    casa.pasa(13 * HORA)
    assert set(casa.bajando) == {"c"} and casa.buscando == []


def test_only_new_ones_if_asked(casa):
    casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(n) for n in (1, 2, 3, 4)], [(6, n) for n in (1, 2, 3, 4)])
    casa.seguir(faltan=False)
    casa.pasa()
    assert casa.bajando == {}
    casa.ofrece("6", "Mi.Serie.S06E05", [cap(5)], [(6, 5)])
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == {"6"}


def test_new_seasons_only_if_asked(casa):
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.ofrece("7", "Mi.Serie.S07E01", [cap(1, 7)], [(7, 1)])
    casa.seguir()
    casa.pasa()
    casa.fechas[7, 1] = 0
    casa.pasa(13 * HORA)
    assert casa.bajando == {}
    del casa.fechas[7, 1]
    casa.pasa()
    casa.p.delete(f"/api/medios/seguidas/{IID}")
    casa.seguir(temporadas=[], nuevas=True)
    casa.pasa()
    casa.fechas[7, 1] = 0
    casa.pasa(13 * HORA)
    assert set(casa.bajando) == {"7"} and casa.s.d[IID]["temporadas"] == [7]


def test_what_was_watched_and_deleted_does_not_come_back(casa):
    h = casa.ofrece("4", "Mi.Serie.S06E04", [cap(4)], [(6, 4)])
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.seguir()
    casa.pasa()
    casa.qb.baja(h)
    casa.pasa(HORA)
    assert casa.p.delete(f"/api/medios/descargas/{h}?archivos=true").status_code == 200
    assert not list(casa.disco.rglob("*E04*"))
    (casa.disco / "Series/Mi Serie/Season 06" / cap(1)).unlink()
    casa.pasa(2 * DIA)
    assert casa.bajando == {}
    casa.seguir()  # pedirlo otra vez, sí
    casa.pasa()
    assert set(casa.bajando) == {"4"} and casa.buscando == ["6x01", "6x05"]


def test_something_downloaded_by_hand_is_not_repeated(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)])
    casa.ofrece("b", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)], 900)
    o = casa.p.get("/api/medios/opciones", params={"tipo": "series", "id": IID, "temporada": 6, "episodio": 4}).json()["opciones"][1]
    assert casa.p.post("/api/medios/anadir", json={"opcion": o["opcion"]}).status_code == 200
    casa.seguir()
    casa.pasa()
    assert set(casa.bajando) == {"b"}


def test_one_that_stops_is_changed_for_another(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    a = casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)])
    casa.seguir()
    casa.pasa()
    casa.qb.baja(a, 0.4)
    casa.pasa(HORA)
    assert casa.pasa(PARADO + HORA) == [] and set(casa.bajando) == {"a"}  # no hay otro: se deja, y se sigue mirando
    b = casa.ofrece("b", "Mi.Serie.S06E04.720p", ["otro.S06E04.mkv"], [(6, 4)])
    assert casa.pasa(13 * HORA) == []  # el cambio no se avisa
    assert set(casa.bajando) == {"a", "b"}  # el viejo no se quita hasta que el nuevo se mueve
    casa.qb.baja(b, 0.1)
    casa.pasa(60)
    assert set(casa.bajando) == {"b"} and not list(casa.disco.rglob(cap(4)))


def atasco(casa):
    """El 6x04 se para y su relevo no encuentra a nadie."""
    casa.tengo((6, 1), (6, 2), (6, 3))
    a = casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)], 90)
    b = casa.ofrece("b", "Mi.Serie.S06E04.1080p.B", ["b.S06E04.mkv"], [(6, 4)], 50)
    casa.qb.mudos.add(b)
    casa.seguir()
    casa.pasa()
    casa.qb.baja(a, 0.1)
    casa.pasa(60)
    casa.pasa(PARADO + 60)
    assert set(casa.bajando) == {"a", "b"}
    return a, b


def test_the_replacement_is_stuck_too(casa):
    atasco(casa)
    c = casa.ofrece("c", "Mi.Serie.S06E04.720p", ["c.S06E04.mkv"], [(6, 4)], 9)
    casa.pasa(SIN_METADATOS + 60)
    assert set(casa.bajando) == {"a", "c"}  # fuera el relevo que no arrancó
    casa.qb.baja(c, 0.1)
    casa.pasa(60)
    assert set(casa.bajando) == {"c"}  # y este releva al primero


def test_the_first_one_finishes_after_all(casa):
    a, _ = atasco(casa)
    casa.qb.baja(a)
    casa.pasa(60)
    casa.pasa(60)
    assert set(casa.bajando) == {"a"} and list(casa.disco.rglob(suyo(4)))


def test_nobody_has_it(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    a = casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(4)], [(6, 4)], 90)
    casa.ofrece("b", "Mi.Serie.S06E04.720p", ["b.S06E04.mkv"], [(6, 4)], 9)
    casa.qb.mudos.add(a)
    casa.seguir()
    casa.pasa()
    casa.pasa(60)
    assert casa.bajando == {"a": None}
    casa.pasa(SIN_METADATOS + 60)
    assert casa.bajando == {"a": None, "b": ["b.S06E04.mkv"]}


def test_paused_by_hand_is_not_stuck(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    a = casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)])
    casa.ofrece("b", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)], 9)
    casa.seguir()
    casa.pasa()
    assert casa.p.put(f"/api/medios/descargas/{a}", json={"pausa": True}).status_code == 200
    casa.pasa(HORA)
    casa.pasa(5 * DIA)
    assert set(casa.bajando) == {"a"}


def test_nothing_anywhere_gives_up_after_a_month(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.seguir()
    casa.pasa()
    casa.fechas.pop((6, 5))
    assert casa.buscando == ["6x04"] and casa.pasa(29 * DIA) == []
    assert "Lo dejo" in casa.pasa(2 * DIA)[0] and casa.buscando == [] and casa.pasa(2 * DIA) == []


def test_qbittorrent_down_is_retried(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)])
    casa.seguir()
    casa.qb.caido = True
    casa.pasa()
    casa.qb.caido = False
    casa.pasa(HORA)
    assert set(casa.bajando) == {"a"}


# --- elegir la versión --------------------------------------------------------------------------------------------

def versiones(casa, *eps):
    """Dos grupos en cada episodio; B tiene más seeds, que es lo que se elegiría solo."""
    for n in eps:
        casa.ofrece(f"{n}", f"[A] Mi Serie - S06E{n:02d} [720p]", [f"A{n}.S06E{n:02d}.mkv"], [(6, n)], 9)
        casa.ofrece("abcdef"[n], f"[B] Mi Serie - S06E{n:02d} [1080p]", [f"B{n}.S06E{n:02d}.mkv"], [(6, n)], 500)


COMO = {"equipo": "A", "calidad": "720p", "nombre": "[A] Mi Serie - S06E01 [720p]"}


def test_the_chosen_torrents_and_then_the_same_version(casa):
    versiones(casa, 1, 2, 3, 4)
    cod = {n: {o["equipo"]: o["opcion"] for o in opciones(casa, n)["opciones"]} for n in (1, 2)}
    casa.seguir(como=COMO, omitidos=[[6, 4]], elegidas=[{"opcion": cod[1]["A"], "episodio": [6, 1]}, {"opcion": cod[2]["B"], "episodio": [6, 2]}])
    casa.pasa()
    assert set(casa.bajando) == {"1", "c", "3"}  # el 1 de A, el 2 de B porque se ha pedido, el 3 solo (de A) y el 4 no
    for h in list(casa.qb.ts):
        casa.qb.baja(h)
    # El que sale mañana: primero solo está el de otro grupo, y con más calidad. No se cambia por el elegido, que tiene menos
    casa.ofrece("f", "[B] Mi Serie - S06E05 [1080p]", ["B5.S06E05.mkv"], [(6, 5)], 900)
    casa.pasa(DIA + HORA)
    assert casa.buscando == [] and set(casa.bajando) == {"1", "c", "3", "f"}
    casa.qb.baja("f" * 40)
    casa.ofrece("5", "[A] Mi Serie - S06E05 [720p]", ["A5.S06E05.mkv"], [(6, 5)], 2)
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"1", "c", "3", "f"}


def test_if_that_version_never_comes_another_is_used(casa):
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir(como=COMO)
    casa.ofrece("e", "[B] Mi Serie - S06E05 [1080p]", ["B5.S06E05.mkv"], [(6, 5)], 900)
    casa.ofrece("d", "[C] Mi Serie - S06E05 [720p]", ["C5.S06E05.mkv"], [(6, 5)], 50)
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == {"d"}  # de otro grupo, pero de la calidad que se quería


@pytest.mark.parametrize("como", [None, {"equipo": "A", "calidad": "1080p", "nombre": "[A] Mi Serie - S06E01 [1080p]"}])
def test_the_first_one_out_and_then_a_better_one(casa, como):
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.hook.avisos.push_fin = True
    casa.seguir(como=como)
    a = casa.ofrece("a", "[C] Mi Serie - S06E05 [720p]", ["C5.S06E05.mkv"], [(6, 5)], 50)
    assert casa.pasa(DIA + HORA) == ["⬇ Mi Serie 6x05 · descargando"] and set(casa.bajando) == {"a"}
    casa.qb.baja(a)
    assert casa.pasa(60) == ["✅ Mi Serie 6x05 · listo"]
    malo = casa.ofrece("b", "[A] Mi Serie - S06E05 [1080p]", ["B5.S06E05.mkv"], [(6, 5)], 90)
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"a", "b"}  # el que hay se queda hasta que el nuevo esté entero
    casa.qb.baja(malo, 0.2)
    casa.pasa(60)
    assert set(casa.bajando) == {"a", "b"}
    casa.pasa(PARADO + HORA)
    assert set(casa.bajando) == {"a"}  # no avanza: fuera, y no se vuelve a probar con ese
    b = casa.ofrece("d", "[A] Mi Serie - S06E05 v2 [1080p]", ["D5.S06E05.mkv"], [(6, 5)], 90)
    casa.pasa(HORA + 1)
    casa.qb.baja(b)
    assert casa.pasa(60) == [] and set(casa.bajando) == {"d"} and not list(casa.disco.rglob("C5*"))  # sin otro aviso
    casa.ofrece("e", "[A] Mi Serie - S06E05 [2160p]", ["E5.S06E05.mkv"], [(6, 5)], 900)
    casa.pasa(DIA)
    assert set(casa.bajando) == {"d"}


def test_not_improved_after_a_week_nor_if_picked_by_hand(casa):
    casa.ofrece("a", "[C] Mi Serie - S06E04 [720p]", ["C4.S06E04.mkv"], [(6, 4)], 50)
    casa.ofrece("c", "[C] Mi Serie - S06E05 [720p]", ["C5.S06E05.mkv"], [(6, 5)], 50)
    casa.tengo((6, 1), (6, 2), (6, 3))
    casa.seguir()
    casa.pasa(DIA + HORA)
    casa.g.fichas.d["c" * 40]["pedido"] = True
    for h in "ac":
        casa.qb.baja(h * 40)
    casa.ofrece("b", "[B] Mi Serie - S06E04 [1080p]", ["B4.S06E04.mkv"], [(6, 4)], 90)
    casa.ofrece("d", "[B] Mi Serie - S06E05 [1080p]", ["B5.S06E05.mkv"], [(6, 5)], 90)
    casa.pasa(HORA)
    casa.pasa(DIA)
    assert set(casa.bajando) == {"a", "c"}


def test_a_pack_chosen_for_several_is_added_once(casa):
    casa.ofrece("a", "[A] Mi Serie - S06 [720p]", [cap(n) for n in (1, 2, 3, 4)], [(6, n) for n in (1, 2, 3, 4)])
    cod = {n: opciones(casa, n)["opciones"][0]["opcion"] for n in (2, 3)}
    casa.seguir(omitidos=[[6, 1], [6, 4]], elegidas=[{"opcion": c, "episodio": [6, n]} for n, c in cod.items()])
    casa.pasa()
    assert casa.bajando == {"a": [cap(2), cap(3)]}


def test_a_season_episode_by_episode_without_following(casa):
    versiones(casa, 1, 2, 3)
    cod = {n: {o["equipo"]: o["opcion"] for o in opciones(casa, n)["opciones"]} for n in (1, 2, 3)}
    assert opciones(casa)["opciones"] == [] and opciones(casa)["faltan"] == [1, 2, 3, 4]
    u, b = "/api/medios/temporada", {"id": IID, "temporada": 6}
    r = casa.p.post(u, json={**b, "elegidas": [{"opcion": cod[n]["A"], "episodio": [6, n]} for n in (1, 3)]}).json()
    assert r == {"ok": True, "fallos": []} and casa.s.d == {}
    casa.pasa()
    assert set(casa.bajando) == {"1", "3"}
    assert casa.p.post(u, json={**b, "elegidas": [{"opcion": "nada", "episodio": [6, 1]}]}).status_code == 410


def test_says_when_a_stuck_one_will_be_changed(casa):
    casa.tengo((6, 1), (6, 2), (6, 3))
    a = casa.ofrece("a", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)])
    casa.seguir()
    casa.pasa()
    casa.qb.baja(a, 0.1)
    casa.pasa(60)

    def cambia():
        return next(d for v in casa.p.get("/api/medios/descargas").json()["titulos"] for d in v["descargas"])["cambia"]
    assert cambia() is None
    desde = casa.reloj.t
    casa.pasa(600)
    assert cambia() == desde + PARADO
    # El panel se reinicia: no se empieza a contar de cero
    casa.g._mov.clear()
    casa.qb.ts[a]["activo"] = desde
    casa.pasa(60)
    assert cambia() == desde + PARADO
    casa.qb.baja(a, 0.8)  # más de la mitad: se le da más tiempo
    casa.pasa(60)
    casa.pasa(PARADO + 60)
    assert not casa.p.portal.call(casa.g.qbit().torrents)[0]["done"] and cambia() is not None


def test_chosen_ones_are_checked(casa):
    casa.ofrece("a", "Mi.Serie.S06E01", [cap(1)], [(6, 1)])
    c = opciones(casa, 1)["opciones"][0]["opcion"]
    casa.seguir(estado=410, elegidas=[{"opcion": "nada", "episodio": [6, 1]}])
    casa.seguir(estado=400, elegidas=[{"opcion": c, "episodio": [5, 1]}])
    casa.seguir(estado=400, omitidos=[[6, 99]])
    casa.seguir(estado=400, como={"equipo": 1})
    assert casa.s.d == {}


@pytest.mark.parametrize("roto", ["ssh", "disco"])
def test_if_the_library_cannot_be_read_nothing_is_downloaded(casa, roto):
    from app.ssh import SSHError

    async def cae(*a, **k):
        raise SSHError("x")
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(n) for n in (1, 2, 3, 4)], [(6, n) for n in (1, 2, 3, 4)])
    bien = casa.p.ctx.ssh.run
    if roto == "ssh":
        casa.p.ctx.ssh.run = cae
    else:
        casa.disco.rename(casa.disco.with_name("otro"))
    casa.seguir()
    casa.pasa()
    assert casa.bajando == {}
    casa.p.ctx.ssh.run = bien
    if roto == "disco":
        casa.disco.with_name("otro").rename(casa.disco)
    casa.pasa(HORA + 1)
    assert casa.bajando == {} and casa.buscando == []


# --- a mano -------------------------------------------------------------------------------------------------------

def opciones(casa, ep=None, **kw):
    return casa.p.get("/api/medios/opciones", params={"tipo": "series", "id": IID, "temporada": 6, **({"episodio": ep} if ep else {}), **kw}).json()


def test_by_hand_one_episode_of_a_pack_or_the_missing_ones(casa):
    casa.tengo((6, 1))
    casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(n) for n in (1, 2, 3, 4)], [(6, n) for n in (1, 2, 3, 4)])
    casa.ofrece("c", "Mi.Serie.S06E01-02.1080p", [cap(1), cap(2)], [(6, 1), (6, 2)])
    r = opciones(casa)
    assert r["faltan"] == [2, 3, 4] and [o["nombre"][:13] for o in r["opciones"]] == ["Mi.Serie.S06."]  # «E01-02» no es la temporada
    o = opciones(casa, 3)["opciones"][0]["opcion"]
    u = "/api/medios/anadir"
    assert casa.p.post(u, json={"opcion": o}).status_code == 409 and casa.p.post(u, json={"opcion": o, "solo": "x"}).status_code == 400
    assert casa.p.post(u, json={"opcion": o, "solo": "este"}).status_code == 200
    casa.pasa()
    assert casa.bajando == {"a": [cap(3)]}
    assert casa.p.post(u, json={"opcion": r["opciones"][0]["opcion"], "solo": "faltan"}).status_code == 200  # el mismo torrent
    casa.pasa()
    assert casa.bajando == {"a": [cap(2), cap(3), cap(4)]} or casa.bajando == {"a": [cap(3)]}


def test_by_hand_changing_one_you_have_waits_for_the_new_one(casa):
    a = casa.ofrece("a", "Mi.Serie.S06E04.720p", ["a.S06E04.mkv"], [(6, 4)], 90)
    b = casa.ofrece("b", "Mi.Serie.S06E04.1080p", ["b.S06E04.mkv"], [(6, 4)], 80)
    ops = {o["calidad"]: o["opcion"] for o in opciones(casa, 4)["opciones"]}
    casa.p.post("/api/medios/anadir", json={"opcion": ops["720p"]})
    casa.pasa()
    casa.qb.baja(a)
    casa.pasa()
    assert casa.p.post("/api/medios/anadir", json={"opcion": ops["1080p"], "cambiar": "0" * 40}).status_code == 404
    assert casa.p.post("/api/medios/anadir", json={"opcion": ops["1080p"], "cambiar": a}).status_code == 200
    casa.pasa()
    casa.qb.baja(b, 0.5)
    casa.pasa()
    assert set(casa.bajando) == {"a", "b"}
    casa.qb.baja(b)
    casa.pasa()
    assert set(casa.bajando) == {"b"} and [x.name for x in casa.disco.rglob("*.mkv")] == [suyo(4)]


def test_the_one_you_have_comes_first(casa):
    for i, h in enumerate("abcdef1"):
        casa.ofrece(h, f"Mi.Serie.S06E04.1080p.{h}", [f"{h}.S06E04.mkv"], [(6, 4)], 900 - i)
    ultima = casa.ofrece("2", "Mi.Serie.S06E04.480p", ["x.S06E04.mkv"], [(6, 4)], 2)
    q = {"tipo": "series", "id": IID, "temporada": 6, "episodio": 4}
    todas = casa.p.get("/api/medios/opciones", params={**q, "limite": 50}).json()["opciones"]
    assert todas[-1]["hash"] == ultima
    assert casa.p.post("/api/medios/anadir", json={"opcion": todas[-1]["opcion"]}).status_code == 200
    ops = casa.p.get("/api/medios/opciones", params=q).json()["opciones"]
    assert len(ops) == 5 and ops[0]["hash"] == ultima and ops[1]["hash"] == todas[0]["hash"]


def test_the_old_one_gives_its_place_in_the_queue(casa):
    a = casa.ofrece("a", "Mi.Serie.S06E04.720p", ["a.S06E04.mkv"], [(6, 4)], 90)
    b = casa.ofrece("b", "Mi.Serie.S06E04.1080p", ["b.S06E04.mkv"], [(6, 4)], 80)
    ops = {o["calidad"]: o["opcion"] for o in opciones(casa, 4)["opciones"]}
    casa.p.post("/api/medios/anadir", json={"opcion": ops["720p"]})
    casa.pasa()
    casa.qb.baja(a, 0.3)
    casa.p.post("/api/medios/anadir", json={"opcion": ops["1080p"], "cambiar": a})
    casa.qb.ts[b]["state"] = "queuedDL"
    casa.pasa()
    assert casa.qb.ts[a]["paused"] and set(casa.bajando) == {"a", "b"}
    assert casa.p.delete(f"/api/medios/descargas/{b}?archivos=true").status_code == 200  # se arrepiente: sigue el de antes
    assert not casa.qb.ts[a]["paused"] and set(casa.bajando) == {"a"}


def test_the_same_file_in_two_torrents_is_not_deleted(casa):
    a = casa.ofrece("a", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)], 90)
    b = casa.ofrece("b", "Mi.Serie.S06E04.1080p", [cap(4)], [(6, 4)], 80)
    ops = {o["calidad"]: o["opcion"] for o in opciones(casa, 4)["opciones"]}
    for q, h in (("720p", a), ("1080p", b)):
        casa.p.post("/api/medios/anadir", json={"opcion": ops[q]})
        casa.pasa()
        casa.qb.baja(h)
    assert casa.p.delete(f"/api/medios/descargas/{a}?archivos=true").status_code == 200
    assert list(casa.disco.rglob(cap(4))) and set(casa.bajando) == {"b"}


def test_what_is_half_downloaded_is_not_owned(casa):
    a = casa.ofrece("a", "Mi.Serie.S06E04.720p", [cap(4)], [(6, 4)])
    casa.p.post("/api/medios/anadir", json={"opcion": opciones(casa, 4)["opciones"][0]["opcion"]})
    casa.pasa()
    casa.qb.baja(a, 0.5)
    assert casa.p.delete(f"/api/medios/descargas/{a}").status_code == 200  # sin borrar: ahí queda a medias, y ya nadie lo sabe
    assert casa.p.put(f"/api/medios/descargas/{a}", json={"pausa": True}).status_code == 404


@pytest.mark.parametrize("b", [{"temporadas": [9]}, {"temporadas": "6"}, {"temporadas": [True]}, {"temporadas": []}, {"idioma": "fr"}])
def test_bad_requests(casa, b):
    casa.seguir(estado=400, **b)


def test_a_key_cannot_follow_nor_remove(panel):  # noqa: F811
    c = bot(panel)
    assert c.get("/api/medios/seguidas").status_code == 200 and c.put(f"/api/medios/seguidas/{IID}", json={}).status_code == 403
    assert c.delete(f"/api/medios/seguidas/{IID}").status_code == 403 and c.delete(f"/api/medios/descargas/{'a' * 40}").status_code == 403


def test_a_guest_does_not_take_over_what_is_there(casa):
    casa.qb.libre = lambda: _nada()
    a = casa.ofrece("a", "Mi.Serie.S06.1080p", [cap(n) for n in (1, 2, 3, 4)], [(6, n) for n in (1, 2, 3, 4)])
    def pide(quien, n):
        async def f():
            contesta = casa.p.ctx.telegram.contesta
            d = await contesta({"id": quien, "nombre": "Ana"}, None, f"o|series|{IID}|6|{n}")
            boton = next(b["boton"] for f in d["botones"] for b in f if b["boton"].startswith("a|"))
            return (await contesta({"id": quien, "nombre": "Ana"}, None, boton))["texto"]
        return casa.p.portal.call(f)
    assert "Añadido" in pide("8", 1)
    antes = dict(casa.g.fichas.d[a])
    assert "ya está en el servidor" in pide("9", 2) and "ya está en el servidor" in pide("8", 1)
    assert casa.g.fichas.d[a] == antes and len(casa.hook.avisos.usos["8"]) == 1 and not casa.hook.avisos.usos["9"]
    assert "Añadido" in pide("8", 2)  # otro capítulo de su mismo pack, sí


async def _nada():
    return None


def test_a_key_cannot_replace_a_download(casa):
    assert bot(casa.p).post("/api/medios/anadir", json={"opcion": "x", "cambiar": "a" * 40}).status_code == 403


# --- nombres y carpetas -------------------------------------------------------------------------------------------

def arch(*ns):
    return [{"nombre": n, "tamano": 300 * MB, "bajado": True} for n in ns]


@pytest.mark.parametrize("pack, mapa, mas, sale", [
    (None, {"x [1080p].MKV": (6, 1)}, ["x [1080p].es.srt", "web.url"], {"x [1080p].MKV": "Mi Serie S06E01.mkv", "x [1080p].es.srt": "Mi Serie S06E01.es.srt"}),
    ("temporada", {"S1/[G] X - 29.mkv": (2, 1)}, ["S1/Subs/[G] X - 29/2_Spanish.srt"],
     {"S1/[G] X - 29.mkv": "Mi Serie S02E01.mkv", "S1/Subs/[G] X - 29/2_Spanish.srt": "S1/Subs/Mi Serie S02E01/2_Spanish.srt"}),
    ("varias", {"P/T1/1x02.avi": (1, 2)}, [], {"P/T1/1x02.avi": "Season 01/Mi Serie S01E02.avi"}),
    ("temporada", {"X S01E01E02.mkv": (1, 1), "X S01E03.mkv": (1, 3)}, [], {"X S01E03.mkv": "Mi Serie S01E03.mkv"}),  # dos en uno: perdería el 2
    ("temporada", {"X S01E01.mkv": (1, 1), "X S01E01 v2.mkv": (1, 1)}, [], {}),
    (None, {"Mi Serie S06E01.mkv": (6, 1)}, [], {})])
def test_the_name_of_each_file(pack, mapa, mas, sale):
    assert plan({"titulo": "Mi Serie", "pack": pack}, arch(*mapa, *mas), mapa, PLANTILLA) == sale


def test_names_stay_safe():
    assert nombre(PLANTILLA, "../A: B/{episodio}", 1, 2) == "A - B {episodio} S01E02"


def test_never_over_another_file(casa):
    a = casa.ofrece("a", "Mi.Serie.S06E04.720p", ["a.S06E04.mkv"], [(6, 4)], 90)
    video(casa.disco, f"Series/Mi Serie/Season 06/{suyo(4)}")
    casa.p.post("/api/medios/anadir", json={"opcion": opciones(casa, 4)["opciones"][0]["opcion"]})
    casa.pasa()
    casa.qb.baja(a)
    casa.pasa(60)
    assert casa.bajando["a"] == ["a.S06E04.mkv"] and casa.hook.fichas.d[a]["nombrar"]
    casa.pasa(INSISTIR + 1)
    assert casa.bajando["a"] == ["a.S06E04.mkv"] and not casa.hook.fichas.d[a]["nombrar"]


def anime(casa, **ficha):
    casa.hook.opts["carpeta_anime"] = "Anime"
    casa.ficha = ficha
    return casa.ofrece("a", "Mi.Serie.S06E04.1080p", ["a.S06E04.mkv"], [(6, 4)])


def test_anime_goes_to_its_folder(casa):
    a = anime(casa, country="Japan", genres=["Animation"])
    r = opciones(casa, 4)
    assert r["carpeta"] == {"anime": True, "nombres": ["Series", "Anime"]}
    r = opciones(casa, 4, todos=True)
    assert casa.p.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]}).json()["carpeta"] == "/downloads/Anime/Mi Serie/Season 06"
    casa.pasa()
    casa.qb.baja(a)
    casa.pasa()
    f = casa.disco / "Anime/Mi Serie/Season 06" / suyo(4)
    assert f.exists()
    # Se cambia de idea: lo que hay se va con ella, y los subtítulos que se le añadieron también
    f.with_suffix(".es.srt").write_text("x")
    casa.hook.fichas.d[a]["videos"] = {suyo(4): "bajados"}
    u = f"/api/medios/carpeta/series/{IID}"
    assert bot(casa.p).put(u, json={"anime": False}).status_code == 403 and casa.p.put(u, json={"anime": 1}).status_code == 400
    assert casa.p.put(u, json={"anime": False}).json() == {"carpeta": {"anime": False, "nombres": ["Series", "Anime"]}, "movidas": 1}
    assert sorted(x.name for x in (casa.disco / "Series/Mi Serie/Season 06").iterdir()) == ["Mi Serie S06E04.es.srt", suyo(4)]
    assert casa.p.put(u, json={"anime": False}).json()["movidas"] == 0
    # Al borrarla, se van también sus subtítulos
    casa.p.delete(f"/api/medios/descargas/{a}", params={"archivos": True})
    assert not [x for x in casa.disco.rglob("*") if x.is_file()]


@pytest.mark.parametrize("ficha", [{"country": None, "genres": ["Animation"]}, {"country": "United States, Japan", "genres": ["Animation"]}])
def test_if_the_tags_do_not_say_it_asks(casa, ficha):
    anime(casa, **ficha)
    cod = opciones(casa, 4, todos=True)["opciones"][0]["opcion"]
    r = casa.p.post("/api/medios/anadir", json={"opcion": cod})
    assert r.status_code == 409 and "elige antes la carpeta" in r.json()["detail"] and not casa.qb.ts
    casa.seguir(409)
    assert not casa.s.d
    assert casa.p.post("/api/medios/anadir", json={"opcion": cod, "carpeta": "anime"}).json()["carpeta"].startswith("/downloads/Anime/")
    assert opciones(casa, 4)["carpeta"]["anime"] is True  # queda dicho para ese título


def test_the_bot_asks_too(casa):
    anime(casa, country=None, genres=["Animation"])
    d = habla(casa.p, boton=f"o|series|{IID}|6|4|*")
    d = pulsa(casa.p, d, "⬇ 1")
    assert "es anime" in d["texto"] and not casa.qb.ts
    assert "Añadido" in pulsa(casa.p, d, "Anime")["texto"] and next(iter(casa.qb.ts.values()))["_dir"].startswith("/downloads/Anime/")


@pytest.mark.parametrize("tope,baja", [(1080, False), (720, False), (2160, True), (0, True)])
def test_no_more_than_the_max_quality_on_its_own(casa, tope, baja):
    casa.hook.opts["calidad_max"] = tope
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    casa.ofrece("e", "[A] Mi Serie - S06E05 [2160p]", ["E5.S06E05.mkv"], [(6, 5)], 900)
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == ({"e"} if baja else set())
    assert [o["calidad"] for o in opciones(casa, 5)["opciones"]] == ["2160p"]  # en la lista sale igual


def test_the_max_quality_caps_the_upgrade_too(casa):
    casa.hook.opts["calidad_max"] = 720
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    a = casa.ofrece("a", "[C] Mi Serie - S06E05 [480p]", ["C5.S06E05.mkv"], [(6, 5)], 50)
    casa.pasa(DIA + HORA)
    casa.qb.baja(a)
    casa.pasa(60)
    casa.ofrece("b", "[A] Mi Serie - S06E05 [1080p]", ["B5.S06E05.mkv"], [(6, 5)], 90)
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"a"}
    casa.ofrece("c", "[A] Mi Serie - S06E05 [720p]", ["D5.S06E05.mkv"], [(6, 5)], 90)
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"a", "c"}


def test_a_version_picked_by_hand_passes_the_max(casa):
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir(como={"equipo": "A", "calidad": "2160p", "nombre": "[A] Mi Serie - S06E01 [2160p]"})
    casa.ofrece("e", "[A] Mi Serie - S06E05 [2160p]", ["E5.S06E05.mkv"], [(6, 5)], 900)
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == {"e"}


SUBS = "\n🇬🇧 / 🇵🇹 / 🇪🇸 / 🇫🇷"  # las banderas de sus subtítulos


def test_the_language_comes_before_the_seeds(casa):
    casa.ficha = {"country": "United States"}
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    casa.ofrece("a", "mi.serie.s06e05.1080p.web.h264-cakes", ["a.mkv"], [(6, 5)], 293, idioma=SUBS)
    casa.ofrece("b", "Mi Serie [HDTV 720p][Cap.605]", ["Mi Serie [HDTV 720p][Cap.605].mkv"], [(6, 5)], 3, idioma=" 🇪🇸")
    r = opciones(casa, 5)["opciones"]
    assert [(o["hash"][0], o["dudoso"]) for o in r] == [("b", False), ("a", True)]
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == {"b"}


def test_if_it_is_not_in_spanish_another_is_looked_for(casa):
    casa.ficha = {"country": "United States"}
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    a = casa.ofrece("a", "mi.serie.s06e05.1080p.web.h264-cakes", ["a.S06E05.mkv"], [(6, 5)], 293, idioma=SUBS)
    casa.pasa(DIA + HORA)
    casa.qb.baja(a)
    casa.pasa(60)
    casa.ofrece("c", "Mi Serie 1080p WEB", ["c.S06E05.mkv"], [(6, 5)], 90, idioma=SUBS)
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"a"}  # lo de las banderas no lo arregla: no se cambia
    casa.g.fichas.d[a]["sin_es"] = True  # lo que dice ffprobe al terminar
    casa.pasa(DIA / 2)
    assert set(casa.bajando) == {"a"}  # no hay otro en español: se queda
    b = casa.ofrece("b", "Mi Serie [HDTV 720p][Cap.605]", ["b.S06E05.mkv"], [(6, 5)], 3, idioma=" 🇪🇸")
    casa.pasa(HORA + 1)
    assert set(casa.bajando) == {"a", "b"}
    casa.qb.baja(b)
    casa.pasa(60)
    assert set(casa.bajando) == {"b"}


def test_dual_is_not_spanish_and_old_ones_are_fixed_too(casa):
    casa.ficha = {"country": "United States"}
    casa.fechas[(6, 5)] = -30  # salió hace un mes
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    a = casa.ofrece("a", "Mi.Serie.S06E05.1080p.WEB-DL.DUAL.5.1", ["a.S06E05.mkv"], [(6, 5)], 90, idioma="\n🇪🇸 / 🇧🇷 / 🇬🇧")
    casa.pasa(DIA + HORA)
    assert set(casa.bajando) == {"a"}
    casa.qb.baja(a)
    casa.pasa(60)
    assert opciones(casa, 5)["opciones"][0]["dudoso"]
    casa.g.fichas.d[a]["sin_es"] = True  # ffprobe: portugués e inglés
    casa.ofrece("b", "Mi Serie [HDTV 720p][Cap.605]", ["b.S06E05.mkv"], [(6, 5)], 3, idioma=" 🇪🇸")
    casa.pasa(DIA / 2)
    assert set(casa.bajando) == {"a", "b"}


def test_one_asked_by_hand_that_nobody_shares_is_changed_for_one_alike(casa):
    casa.ofrece("a", "Mi.Serie.S06E04.1080p.A", ["a.S06E04.mkv"], [(6, 4)], 90)
    casa.ofrece("b", "Mi.Serie.S06E04.720p", ["b.S06E04.mkv"], [(6, 4)], 900)
    casa.ofrece("c", "Mi.Serie.S06E04.1080p.C", ["c.S06E04.mkv"], [(6, 4)], 20)
    casa.ofrece("d", "Mi.Serie.S06E04.1080p.D", ["d.S06E04.mkv"], [(6, 4)], 0)
    r = opciones(casa, 4)["opciones"]
    assert "d" not in [o["hash"][0] for o in r]  # sin seeds, ni sale
    a = "a" * 40
    casa.qb.mudos.add(a)
    assert casa.p.post("/api/medios/anadir", json={"opcion": next(o["opcion"] for o in r if o["hash"] == a)}).status_code == 200
    casa.pasa(60)
    casa.pasa(SIN_METADATOS + 60)
    assert set(casa.bajando) == {"a"}  # parado, pero aún no ha pasado la hora
    assert casa.pasa(PARADO) == ["Mi Serie 6x04: no arrancaba, nadie lo comparte. Lo cambio por «Mi.Serie.S06E04.1080p.C Castellano»"]
    assert set(casa.bajando) == {"a", "c"}  # el de la misma calidad, no el de más seeds
    casa.qb.baja("c" * 40, 0.1)
    casa.pasa(60)
    assert set(casa.bajando) == {"c"} and not casa.g.fichas.d["c" * 40].get("auto")
    assert "a" not in [o["hash"][0] for o in opciones(casa, 4)["opciones"]]  # ese ya no se enseña


def test_if_there_is_none_alike_it_says_so(casa):
    casa.ofrece("a", "Mi.Serie.S06E04.1080p.A", ["a.S06E04.mkv"], [(6, 4)], 90)
    casa.ofrece("b", "Mi.Serie.S06E04.1080p.B", ["b.S06E04.mkv"], [(6, 4)], 90, idioma="\n🇬🇧 / 🇵🇹 / 🇪🇸 / 🇫🇷")
    a = "a" * 40
    casa.qb.mudos.add(a)
    casa.p.post("/api/medios/anadir", json={"opcion": next(o["opcion"] for o in opciones(casa, 4)["opciones"] if o["hash"] == a)})
    casa.pasa(60)
    casa.pasa(SIN_METADATOS + 60)
    assert casa.pasa(PARADO) == ["Mi Serie 6x04: no arranca y no hay otra opción igual. Puedes elegir otra en el Indexador"]
    assert set(casa.bajando) == {"a"}  # la de banderas dudosas no vale


@pytest.mark.parametrize("estado,emision", [("Continuing", True), ("Ended", False), (None, True)])
def test_whether_it_is_still_airing(casa, estado, emision):
    casa.ficha = {"status": estado} if estado else {}
    casa.tengo(*((6, n) for n in (1, 2, 3, 4)))
    casa.seguir()
    casa.pasa(60)
    s = casa.p.get("/api/medios/seguidas").json()["series"][0]
    assert s["emision"] is emision and s["proximo"]["episodio"] == "6x05"
