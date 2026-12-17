import httpx
import pytest

from app.base.downloads.downloads import Arr, DownloadsError, DownloadsWatcher, QBit, make_magnet
from app.base.downloads.api import web_de

H1 = "a" * 40


def qbit_handler(v5=True, user_ok=True, log=None, new_login=False):
    def h(r):
        p = r.url.path
        if log is not None:
            log.append(p)
        if p == "/api/v2/auth/login":
            ok = b"username=admin" in r.content and user_ok
            if new_login:  # qBittorrent 5.1+: 204 sin cuerpo si entra, 401 si no
                return httpx.Response(204, headers={"set-cookie": "SID=abc; path=/"}) if ok else httpx.Response(401)
            return httpx.Response(200, text="Ok." if ok else "Fails.",
                                  headers={"set-cookie": "SID=abc; path=/"} if ok else {})
        if "SID=abc" not in r.headers.get("cookie", ""):
            return httpx.Response(403)
        if p == "/api/v2/torrents/info":
            return httpx.Response(200, json=[
                {"hash": H1, "name": "Dune.2024.1080p", "progress": 0.5, "state": "downloading", "dlspeed": 2_000_000,
                 "upspeed": 1000, "eta": 600, "size": 4_000_000_000},
                {"hash": "b" * 40, "name": "Ubuntu.iso", "progress": 1.0, "state": "stoppedUP" if v5 else "pausedUP",
                 "dlspeed": 0, "upspeed": 0, "eta": 8640000, "size": 5_000_000_000}])
        if p == "/api/v2/sync/maindata":
            return httpx.Response(200, json={"server_state": {"free_space_on_disk": 9_000_000_000}})
        if p == "/api/v2/transfer/info":
            return httpx.Response(200, json={"dl_info_speed": 2_000_000, "up_info_speed": 1000})
        if p in ("/api/v2/torrents/stop", "/api/v2/torrents/start"):
            return httpx.Response(200 if v5 else 404)
        if p in ("/api/v2/torrents/pause", "/api/v2/torrents/resume"):
            return httpx.Response(404 if v5 else 200)
        return httpx.Response(404)
    return h


def qb(**kw):
    log = []
    return QBit("http://qb", "admin", "pw", http=httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler(log=log, **kw)))), log


async def test_qbit_lists_torrents_normalized():
    q, _ = qb()
    ts = await q.torrents()
    assert ts[0] == {"hash": H1, "name": "Dune.2024.1080p", "progress": 0.5, "state": "downloading", "paused": False,
                     "done": False, "dl": 2_000_000, "up": 1000, "eta": 600, "size": 4_000_000_000, "activo": 0}
    assert ts[1]["paused"] is True and ts[1]["done"] is True and ts[1]["eta"] is None
    assert await q.transfer() == {"dl": 2_000_000, "up": 1000}
    assert await q.libre() == 7_000_000_000  # lo que le queda por bajar a la primera ya no cuenta como libre


@pytest.mark.parametrize("v5,path", [(True, "/api/v2/torrents/stop"), (False, "/api/v2/torrents/pause")])
async def test_pause_works_on_v4_and_v5(v5, path):
    q, log = qb(v5=v5)
    await q.set_paused(H1, True)
    assert log[-1] == path
    assert (await q.torrents())[1]["paused"] is True


async def test_bad_login():
    q, _ = qb(user_ok=False)
    with pytest.raises(DownloadsError, match="usuario"):
        await q.torrents()


def arr_handler(kind):
    def h(r):
        if r.headers.get("x-api-key") != "k":
            return httpx.Response(401)
        p = r.url.path
        if p == "/api/v3/queue":
            if kind == "sonarr":
                rec = {"title": "release.name", "status": "downloading", "size": 100, "sizeleft": 25, "timeleft": "00:10:00",
                       "series": {"title": "Severance"}, "episode": {"seasonNumber": 2, "episodeNumber": 3}}
            else:
                rec = {"title": "release.name", "status": "queued", "size": 0, "sizeleft": 0, "movie": {"title": "Dune"}}
            return httpx.Response(200, json={"records": [rec]})
        if p == "/api/v3/calendar":
            if kind == "sonarr":
                return httpx.Response(200, json=[{"series": {"title": "Severance"}, "seasonNumber": 2, "episodeNumber": 4,
                                                  "title": "Woe's Hollow", "airDateUtc": "2026-10-17T02:00:00Z",
                                                  "hasFile": False}])
            return httpx.Response(200, json=[{"title": "Dune: Part Three", "digitalRelease": "2026-10-20T00:00:00Z",
                                              "inCinemas": "2026-09-01T00:00:00Z", "hasFile": False}])
        if p == "/api/v3/health":
            return httpx.Response(200, json=[{"source": "IndexerCheck", "type": "warning", "message": "Indexers caídos"}])
        return httpx.Response(404)
    return h


def arr(kind, key="k"):
    return Arr(kind, "http://arr", key, http=httpx.AsyncClient(transport=httpx.MockTransport(arr_handler(kind))))


async def test_sonarr_queue_and_calendar():
    a = arr("sonarr")
    assert await a.queue() == [{"title": "Severance S02E03", "status": "downloading", "progress": 0.75,
                                "timeleft": "00:10:00", "kind": "sonarr"}]
    up = await a.upcoming()
    assert up == [{"title": "Severance S02E04 · Woe's Hollow", "when": "2026-10-17T02:00:00Z", "kind": "sonarr",
                   "has_file": False}]


async def test_radarr_queue_and_calendar_picks_future_date():
    a = arr("radarr")
    q = await a.queue()
    assert q[0]["title"] == "Dune" and q[0]["progress"] is None
    up = await a.upcoming(now="2026-10-15T00:00:00Z")
    assert up[0]["title"] == "Dune: Part Three" and up[0]["when"] == "2026-10-20T00:00:00Z"


async def test_arr_bad_key():
    with pytest.raises(DownloadsError, match="API key"):
        await arr("sonarr", key="mala").queue()


class FakeQ:
    def __init__(self):
        self.progress = 0.5

    async def torrents(self):
        return [{"hash": H1, "name": "Dune", "progress": self.progress, "done": self.progress >= 1}]


class FakeArr:
    kind = "sonarr"

    def __init__(self):
        self.msgs = []

    async def health(self):
        return [{"type": "warning", "message": m} for m in self.msgs]


async def test_watcher_announces_finished_and_new_health_problems():
    q, a = FakeQ(), FakeArr()
    w = DownloadsWatcher(q, [a], notify_finished=True)
    assert await w.tick(0, 0) == []
    q.progress = 1.0
    assert await w.tick(2, 0) == [("Descargado: Dune", "/#downloads")]
    assert await w.tick(4, 0) == []
    a.msgs = ["Indexers caídos"]
    assert await w.tick(10, 0) == [("Sonarr: Indexers caídos", "/#downloads")]
    assert await w.tick(20, 0) == []


async def test_watcher_can_be_quiet_about_finished():
    q = FakeQ()
    w = DownloadsWatcher(q, [], notify_finished=False)
    await w.tick(0, 0)
    q.progress = 1.0
    assert await w.tick(2, 0) == []


async def test_watcher_one_service_down_does_not_hide_others():
    class Broken:
        kind = "sonarr"

        async def health(self):
            raise DownloadsError("Sonarr no responde")

    class BrokenQ:
        async def torrents(self):
            raise DownloadsError("qBittorrent no responde")

    good = FakeArr()
    good.kind = "radarr"
    w = DownloadsWatcher(BrokenQ(), [Broken(), good], notify_finished=True)
    await w.tick(0, 0)
    good.msgs = ["Disco lleno"]
    assert await w.tick(10, 0) == [("Radarr: Disco lleno", "/#downloads")]


async def test_missing_credentials_message():
    q = QBit("http://qb", "", "", http=httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler())))
    with pytest.raises(DownloadsError, match="pide usuario y contraseña"):
        await q.torrents()


async def test_login_204_of_new_qbittorrent():
    q, _ = qb(new_login=True)
    assert len(await q.torrents()) == 2


async def test_bad_login_401_of_new_qbittorrent():
    q, _ = qb(new_login=True, user_ok=False)
    with pytest.raises(DownloadsError, match="usuario"):
        await q.torrents()


# --- añadir un magnet ---------------------------------------------------------------------------------------------

def test_make_magnet():
    m = make_magnet("A" * 40, "Título & cía", ["udp://t.example:80/announce"])
    assert m == ("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=T%C3%ADtulo%20%26%20c%C3%ADa"
                 "&tr=udp%3A%2F%2Ft.example%3A80%2Fannounce")
    assert make_magnet("b" * 64) == "magnet:?xt=urn:btmh:1220" + "b" * 64
    for bad in ("", "a" * 39, "z" * 40, "a" * 40 + "\n"):
        with pytest.raises(ValueError):
            make_magnet(bad)


def adder(response, seen):
    def h(r):
        if r.url.path == "/api/v2/auth/login":
            return httpx.Response(204)
        seen.append((r.url.path, dict(httpx.QueryParams(r.content.decode()))))
        return response
    return QBit("http://qb", "admin", "pw", http=httpx.AsyncClient(transport=httpx.MockTransport(h)))


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="Ok."),                                                # hasta 5.1
    httpx.Response(200, json={"success_count": 1, "failure_count": 0, "pending_count": 0}),  # desde 5.2
    httpx.Response(202, json={"success_count": 0, "failure_count": 0, "pending_count": 1}),  # 5.2: aún sin metadatos
])
async def test_add_magnet(response):
    seen = []
    await adder(response, seen).add_magnet(make_magnet(H1), "medios", "/downloads/Series/X/Season 01")
    assert seen == [("/api/v2/torrents/add", {"urls": f"magnet:?xt=urn:btih:{H1}", "category": "medios",
                                              "savepath": "/downloads/Series/X/Season 01", "autoTMM": "false",
                                              "contentLayout": "NoSubfolder"})]


@pytest.mark.parametrize("response", [httpx.Response(200, text="Fails."), httpx.Response(409)])
async def test_add_magnet_already_there(response):
    with pytest.raises(DownloadsError, match="ya lo tiene"):
        await adder(response, []).add_magnet(make_magnet(H1))


async def test_add_magnet_takes_only_one_magnet():
    seen = []
    for bad in ("http://x/a.torrent", make_magnet(H1) + "\nhttp://x/a.torrent"):
        with pytest.raises(DownloadsError, match="no válido"):
            await adder(httpx.Response(200, text="Ok."), seen).add_magnet(bad)
    assert not seen


async def test_torrents_by_category():
    seen = []

    def h(r):
        seen.append(r.url.params.get("category"))
        return httpx.Response(200, json=[])
    q = QBit("http://qb", "", "", http=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    await q.torrents()
    await q.torrents(category="medios")
    assert seen == [None, "medios"]


async def test_files_of_a_torrent():
    def h(r):
        if r.url.path.endswith("/info"):
            return httpx.Response(200, json=[{"save_path": "/downloads/X"}] if r.url.params["hashes"] == H1 else [])
        return httpx.Response(200, json=[{"name": "a.mkv", "size": 9, "progress": 1, "priority": 1},
                                         {"name": "b.nfo", "size": 1, "progress": 1, "priority": 0}])
    q = QBit("http://qb", "", "", http=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    assert await q.archivos(H1) == ("/downloads/X", [{"nombre": "a.mkv", "tamano": 9, "bajado": True, "indice": 0},
                                                     {"nombre": "b.nfo", "tamano": 1, "bajado": False, "indice": 1}])
    with pytest.raises(DownloadsError, match="no encuentra"):
        await q.archivos("0" * 40)


async def test_choose_files_and_remove():
    vistas = []

    def h(r):
        vistas.append((r.url.path.rsplit("/", 1)[1], dict(httpx.QueryParams(r.content.decode()))))
        return httpx.Response(200, text="Ok.")
    q = QBit("http://qb", "", "", http=httpx.AsyncClient(transport=httpx.MockTransport(h)))
    await q.add_magnet(make_magnet(H1), "c", "/d", parar=True)
    await q.elegir_archivos(H1, [0, 3], False)
    await q.elegir_archivos(H1, [], False)  # nada que hacer
    await q.quitar(H1, True)
    assert vistas[0][1]["stopCondition"] == "MetadataReceived"
    assert vistas[1:] == [("filePrio", {"hash": H1, "id": "0|3", "priority": "0"}), ("delete", {"hashes": H1, "deleteFiles": "true"})]
    await q.renombrar(H1, "a/b.mkv", "c.mkv")
    await q.mover(H1, "/d/Anime")
    assert vistas[3:] == [("renameFile", {"hash": H1, "oldPath": "a/b.mkv", "newPath": "c.mkv"}), ("setLocation", {"hashes": H1, "location": "/d/Anime"})]
    with pytest.raises(DownloadsError):
        await q.quitar("all", True)
