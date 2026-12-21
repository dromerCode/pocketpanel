"""Medios: al terminar una descarga, mirar si trae subtítulos en español y, si hacen falta, buscarlos. Los guiones de
shell se ejecutan de verdad sobre una carpeta temporal, con un ffprobe y un OpenSubtitles de mentira."""
import asyncio
import json
import os

import httpx
import pytest

from app.modules.medios import subtitulos as S
from app.connections import CONNECTIONS, ConnectionFailed
from app.modules.medios.checks import script
from app.modules.medios.almacen import Almacen
from app.modules.medios.fichas import Fichas
from app.modules.medios.opensubtitles import OpenSubtitles, SubsError, a_texto, elegir, hash_video
from tests.medios_fakes import H1, H2, MB, Reloj, opts
from tests.test_medios_api import panel  # noqa: F401 — fixture
from tests.test_medios_perfiles import opciones
from tests.test_module_api import make
from tests.test_medios_api import con_torrentio
from tests.medios_fakes import stream

SRT = "1\n00:00:01,000 --> 00:00:02,000\n¿Qué?\n"
CLAVES = ("CLAVE-OS", "USUARIO-OS", "CONTRASENA-OS")


def pista(tipo, lang=None, title=None, forced=0):
    tags = {k: v for k, v in (("language", lang), ("title", title)) if v}
    return {"codec_type": tipo, "disposition": {"forced": forced}, **({"tags": tags} if tags else {})}


JA = [pista("video"), pista("audio", "jpn")]


def sub(fid, lang="es", release="X.2020.1080p.BluRay-GRP", **kw):
    return {"attributes": {"language": lang, "release": release, "files": [{"file_id": fid}], "download_count": 10, **kw}}


# --- piezas -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ss, subs_es, audio_es, sabido", [
    (JA, False, False, True),
    ([*JA, pista("subtitle", "spa")], True, False, True),
    ([*JA, pista("subtitle", "es-419")], True, False, True),
    ([*JA, pista("subtitle", "est")], False, False, True),                              # estonio
    ([*JA, pista("subtitle", "spa", forced=1)], False, False, True),                    # solo carteles
    ([*JA, pista("subtitle", "spa", "Forzados")], False, False, True),
    ([*JA, pista("subtitle", None, "Castellano")], True, False, True),
    ([*JA, pista("subtitle", "eng", "Spanish")], False, False, True),                   # manda la etiqueta
    ([pista("audio"), pista("audio", "spa")], False, True, False),
    ([], False, False, False)])
def test_tracks(ss, subs_es, audio_es, sabido):
    assert S.pistas({"streams": ss}) == {"subs_es": subs_es, "audio_es": audio_es, "audio_sabido": sabido}


def test_odd_ffprobe_output():
    assert S.pistas({"streams": [None, {"codec_type": "audio", "tags": None}, {"codec_type": "subtitle", "tags": []}]}) == {
        "subs_es": False, "audio_es": False, "audio_sabido": False}


@pytest.mark.parametrize("x, p, falta", [
    ({"perfil": "vos", "grupo": "vo"}, (False, True), True),
    ({"perfil": "vos", "grupo": "subs"}, (True, True), True),            # dual: se quería en versión original
    ({"perfil": "vos", "grupo": "doblaje"}, (True, True), False),
    ({"perfil": "doblaje", "grupo": "castellano"}, (True, True), False),
    ({"perfil": "doblaje", "grupo": "castellano"}, (False, False), False),  # el archivo no dice nada: se cree el nombre
    ({"perfil": "doblaje", "grupo": "castellano"}, (False, True), True),    # dice que no está en español
    ({"perfil": "doblaje", "grupo": "vo"}, (False, False), True),
    ({"perfil": "vos", "grupo": "vo", "original": "es"}, (False, False), False)])
def test_when_they_are_needed(x, p, falta):
    assert S.hacen_falta(x, {"audio_es": p[0], "audio_sabido": p[1]}) is falta


def test_paths_never_leave_the_folder():
    o = opts(carpeta_base="/downloads", carpeta_host="/mnt/d")
    assert S.en_host(o, "/downloads/Series/X/a.mkv") == "/mnt/d/Series/X/a.mkv"
    assert S.en_host(opts(carpeta_base="/d/"), "/d/a.mkv") == "/d/a.mkv"  # sin Docker: la misma
    for malo in ("/downloads/../etc/passwd", "/etc/passwd", "/downloads", "a.mkv", "/downloads2/a.mkv"):
        with pytest.raises(S.PostError):
            S.en_host(o, malo)


def arch(nombre, mb=300, bajado=True):
    return {"nombre": nombre, "tamano": mb * MB, "bajado": bajado}


def test_which_videos():
    peli = {"tipo": "movie", "pack": None, "temporada": None, "episodio": None}
    fs = [arch("Peli.mkv", 900), arch("Sample/peli-sample.mkv", 950), arch("extra.mp4", 30), arch("x.nfo"), arch("no.mkv", 999, False)]
    assert [v["nombre"] for v in S.videos(fs, peli)] == ["Peli.mkv"]
    assert S.videos(fs, {**peli, "pack": "varias"}) == []
    pack = {"tipo": "series", "pack": "temporada", "temporada": 2, "episodio": None}
    r = S.videos([arch("S/X.S02E10.mkv"), arch("S/X 2x03.mkv"), arch("[G] X - 04 (1080p).mkv"), arch("S/Entrevista.mkv")], pack)
    assert {(v["temporada"], v["episodio"]) for v in r} == {(2, 10), (2, 3), (2, 4)}


def test_loose_subtitles_in_the_torrent():
    fs = [arch("Subs/2_English.srt", 1), arch("Subs/3_Spanish.srt", 1), arch("Subs/4_Spanish.Forced.srt", 2)]
    assert S.srt_incluido(fs, "Peli.mkv", True) == "Subs/3_Spanish.srt"
    assert S.srt_incluido(fs, "X.S01E01.mkv", False) is None  # en un pack, solo si dice de qué episodio es
    assert S.srt_incluido([arch("Subs/X.S01E01/3_Spanish.srt", 1)], "X.S01E01.mkv", False) == "Subs/X.S01E01/3_Spanish.srt"


def test_hash_matches_the_official_implementation():
    # El ejemplo más simple que se puede hacer a mano: todo ceros salvo una palabra
    ini, fin = (5).to_bytes(8, "little") + bytes(65528), (2 ** 64 - 1).to_bytes(8, "little") + bytes(65528)
    assert hash_video(200000, ini, fin) == f"{200000 + 5 - 1:016x}"
    assert hash_video(1000, b"", b"") is None


def test_choose():
    r = "X.2020.1080p.BluRay-GRP"
    assert elegir([sub(1, "ea"), sub(2, "sp"), sub(3, "es", download_count=99)], r)["file_id"] == 3
    assert elegir([sub(1), sub(2, "ea", "Otra", moviehash_match=True)], r) == {
        "file_id": 2, "idioma": "lat", "exacto": True, "release": "Otra"}                # mismo archivo: va sincronizado
    assert elegir([sub(1, release="X.2020.HDTV-OTRO", download_count=9999), sub(2)], r)["file_id"] == 2
    assert elegir([sub(1, hearing_impaired=True), sub(2)], r)["file_id"] == 2
    malos = [sub(1, ai_translated=True), sub(2, machine_translated=True), sub(3, foreign_parts_only=True), {}, None,
             {"attributes": {"files": [{"file_id": 1}, {"file_id": 2}]}}, {"attributes": {"files": None}}]
    assert elegir(malos, r) is None


def test_old_encodings():
    assert a_texto("¿Qué?".encode("cp1252")) == "¿Qué?" and a_texto(b"\xef\xbb\xbfa\r\nb") == "a\nb"


# --- OpenSubtitles ------------------------------------------------------------------------------------------------

class Servidor:
    def __init__(self, **resp):
        self.resp, self.vistas, self.datos, self.srt = resp, [], [sub(7)], SRT.encode("cp1252")
        self.base = "vip-api.opensubtitles.com"
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._h))

    def _h(self, r):
        ruta = r.url.path.rsplit("/", 1)[-1]
        self.vistas.append((ruta, r))
        if ruta in self.resp:
            x = self.resp[ruta]
            return x(r) if callable(x) else x
        if ruta == "login":
            return httpx.Response(200, json={"token": "TOKEN-OS", "base_url": self.base})
        if ruta == "subtitles":
            return httpx.Response(200, json={"data": self.datos})
        if ruta == "download":
            return httpx.Response(200, json={"link": "https://dl.example/f.srt", "remaining": 4})
        return httpx.Response(200, content=self.srt)

    def rutas(self):
        return [v[0] for v in self.vistas]


async def test_search_and_download():
    s = Servidor()
    o = OpenSubtitles(s.http, *CLAVES, clock=Reloj())
    assert (await o.buscar("tt0063350", None, None, "X", "ab" * 8))["file_id"] == 7
    r = s.vistas[0][1]
    assert str(r.url.query.decode()) == "ai_translated=exclude&imdb_id=63350&languages=ea%2Ces%2Csp&moviehash=" + "ab" * 8
    assert r.headers["api-key"] == "CLAVE-OS" and "authorization" not in r.headers
    await o.buscar("tt1748166", 1, 2, "X")
    assert dict(s.vistas[1][1].url.params) == {"ai_translated": "exclude", "episode_number": "2", "languages": "ea,es,sp",
                                               "parent_imdb_id": "1748166", "season_number": "1"}
    assert await o.bajar(7) == SRT and o.quedan == 4
    assert await o.bajar(7) == SRT
    assert s.rutas().count("login") == 1  # la sesión se aprovecha
    d = next(r for k, r in s.vistas if k == "download")
    assert d.headers["authorization"] == "Bearer TOKEN-OS" and d.url.host == "vip-api.opensubtitles.com"
    assert json.loads(d.content) == {"file_id": 7, "sub_format": "srt"}
    f = next(r for k, r in s.vistas if k == "f.srt")
    assert "api-key" not in f.headers and "authorization" not in f.headers


async def test_session_only_goes_to_their_servers():
    s = Servidor()
    s.base = "opensubtitles.com.malo.example"
    await OpenSubtitles(s.http, *CLAVES).bajar(7)
    assert {r.url.host for k, r in s.vistas if k != "f.srt"} == {"api.opensubtitles.com"}


async def test_without_account():
    s = Servidor()
    await OpenSubtitles(s.http, "CLAVE-OS").bajar(7)
    assert s.rutas() == ["download", "f.srt"]


@pytest.mark.parametrize("ruta, resp, msg, espera", [
    ("subtitles", httpx.Response(403, json={"message": "x"}), "API key", None),
    ("login", httpx.Response(401, json={"message": "x"}), "usuario o la contraseña", None),
    ("download", httpx.Response(406, json={"reset_time_utc": "2027-01-15T09:00:00.000Z"}), "cuota", True),
    ("download", httpx.Response(429), "despacio", 600), ("subtitles", httpx.Response(502, text="<html>"), "HTTP 502", 3600),
    ("f.srt", httpx.Response(200, text="<html>límite</html>"), "no son subtítulos", None)])
async def test_errors(ruta, resp, msg, espera):
    reloj = Reloj()
    o = OpenSubtitles(Servidor(**{ruta: resp}).http, *CLAVES, clock=reloj)
    with pytest.raises(SubsError, match=msg) as e:
        await (o.buscar("tt0063350", None, None, "X") if ruta == "subtitles" else o.bajar(7))
    assert not any(c in str(e.value) for c in CLAVES)
    if espera is True:
        assert reloj.t + 600 <= e.value.hasta <= reloj.t + 86400
    else:
        assert e.value.hasta == (reloj.t + espera if espera else None)


async def test_expired_session_logs_in_again_once():
    n = []
    s = Servidor(download=lambda r: n.append(1) or (httpx.Response(401) if len(n) == 1 else httpx.Response(
        200, json={"link": "https://dl.example/f.srt"})))
    assert await OpenSubtitles(s.http, *CLAVES).bajar(7) == SRT and s.rutas().count("login") == 2


# --- de principio a fin -------------------------------------------------------------------------------------------

class SSH:
    """El «servidor»: ejecuta el guion aquí mismo."""
    def __init__(self, bin_):
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}

    async def run(self, cmd, timeout=15, input=None):
        p = await asyncio.create_subprocess_exec("sh", "-c", cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                 env=self.env)
        return (await p.communicate((input or "").encode()))[0].decode()


class QBit:
    def __init__(self):
        self.ts, self.files = [], {}

    async def con_red(self):
        return True

    async def torrents(self, category=None):
        return self.ts

    async def archivos(self, h):
        return self.files[h]


class Banco:
    def __init__(self, tmp_path, clave=True, **o):
        self.dir = tmp_path / "disco"
        (tmp_path / "bin").mkdir()
        ff = tmp_path / "bin" / "ffprobe"
        ff.write_text('#!/bin/sh\nfor a; do f=$a; done\ncat "$f.json"\n')
        ff.chmod(0o755)
        self.data, self.reloj, self.qb, self.os = str(tmp_path / "data"), Reloj(), QBit(), Servidor()
        self.opts = opts(carpeta_base="/downloads", carpeta_host=str(self.dir), **o)
        self.ssh, self.claves = SSH(tmp_path / "bin"), CLAVES if clave else ("",)
        self.nuevo()

    def nuevo(self):
        self.fichas = Fichas(Almacen(self.data))
        self.post = S.Post(self.opts, self.fichas, lambda: self.qb, self.ssh,
                           OpenSubtitles(self.os.http, *self.claves, clock=self.reloj), clock=self.reloj)

    def descarga(self, archivos, h=H1, done=True, pack=None, tipo="movie", perfil="vos", grupo="vo", temporada=None,
                 episodio=None, carpeta="It's a (1968)"):
        """archivos: {nombre: pistas (vídeo) o texto}. La carpeta lleva una comilla: los guiones tienen que aguantarla."""
        fs = []
        for n, x in archivos.items():
            f = self.dir / carpeta / n
            f.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(x, str):
                f.write_text(x)
            else:
                f.write_bytes(bytes(200_000))
                f.with_name(f.name + ".json").write_text(json.dumps({"streams": x}))
            fs.append(arch(n, 300 if not isinstance(x, str) else 1))
        self.qb.files[h] = (f"/downloads/{carpeta}", fs)
        self.qb.ts.append({"hash": h, "done": done, "state": "uploading" if done else "downloading"})
        self.fichas.apuntar({"opcion": {"hash": h, "nombre": "X.1968.1080p", "pack": pack, "grupo": grupo},
                           "titulo": {"id": "tt0063350", "tipo": tipo, "titulo": "Título", "anio": 1968},
                           "temporada": temporada, "episodio": episodio, "perfil": {"id": perfil, "idioma_original": "ja"}})
        return self.dir / carpeta

    async def tick(self):
        """Devuelve en qué queda: (estado, detalle)."""
        await self.post.tick(self.reloj.t)
        if self.post.tarea:
            await self.post.tarea
        x = self.fichas.vista(next(iter(self.fichas.d)))
        return x["estado"], x["detalle"]

    def estado(self, h=H1):
        return self.fichas.vista(h)["estado"]


async def test_downloads_and_writes_them(tmp_path):
    b = Banco(tmp_path)
    d = b.descarga({"Peli.mkv": JA})
    assert await b.tick() == ("bajados", "añadidos")
    f = d / "Peli.es.srt"
    assert f.read_text() == SRT and f.stat().st_mode & 0o777 == 0o664 and b.estado() == "bajados"
    assert b.os.vistas[0][1].url.params["moviehash"] == f"{200_000:016x}"
    assert not [x for x in d.iterdir() if x.name.startswith(".pp")]
    n = len(b.os.vistas)
    b.nuevo()  # al reiniciar el panel no se repite
    assert (await b.tick()) and len(b.os.vistas) == n and b.estado() == "bajados"


async def test_waits_until_it_finishes(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"Peli.mkv": JA}, done=False)
    await b.tick()
    b.qb.ts[0].update(done=True, state="moving")
    await b.tick()
    assert b.estado() == "bajando" and not b.os.vistas
    b.qb.ts[0]["state"] = "stalledUP"
    await b.tick()
    assert b.estado() == "bajados"


async def test_nothing_to_do(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"A.mkv": [*JA, pista("subtitle", "spa")]}, H1, carpeta="a")
    d = b.descarga({"B.mkv": [pista("audio", "spa")]}, H2, perfil="doblaje", grupo="castellano", carpeta="b")
    assert await b.tick() == ("incluidos", "")
    assert (b.estado(H1), b.estado(H2)) == ("incluidos", "no_hacen_falta") and not b.os.vistas
    assert not (d / "B.es.srt").exists()


async def test_never_overwrites(tmp_path):
    b = Banco(tmp_path)
    d = b.descarga({"Peli.mkv": JA, "Peli.es.srt": "míos"})
    await b.tick()
    assert (d / "Peli.es.srt").read_text() == "míos" and b.estado() == "incluidos" and not b.os.vistas
    await b.ssh.run(S.guion_escribir(str(d / "Peli.es.srt")), input=SRT)
    await b.ssh.run(S.guion_copiar(str(d / "Peli.mkv"), str(d / "Peli.es.srt")))
    assert (d / "Peli.es.srt").read_text() == "míos" and len(list(d.iterdir())) == 3


async def test_uses_the_ones_in_the_torrent(tmp_path):
    b = Banco(tmp_path)
    d = b.descarga({"Peli.mkv": JA, "Subs/2_Spanish.srt": SRT})
    await b.tick()
    assert (d / "Peli.es.srt").read_text() == SRT and b.estado() == "incluidos" and not b.os.vistas


async def test_not_found_is_retried_later_and_said_once(tmp_path):
    b = Banco(tmp_path)
    d = b.descarga({"Peli.mkv": JA})
    b.os.datos = []
    assert await b.tick() == ("pendiente", "no los trae y aún no hay en OpenSubtitles: se volverá a mirar")
    assert (await b.tick()) and b.os.rutas() == ["subtitles"] and b.estado() == "pendiente"
    b.reloj.t += 86401
    assert (await b.tick()) and len(b.os.vistas) == 2
    b.os.datos = [sub(7)]
    b.reloj.t += 2 * 86401
    assert await b.tick() == ("bajados", "añadidos") and (d / "Peli.es.srt").exists()


async def test_gives_up_after_a_few_days(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"Peli.mkv": JA})
    b.os.datos = []
    for _ in range(6):
        await b.tick()
        b.reloj.t += 3 * 86400
    assert b.os.rutas() == ["subtitles"] * 3 and b.estado() == "faltan"
    b.os.datos = [sub(7)]
    assert b.post.repetir(H1) is True
    await b.tick()
    assert b.estado() == "bajados"


async def test_without_key_it_only_says_so(tmp_path):
    b = Banco(tmp_path, clave=False)
    b.descarga({"Peli.mkv": JA})
    await b.tick()
    assert b.estado() == "faltan" and "enciende OpenSubtitles" in b.fichas.vista(H1)["detalle"] and not b.os.vistas


async def test_pack_stops_at_the_quota_and_goes_on_the_next_day(tmp_path):
    b, quedan = Banco(tmp_path), [2]

    def descarga(r):
        quedan[0] -= 1
        return httpx.Response(200, json={"link": "https://dl.example/f.srt"}) if quedan[0] >= 0 else httpx.Response(406, json={})
    b.os.resp["download"] = descarga
    d = b.descarga({f"X.S01E0{n}.mkv": JA for n in (1, 2, 3)}, tipo="series", pack="temporada", temporada=1)
    assert "cuota" in (await b.tick())[1]
    assert b.estado() == "pendiente" and len(list(d.glob("*.es.srt"))) == 2
    quedan[0], b.reloj.t = 9, b.reloj.t + 86401
    assert await b.tick() == ("bajados", "añadidos (3 de 3)")
    assert len(list(d.glob("*.es.srt"))) == 3 and quedan[0] == 8  # los que ya estaban no gastan otra
    eps = [r.url.params["episode_number"] for k, r in b.os.vistas if k == "subtitles"]
    assert eps == ["1", "2", "3", "3"]


async def test_problems_are_explained(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"Peli.mkv": JA})
    b.opts["carpeta_host"] = "/no/existe"
    assert "no se encuentra el archivo" in (await b.tick())[1] and b.estado() == "error"
    b.opts["carpeta_host"] = str(b.dir)
    (tmp_path / "bin" / "ffprobe").write_text("#!/bin/sh\necho roto\n")
    b.post.repetir(H1)
    assert "ffprobe no entiende" in (await b.tick())[1]
    b.qb.files[H1] = ("/etc", [arch("passwd.mkv")])
    b.post.repetir(H1)
    assert "fuera de la carpeta" in (await b.tick())[1]


async def test_one_broken_download_does_not_stop_the_rest(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"A.mkv": JA}, H1, carpeta="a")
    b.descarga({"B.mkv": JA}, H2, carpeta="b")
    b.qb.files[H1] = None
    await b.tick()
    assert (b.estado(H1), b.estado(H2)) == ("error", "bajados")


async def test_removed_from_qbittorrent_and_switched_off(tmp_path):
    b = Banco(tmp_path, subtitulos=False)
    b.descarga({"Peli.mkv": JA})
    assert (await b.tick()) and b.post.tarea is None
    b.opts["subtitulos"] = True
    b.qb.ts[0]["done"] = False
    await b.tick()
    b.qb.ts = []
    await b.tick()
    assert b.estado() == "quitado"


# --- por la API y comprobaciones ----------------------------------------------------------------------------------

def test_what_is_added_is_followed(panel):  # noqa: F811
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E01.1080p")])
    assert panel.post("/api/medios/subtitulos", json={"hash": H1}).status_code == 404
    o = opciones(panel, idioma="ja").json()["opciones"][0]
    assert panel.post("/api/medios/anadir", json={"opcion": o["opcion"]}).status_code == 200
    d = panel.get("/api/medios/descargas").json()["titulos"][0]["descargas"][0]
    assert d["subs"] == {"estado": "bajando", "detalle": ""}
    assert panel.post("/api/medios/subtitulos", json={"hash": H1}).status_code == 404  # aún está bajando
    x = next(h for h in panel.ctx.hooks if hasattr(h, "post")).fichas.d[H1]
    assert (x["id"], x["temporada"], x["episodio"], x["perfil"], x["grupo"]) == ("tt1748166", 1, 1, "vos", "vo")


async def test_checks(tmp_path):
    cmd, labels = script({"carpeta_host": str(tmp_path), "subtitulos": True})
    out = await SSH(tmp_path).run(cmd)
    assert set(labels) == {"ffprobe", "carpeta"} and "PPCHK|carpeta|1|warn|" in out
    assert "no existe" in await SSH(tmp_path).run(script({"carpeta_base": "/no/existe"})[0])
    assert script({"subtitulos": False}) == ("", {})
    s = Servidor(subtitles=httpx.Response(403))
    with pytest.raises(ConnectionFailed, match="API key") as e:
        await CONNECTIONS["opensubtitles"].check({"key": "CLAVE-OS"}, s.http)
    assert "CLAVE-OS" not in str(e.value)


def test_accounts_are_connections(tmp_path):
    c, _, _ = make(tmp_path, "modules: {medios: {enabled: true}}\n")
    assert c.put("/api/connections/opensubtitles", json={"values": {"key": "CLAVE-OS", "user": "", "pass": ""}}).status_code == 200
    c, p, _ = make(tmp_path, "modules: {medios: {enabled: true}}\n")
    v = {x["name"]: x["connected"] for x in c.get("/api/connections").json()}
    assert v["opensubtitles"] and not v["tmdb"] and "CLAVE-OS" not in c.get("/api/connections").text
    assert next(h for h in c.app.state.ctx.hooks if hasattr(h, "post")).post.oss.oss.clave == "CLAVE-OS"


async def test_wanted_in_spanish_but_it_is_not(tmp_path):
    b = Banco(tmp_path)
    b.descarga({"A.mkv": [*JA, pista("subtitle", "spa")]}, H1, perfil="doblaje", grupo="castellano", carpeta="a")
    b.descarga({"B.mkv": [pista("video"), pista("audio", "spa")]}, H2, perfil="doblaje", grupo="castellano", carpeta="b")
    await b.tick()
    assert b.fichas.d[H1].get("sin_es") and not b.fichas.d[H2].get("sin_es")
