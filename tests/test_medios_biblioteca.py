"""Medios: reconocer un título por su nombre, saber qué hay ya en el servidor y seguir series."""
import shutil
import subprocess
import time

import pytest

from app.modules.medios.biblioteca import Biblioteca
from app.modules.medios.perfiles import marcar
from app.modules.medios.pool import ordenar
from app.modules.medios.seguidas import DIA, HORA, Seguidas
from app.modules.medios.subtitulos import episodio_de
from app.modules.medios.titulos import marcar_raros, normal, partir
from app.ssh import SSHError
from tests.medios_fakes import H1, H2, H3, Reloj, opts, stream
from tests.test_medios_api import bot, con_torrentio, panel  # noqa: F401 — fixture
from tests.test_medios_perfiles import op, opciones


@pytest.mark.parametrize("nombre, esperado", [
    ("[Grupo] Mi Serie - 07 (BD 1080p).mkv", ("mi serie", None)), ("Mi.Pelicula.2009.1080p.BluRay.x264-GRP.mkv", ("mi pelicula", 2009)),
    ("1995 - Diario de algo.mp4", ("diario de algo", 1995)), ("Mi Serie [HDTV 1080p][Cap.601]", ("mi serie", None)),
    ("Ídolos del aire: parte & fin (1986).avi", ("idolos del aire parte and fin", 1986)), ("Mi.Serie.S02E03.Algo.mkv", ("mi serie", None)),
    ("Journey's End S1", ("journeys end", None)), ("2012.2009.1080p.mkv", ("2012", 2009))])
def test_title_in_a_name(nombre, esperado):
    assert partir(nombre) == esperado


def test_spanish_episode_numbers():
    assert episodio_de("Mi Serie [HDTV 1080p][Cap.601].mkv", None) == (6, 1)
    assert episodio_de("Mi Serie [Cap.1012].mkv", None) == (10, 12)


def test_another_title_goes_last():
    ops = [op("[A] Otra Cosa - 01 (1080p)", hash=H1, seeds=900), op("Mi Serie S01E01", hash=H2, seeds=5),
           *(op(f"Watashi no Serye S01E01 {i}", hash=str(i) * 40) for i in range(3)), op("Traducida 2020 Castellano", hash=H3),
           op("Тайны", hash="d" * 40)]
    marcar(ops, "vos", "ja")
    marcar_raros(ops, ["Mi Serie"])
    # El otro nombre que usan muchos, lo doblado (va con el título traducido) y lo que no se puede leer, no son raros
    assert [o["hash"] for o in ops if o["raro"]] == [H1] and ordenar(ops)[-1]["hash"] == H1


# --- biblioteca ---------------------------------------------------------------------------------------------------

class SSH:
    def __init__(self, falla=False):
        self.falla, self.n = falla, 0

    async def run(self, cmd, timeout=15, input=None):
        self.n += 1
        if self.falla:
            raise SSHError("x")
        return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True).stdout


def video(base, ruta):
    f = base / ruta
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "wb") as fh:
        fh.truncate(30 * 1024 ** 2)


PELI = {"id": "tt0000001", "tipo": "movie", "titulo": "The Film", "anio": 2009}
SER = {"id": "tt0000002", "tipo": "series", "titulo": "Mi Serie", "anio": 2020}


async def test_files(tmp_path):
    d = tmp_path / "con 'comilla"
    for r in ("Anime/Mi Serie/Temporada 2/[G] Mi Serie - 04 [1080p].mkv", "Series/Mi.Serie.S01E02.mkv", "The.Film.2010.mkv", "Otra (1999).mp4"):
        video(d, r)
    (d / "The Film 2 (2009).mkv").write_bytes(b"x")  # demasiado pequeño
    ssh, reloj = SSH(), Reloj()
    b = Biblioteca(opts(carpeta_host=str(d)), ssh, reloj)
    assert await b.de(SER) == {(2, 4), (1, 2)} and await b.de(PELI) is True
    assert await b.de({**PELI, "titulo": "Otra"}) is False  # otro año: no es esa
    assert await b.de({**PELI, "titulo": "Anime"}) is False and await b.de({**SER, "titulo": "Temporada 2"}) == set()
    assert ssh.n == 1  # se recuerda unos minutos
    reloj.t += 301
    await b.de(PELI)
    assert ssh.n == 2


@pytest.mark.skipif(not shutil.which("sqlite3"), reason="sin sqlite3")
async def test_jellyfin_knows_them_by_id(tmp_path):
    db = tmp_path / "jellyfin.db"
    subprocess.run(["sqlite3", db], check=True, text=True, input="""
        create table BaseItems(Id, Type, Name, OriginalTitle, ProductionYear, ParentIndexNumber, IndexNumber, SeriesId, IsVirtualItem);
        create table BaseItemProviders(ItemId, ProviderId, ProviderValue);
        insert into BaseItems values ('p','X.Movies.Movie','La Película',null,2009,null,null,null,0), ('s','X.TV.Series','Mía','Mine',2020,null,null,null,0),
          ('e1','X.TV.Episode','a',null,null,null,3,'s',0), ('e2','X.TV.Episode','b',null,null,2,1,'s',0), ('e3','X.TV.Episode','c',null,null,2,2,'s',1);
        insert into BaseItemProviders values ('p','Imdb','tt0000001'), ('s','Imdb','tt0000002'), ('s','Tmdb','9');""")
    b = Biblioteca(opts(carpeta_host=str(tmp_path / "nada"), jellyfin_db=str(db)), SSH())
    assert await b.de(PELI) is True and await b.de(SER) == {(1, 3), (2, 1)}


@pytest.mark.parametrize("db", ["", "/no/existe.db"])
async def test_without_access_nothing_is_marked(db):
    assert await Biblioteca(opts(jellyfin_db=db, carpeta_host="/no/existe"), SSH()).de(SER) == set()
    assert await Biblioteca(opts(jellyfin_db=db), SSH(falla=True)).de(PELI) is False


# --- seguir series ------------------------------------------------------------------------------------------------

def fecha(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class Mundo:
    """Una serie con un capítulo viejo, uno que sale mañana y otro en una semana."""
    def __init__(self, tmp_path):
        self.reloj, self.tengo, self.hay, self.pedidos = Reloj(), set(), {}, []
        self.t = {"id": "tt0000002", "titulo": "Mi Serie", "temporadas": [{"temporada": 1, "episodios": [
            {"episodio": n, "fecha": fecha(self.reloj.t + d * DIA)} for n, d in ((1, -9), (2, 1), (3, 8))]},
            {"temporada": 0, "episodios": [{"episodio": 1, "fecha": fecha(self.reloj.t + DIA)}]}]}

        async def titulo(iid):
            return self.t

        async def tengo(t):
            return self.tengo

        async def poner(t, s, e, idioma, edad):
            self.pedidos.append((s, e, idioma, round(edad / HORA)))
            return self.hay.get((s, e))
        self.args = (str(tmp_path), titulo, tengo, poner, self.reloj)
        self.s = Seguidas(*self.args)

    async def pasa(self, segundos=0):
        self.reloj.t += segundos
        a = await self.s.tick(self.reloj.t)
        if self.s.tarea:
            await self.s.tarea
        return a + await self.s.tick(-1)


async def test_only_new_episodes_once_each(tmp_path):
    m = Mundo(tmp_path)
    m.s.seguir(m.t, "ja")
    assert m.s.vista()[0]["proximo"]["episodio"] == "1x02"
    assert await m.pasa() == [] and m.pedidos == []  # los que ya habían salido, no
    await m.pasa(DIA + HORA)
    assert m.pedidos == [(1, 2, "ja", 1)] and m.s.vista()[0]["buscando"] == ["1x02"]
    await m.pasa(60)
    assert len(m.pedidos) == 1  # no se insiste hasta dentro de una hora
    m.hay[1, 2] = "Mi.Serie.S01E02"
    assert await m.pasa(HORA) == ["Mi Serie 1x02: ha salido y se está descargando (Mi.Serie.S01E02)"]
    m.s = Seguidas(*m.args)  # se reinicia el panel
    await m.pasa(DIA)
    assert len(m.pedidos) == 2 and m.s.vista()[0] == {"id": "tt0000002", "titulo": "Mi Serie", "idioma": "ja", "buscando": [],
                                                     "proximo": {"episodio": "1x03", "cuando": m.reloj.t + 8 * DIA - 2 * DIA - 2 * HORA - 60}}


async def test_what_you_have_is_not_downloaded_and_it_gives_up(tmp_path):
    m = Mundo(tmp_path)
    m.s.seguir(m.t, "")
    m.tengo = {(1, 2)}
    assert await m.pasa(2 * DIA) == [] and m.pedidos == []
    await m.pasa(7 * DIA)
    avisos = await m.pasa(31 * DIA)
    assert len(avisos) == 1 and "1x03" in avisos[0] and "Dejo de buscarlo" in avisos[0]
    assert await m.pasa(DIA) == []


async def test_one_that_fails_does_not_stop_and_can_be_dropped(tmp_path):
    m = Mundo(tmp_path)
    m.s.seguir(m.t, "")

    async def rota(iid):
        raise RuntimeError
    m.s.titulo = rota
    await m.pasa()
    assert m.s.d["tt0000002"]["cuando"] == m.reloj.t + HORA
    assert m.s.dejar("tt0000002") is True and m.s.dejar("tt0000002") is False and Seguidas(*m.args).d == {}


# --- por la API ---------------------------------------------------------------------------------------------------

def test_owned_and_on_the_way(panel, tmp_path):  # noqa: F811
    d = tmp_path / "v"
    video(d, "Pioneer.One.S01E02.mkv")
    panel.ctx.ssh.run = SSH().run
    panel.ctx.cfg.mod("medios")["carpeta_host"] = str(d)
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E01.1080p")])
    assert panel.get("/api/medios/tengo", params={"ids": "tt1748166"}).json() == {}  # aún no se ha enseñado
    r = opciones(panel).json()
    assert r["tengo"] is False and r["opciones"][0]["raro"] is False
    assert panel.get("/api/medios/tengo", params={"ids": "tt1748166,x"}).json() == {"tt1748166": {"1": [2]}}
    panel.post("/api/medios/anadir", json={"opcion": r["opciones"][0]["opcion"]})
    assert panel.get("/api/medios/tengo", params={"ids": "tt1748166"}).json() == {"tt1748166": {"1": [1, 2]}}
    assert opciones(panel).json()["tengo"] is True


def test_a_season_skips_what_is_there(panel, tmp_path):  # noqa: F811
    video(tmp_path / "v", "Pioneer.One.S01E02.mkv")
    panel.ctx.ssh.run = SSH().run
    panel.ctx.cfg.mod("medios")["carpeta_host"] = str(tmp_path / "v")
    con_torrentio(panel, [stream(H1, "Pioneer.One.1080p.S01E01")])
    r = panel.post("/api/medios/temporada", json={"id": "tt1748166", "temporada": 1}).json()
    for _ in range(100):
        j = panel.get(f"/api/medios/tareas/{r['tarea']}").json()
        if j["status"] != "running":
            break
        time.sleep(.05)
    assert "1x01" in str(j) and "1x02" not in str(j)


def test_follow_downloads_by_itself(panel):  # noqa: F811
    u = "/api/medios/seguidas"
    assert panel.put(f"{u}/tt1748166", json={"idioma": "fr"}).status_code == 400
    assert panel.put(f"{u}/tt1748166", json={"idioma": "ja"}).status_code == 200
    s = panel.get(u).json()["series"]
    assert [(x["id"], x["titulo"], x["idioma"]) for x in s] == [("tt1748166", "Pioneer One", "ja")]
    con_torrentio(panel, [stream(H1, "Otra.Cosa.S01E02.1080p", 900), stream(H2, "Pioneer.One.S01.1080p", 800), stream(H3, "Pioneer.One.S01E02.VOSE.1080p", 3)])
    hook = next(h for h in panel.ctx.hooks if hasattr(h, "seguidas"))
    poner = hook.seguidas.poner
    t = {**panel.get("/api/medios/titulo/series/tt1748166").json(), "pais": "Japan"}
    assert panel.portal.call(poner, t, 1, 2, "ja", 0) == "Pioneer.One.S01E02.VOSE.1080p"  # ni el pack ni el de otra serie
    assert H3 in panel.qbit.puestos[0][0]
    assert panel.delete(f"{u}/tt1748166").status_code == 200 and panel.delete(f"{u}/tt1748166").status_code == 404


def test_the_first_day_it_waits_for_subtitles(panel):  # noqa: F811
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E02.1080p")])
    poner = next(h for h in panel.ctx.hooks if hasattr(h, "seguidas")).seguidas.poner
    t = {**panel.get("/api/medios/titulo/series/tt1748166").json(), "pais": "Japan", "generos": ["Animation"]}
    assert panel.portal.call(poner, t, 1, 2, "", HORA) is None
    assert panel.portal.call(poner, t, 1, 2, "", 2 * DIA) == "Pioneer.One.S01E02.1080p"


def test_a_key_cannot_follow(panel):  # noqa: F811
    b = bot(panel)
    assert b.get("/api/medios/seguidas").status_code == 200 and b.put("/api/medios/seguidas/tt1748166", json={}).status_code == 403
    assert b.delete("/api/medios/seguidas/tt1748166").status_code == 403
