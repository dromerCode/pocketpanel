"""Medios: contenedores de los proveedores autoalojados (con un Docker de mentira) y la medición de su consumo."""
import json

import pytest

from app.jobs import Job
from app.modules.medios.consumo import Consumo, percentil
from app.modules.medios.locales import ETIQUETA, LOCALES, Locales, cuerpo, entorno, plantilla
from app.modules.medios.pool import Fallo, Pool
from app.modules.medios.proveedores import Proveedores
from tests.medios_fakes import MB, Addons, Docker, Reloj, ctx, opts, stream

N = "pocketpanel-medios-comet"


class Banco:
    def __init__(self, tmp_path, modo="demanda", **o):
        self.docker, self.reloj = Docker(), Reloj()
        self.addons = Addons(**{"127": self.responde})
        self.streams = [stream()]
        self.provs, self.opts = Proveedores(str(tmp_path)), opts(**o)
        self.ctx = ctx(self.docker)
        self.loc = Locales(self.ctx, self.provs, self.opts, clock=self.reloj, sleep=self.reloj.sleep)
        self.pool = self.loc.pool = Pool(self.provs, self.opts, self.addons.http, self.loc, self.reloj, self.reloj.sleep)
        self.con = Consumo(self.docker, self.loc, self.pool, self.opts, str(tmp_path), reposo_s=0.05, cada=0.01,
                           clock=self.reloj)
        self.p = self.provs.crear_local(plantilla("comet"), 17000,
                                        {"modo": modo, "fuentes": ["torrentio"], "arranque_ms": None})

    def responde(self, r):
        import httpx
        if not self.docker.running(N):
            return httpx.ConnectError("parado")
        return httpx.Response(200, json={"id": "comet"} if "manifest" in r.url.path else {"streams": self.streams})

    async def activar(self) -> Job:
        j = Job("x")
        await self.loc.activar(self.p, j)
        return j

    def hechos(self):
        return [v for v, _ in self.docker.log]


# --- el contenedor ------------------------------------------------------------------------------------------------

def test_container_body():
    p = {"local": {"puerto": 17000, "modo": "demanda", "fuentes": ["torrentio"]}}
    b = cuerpo(plantilla("comet"), p, 256)
    h = b["HostConfig"]
    assert h["PortBindings"] == {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "17000"}]}
    assert h["Memory"] == h["MemorySwap"] == 256 * MB and h["RestartPolicy"]["Name"] == "no"
    assert h["Binds"] == [f"{N}:/app/data"] and h["ReadonlyRootfs"] and h["CapDrop"] == ["ALL"]
    assert "Privileged" not in h and b["Labels"][ETIQUETA] == "comet"
    p["local"]["modo"] = "siempre"
    assert cuerpo(plantilla("comet"), p, 256)["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"


def test_only_the_chosen_sources_are_on():
    t = plantilla("comet")
    env = dict(e.split("=", 1) for e in entorno(t, t["por_defecto"]))
    assert {k for k, v in env.items() if k.startswith("SCRAPE_") and v != "False"} == {"SCRAPE_TORRENTIO"}
    assert env["DATABASE_TYPE"] == "sqlite" and env["ANIME_MAPPING_ENABLED"] == "False"
    env = dict(e.split("=", 1) for e in entorno(t, ["zilean", "nyaa"]))
    assert env["SCRAPE_TORRENTIO"] == "False" and env["SCRAPE_NYAA"] == "live" and env["ANIME_MAPPING_ENABLED"] == "True"
    assert all(f["env"].startswith("SCRAPE_") for x in LOCALES for f in x["fuentes"])


async def test_activate_creates_starts_waits_and_joins_the_pool(tmp_path):
    b = Banco(tmp_path)
    assert b.provs.activos() == []
    j = await b.activar()
    assert j.status == "ok", j.lines
    assert b.hechos() == ["pull", "create", "start"] and b.provs.activos() == [b.p]
    assert b.p["local"]["arranque_ms"] is not None
    ops, quien = await b.pool.buscar("movie", "tt0063350")
    assert len(ops) == 1 and quien[0]["ok"]


async def test_deactivate_stops_and_keeps_everything(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    b.docker.log.clear()
    await b.loc.desactivar(b.p)
    assert b.hechos() == ["stop"] and N in b.docker.cs and b.provs.activos() == []
    b.docker.log.clear()
    assert (await b.activar()).status == "ok" and b.hechos() == ["start"]  # ya existe: no se vuelve a crear


async def test_changing_options_recreates_only_when_needed(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    b.docker.log.clear()
    await b.activar()
    assert b.hechos() == []
    b.p["local"]["fuentes"] = ["zilean"]
    await b.activar()
    assert b.hechos() == ["stop", "remove", "create", "start"]


async def test_never_touches_a_container_it_did_not_create(tmp_path):
    b = Banco(tmp_path)
    b.docker.cs[N] = b.docker._c(N, {"Labels": {}}, True)
    j = await b.activar()
    assert j.status == "failed" and "no lo toco" in j.lines[-1] and b.docker.log == []
    with pytest.raises(Fallo):
        await b.loc.quitar(b.p)
    assert b.docker.running(N)


async def test_container_that_dies_is_reported(tmp_path):
    b = Banco(tmp_path)
    b.docker.al_arrancar = lambda c: c["State"].update(Running=False, ExitCode=137)
    j = await b.activar()
    assert j.status == "failed" and "código 137" in j.lines[-1] and b.p["activo"] is False


async def test_stops_go_through_the_panel_so_the_monitor_does_not_alert(tmp_path):
    b, vistos = Banco(tmp_path), []

    async def accion(n, v):
        vistos.append((v, n))
        await b.docker.action(n, v)
    b.ctx.container_action = accion
    await b.activar()
    await b.loc.desactivar(b.p)
    assert vistos == [("start", N), ("stop", N)]


async def test_on_demand(tmp_path):
    b = Banco(tmp_path, apagar_min=10)
    await b.activar()
    b.reloj.t += 9 * 60
    await b.loc.apagar_ociosos()
    assert b.docker.running(N)
    b.reloj.t += 61
    await b.loc.apagar_ociosos()
    assert not b.docker.running(N)
    assert await b.pool.vigilar(b.reloj.t) == []  # parado a propósito: ni se comprueba ni se avisa
    ops, quien = await b.pool.buscar("movie", "tt0063350")
    assert b.docker.running(N) and len(ops) == 1
    async with b.loc.usando(b.p):  # una búsqueda larga no se queda sin contenedor
        b.reloj.t += 3600
        await b.loc.apagar_ociosos()
        assert b.docker.running(N)


async def test_always_on_is_not_stopped(tmp_path):
    b = Banco(tmp_path, modo="siempre")
    await b.activar()
    b.reloj.t += 86400
    await b.loc.apagar_ociosos()
    assert b.docker.running(N)


async def test_after_a_panel_restart_idle_time_starts_again(tmp_path):
    b = Banco(tmp_path, apagar_min=10)
    await b.activar()
    b.loc.uso.clear()
    await b.loc.apagar_ociosos()
    assert b.docker.running(N)
    b.reloj.t += 601
    await b.loc.apagar_ociosos()
    assert not b.docker.running(N)


async def test_remove_deletes_the_container_but_no_volume(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    await b.loc.quitar(b.p)
    assert N not in b.docker.cs and not hasattr(b.docker, "remove_volume")


# --- consumo ------------------------------------------------------------------------------------------------------

def test_percentiles():
    assert percentil([], 50) is None and percentil([7], 95) == 7
    v = list(range(10, 110, 10))
    assert percentil(v, 50) == 50 and percentil(v, 95) == 100


async def test_measure(tmp_path):
    b = Banco(tmp_path, titulos_prueba=["tt0000001", "tt0000002:1:1"], ram_reposo_mb=50, ram_uso_mb=300)
    await b.activar()
    await b.loc.parar(b.p)
    b.docker.log.clear()
    buscando = lambda: bool(b.addons.pedidos("0")) or any("/stream/" in v for v in b.addons.vistas)  # noqa: E731
    b.docker.mem[N] = lambda: (280 if buscando() else 180) * MB
    b.docker.mem["pocketpanel"] = lambda: (104 if buscando() else 100) * MB
    assert b.con.de(b.p) == {"medido": False, "cabe": None, "reposo_mb": None, "uso_mb": None, "prueba": None,
                             "otras_fuentes": False}
    assert b.con.resumen()["faltan"] == ["Comet (local)"] and b.con.resumen()["reposo_mb"] is None
    j = Job("m")
    await b.con.medir(b.p, j)
    assert j.status == "ok", j.lines
    x = b.con.pruebas[b.p["id"]][0]
    assert (x["ram_reposo_mb"], x["ram_pico_mb"], x["panel_mb"], x["cpu_media"]) == (180, 280, 4, 10)
    assert x["p50_ms"] is not None and x["p95_ms"] >= x["p50_ms"] and x["arranque_ms"] is not None
    assert (x["errores"], x["repetidos"], x["streams"]) == (0, 0, 2)
    assert b.hechos() == ["start", "stop"] and b.con.midiendo is None  # estaba parado: se deja parado
    assert json.loads((tmp_path / "medios" / "pruebas.json").read_text())[b.p["id"]][0] == x
    # Bajo demanda, en reposo está parado; encendido siempre, sus 180 MB no caben en 50
    d = b.con.de(b.p)
    assert (d["reposo_mb"], d["uso_mb"], d["cabe"]) == (0.0, 280, True)
    assert b.con.resumen() == {"presupuesto": {"reposo_mb": 50, "uso_mb": 300}, "locales": 1, "faltan": [],
                               "panel_mb": 4.0, "completo": True, "reposo_mb": 0.0, "uso_mb": 284.0, "cabe": True}
    b.p["local"]["modo"] = "siempre"
    assert b.con.de(b.p)["cabe"] is False and b.con.resumen()["cabe"] is False
    b.p["local"]["fuentes"] = ["zilean"]
    assert b.con.de(b.p)["otras_fuentes"] is True
    await b.con.medir(b.p, Job("m"))
    assert b.con.pruebas[b.p["id"]][0]["repetidos"] == 2  # Comet ya los tenía: más deprisa que la primera vez


async def test_measure_leaves_it_running_if_it_was(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    b.docker.log.clear()
    j = Job("m")
    await b.con.medir(b.p, j)
    assert j.status == "ok" and b.hechos() == []
    assert b.con.pruebas[b.p["id"]][0]["arranque_ms"] is None  # no se ha medido: no se inventa


async def test_nobody_searches_on_it_while_measuring(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    async with b.loc.reservado(b.p, "se está midiendo su consumo"):
        ops, quien = await b.pool.buscar("movie", "tt0063350")
        assert ops == [] and quien[0]["saltado"] and "midiendo" in quien[0]["error"]
        await b.con.medir(b.p, j := Job("m"))
        assert j.status == "failed"
    assert b.pool.estado(b.p["id"]).fallos == 0


async def test_failed_searches_are_not_saved_as_a_measure(tmp_path):
    b = Banco(tmp_path)
    await b.activar()
    await b.loc.parar(b.p)
    b.streams = None
    j = Job("m")
    await b.con.medir(b.p, j)
    assert j.status == "failed" and b.con.pruebas == {} and not b.docker.running(N)


async def test_only_public_providers(tmp_path):
    b = Banco(tmp_path)
    r = b.con.resumen()
    assert (r["locales"], r["reposo_mb"], r["uso_mb"], r["cabe"]) == (0, 0, None, None)  # el panel, sin medir
