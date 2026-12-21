"""Medios: reconocer un título por su nombre, saber qué hay ya en el servidor y seguir series."""
import shutil
import subprocess
import time

import pytest

from tests.medios_gustos import GUSTOS
from app.modules.medios.biblioteca import Biblioteca, sin_fantasmas
from app.modules.medios.perfiles import marcar
from app.modules.medios.pool import ordenar
from app.modules.medios.subtitulos import episodio_de
from app.modules.medios.titulos import marcar_raros, normal, partir
from app.ssh import SSHError
from tests.medios_fakes import H1, H2, H3, Reloj, opts, stream
from tests.test_medios_api import con_torrentio, panel  # noqa: F401 — fixture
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
    assert [o["hash"] for o in ops if o["raro"]] == [H1] and ordenar(ops, GUSTOS)[-1]["hash"] == H1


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
        create table BaseItems(Id, Type, Name, OriginalTitle, ProductionYear, ParentIndexNumber, IndexNumber, SeriesId, IsVirtualItem, Path);
        create table BaseItemProviders(ItemId, ProviderId, ProviderValue);
        insert into BaseItems values ('p','X.Movies.Movie','La Película',null,2009,null,null,null,0,null), ('s','X.TV.Series','Mía','Mine',2020,null,null,null,0,null),
          ('e1','X.TV.Episode','a',null,null,null,3,'s',0,null), ('e2','X.TV.Episode','b',null,null,2,1,'s',0,null), ('e3','X.TV.Episode','c',null,null,2,2,'s',1,null);
        insert into BaseItemProviders values ('p','Imdb','tt0000001'), ('s','Imdb','tt0000002'), ('s','Tmdb','9');""")
    b = Biblioteca(opts(carpeta_host=str(tmp_path / "nada"), jellyfin_db=str(db)), SSH())
    assert await b.de(PELI) is True and await b.de(SER) == {(1, 3), (2, 1)}


def test_jellyfin_lists_what_is_gone_or_half_downloaded():
    filas = [{"r": r} for r in ("/Media/Series/X/1.mkv", "/Media/Series/X/2.mkv", "/Media/Series/X/3.mkv", "/Media/Y.mkv", "/otro/Z.mkv", None)]
    todas = {"Series/X/1.mkv", "Series/X/2.mkv", "Y.mkv"}
    assert [x["r"] for x in sin_fantasmas(filas, todas, todas - {"Series/X/2.mkv"})] == ["/Media/Series/X/1.mkv", "/Media/Y.mkv", "/otro/Z.mkv", None]
    assert sin_fantasmas(filas, set(), set()) == filas  # sus carpetas son otras
    muchas = [{"r": f"/otra/{i}.mkv"} for i in range(9)]
    assert sin_fantasmas(muchas, {"3.mkv"}, {"3.mkv"}) == muchas  # una coincidencia suelta no dice nada


@pytest.mark.parametrize("db", ["", "/no/existe.db"])
async def test_without_access_nothing_is_marked(db):
    assert await Biblioteca(opts(jellyfin_db=db, carpeta_host="/no/existe"), SSH()).de(SER) == set()
    assert await Biblioteca(opts(jellyfin_db=db), SSH(falla=True)).de(PELI) is False


# --- por la API ---------------------------------------------------------------------------------------------------

def test_owned_and_on_the_way(panel, tmp_path):  # noqa: F811
    d = tmp_path / "v"
    video(d, "Pioneer.One.S01E02.mkv")
    panel.ctx.ssh.run = SSH().run
    panel.ctx.cfg.mod("medios")["carpeta_host"] = str(d)
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E01.1080p")])
    assert panel.get("/api/medios/tengo", params={"ids": "tt1748166"}).json() == {}  # aún no se ha enseñado
    r = opciones(panel).json()
    assert r["tengo"] is False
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
    assert "1x01" in str(j) and "1x02" not in str(j)  # el 2 ya está
