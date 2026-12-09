import asyncio
import json

import pytest

from app.modules.asistente.chat import Chats, last_text, summary
from app.modules.asistente.engines.base import Engine, Paths
from app.modules.asistente.store import ChatStore

SID = "7f0c498a-d4fb-4620-87f7-16553d8453f6"


class Eng(Engine):
    id, label, bins, bin_dirs = "fake", "Fake", ("fake",), (".local/bin",)
    key_env = "FAKE_KEY"

    def args(self, text, session, model, effort, level):
        return ["-p", text, "--level", level]

    def parse(self, o):
        if "sid" in o:
            return [{"t": "session", "id": o["sid"]}]
        if "say" in o:
            return [{"t": "text", "d": o["say"]}]
        if "end" in o:
            return [{"t": "done", "error": o["end"], "cost": None}]
        return []


class Proc:
    """Un CLI falso: suelta las líneas que le manden por `feed` hasta `finish`."""

    def __init__(self, cmd, input):
        self.cmd, self.input = cmd, input
        self.q: asyncio.Queue = asyncio.Queue()
        self.stopped = False

    def feed(self, *objs):
        for o in objs:
            self.q.put_nowait(json.dumps(o) if isinstance(o, dict) else o)

    def finish(self, code=0, err=""):
        self.q.put_nowait((code, err))

    async def lines(self):
        while True:
            x = await self.q.get()
            if isinstance(x, tuple):
                self.result = x
                return
            yield x

    async def wait(self):
        return self.result

    async def stop(self):
        self.stopped = True
        self.finish(130)


def make(tmp_path, enabled=True, level="edit", key=None):
    procs = []

    async def spawn(cmd, input):
        procs.append(Proc(cmd, input))
        return procs[-1]

    def engine_for(eid):
        if eid != "fake":
            raise ValueError(f"motor desconocido: {eid}")
        if not enabled:
            raise ValueError("Fake está desactivado en ⚙")
        return Eng(), {"level": level}

    async def paths_for(engine, opts):
        return Paths("/home/u", "/srv", "/home/u/.local/bin/fake")

    chats = Chats(ChatStore(str(tmp_path)), spawn, engine_for, paths_for,
                  lambda eid: {"FAKE_KEY": key} if key else {})
    return chats, procs


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


async def test_new_chat_runs_saves_and_reports(tmp_path):
    chats, procs = make(tmp_path)
    q = chats.subscribe()
    finished = []
    chats.on_finish = lambda rec, evs: finished.append((rec["id"], summary(evs)))
    cid = await chats.start("hola", new={"engine": "fake", "model": "m1", "effort": ""}, nonce="n1")
    assert "--level edit" in procs[0].cmd and procs[0].input is None
    procs[0].feed({"sid": SID}, "no es json", {"say": "Bue"}, {"say": "nas"}, {"end": None})
    procs[0].finish()
    await settle()
    evs = drain(q)
    assert evs[0]["t"] == "chat" and evs[0]["nonce"] == "n1" and evs[0]["meta"]["title"] == "hola"
    assert [e["t"] for e in evs[1:]] == ["user", "session", "text", "text", "done", "idle"]
    assert all(e["chat"] == cid for e in evs)
    rec = chats.store.get(cid)
    assert rec["session"] == SID and rec["model"] == "m1" and rec["level"] == "edit"
    assert [m["t"] for m in rec["messages"]] == ["user", "text"] and rec["messages"][1]["d"] == "Buenas"
    assert finished == [(cid, "Buenas")] and chats.busy() == 0


async def test_continue_uses_saved_session_and_current_level(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].feed({"sid": SID}, {"end": None})
    procs[0].finish()
    await settle()
    await chats.start("dos", chat=cid)
    assert procs[1].cmd  # Eng.args no pone --resume, pero la sesión se pasa a build_cmd:
    assert chats.store.get(cid)["session"] == SID


async def test_two_chats_in_parallel_stop_one_keeps_other(tmp_path):
    chats, procs = make(tmp_path)
    q = chats.subscribe()
    a = await chats.start("a", new={"engine": "fake", "model": "", "effort": ""})
    b = await chats.start("b", new={"engine": "fake", "model": "", "effort": ""})
    assert set(chats.state()["running"]) == {a, b} and chats.busy() == 2
    with pytest.raises(RuntimeError, match="ya está trabajando"):
        await chats.start("otra", chat=a)
    await chats.stop(a)
    procs[1].feed({"say": "sigo"}, {"end": None})
    procs[1].finish()
    await settle()
    evs = drain(q)
    assert [e["t"] for e in evs if e["chat"] == a][-2:] == ["stopped", "idle"]
    assert [e["t"] for e in evs if e["chat"] == b][-3:] == ["text", "done", "idle"]
    assert chats.store.get(a)["messages"][-1]["t"] == "stopped"


async def test_replay_and_history_during_a_turn(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].feed({"say": "a"}, {"end": None})
    procs[0].finish()
    await settle()
    await chats.start("dos", chat=cid)
    procs[1].feed({"say": "medio"})
    await settle()
    assert [e["t"] for e in chats.snapshot(cid)] == ["user", "text"]
    assert [m["d"] for m in chats.history(cid)["messages"]] == ["uno", "a"]  # lo del turno llega por el WS
    procs[1].finish()
    await settle()
    assert chats.snapshot(cid) == [] and len(chats.history(cid)["messages"]) == 4


async def test_errors(tmp_path):
    chats, procs = make(tmp_path)
    q = chats.subscribe()
    cid = await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].feed("basura", "más basura")
    procs[0].finish(1, "")
    await settle()
    assert "no se entiende" in next(e for e in drain(q) if e["t"] == "error")["msg"]
    await chats.start("y", chat=cid)
    procs[1].finish(2, "linea1\nAPI caída\n")
    await settle()
    assert next(e for e in drain(q) if e["t"] == "error")["msg"].endswith("API caída")
    with pytest.raises(ValueError, match="no existe"):
        await chats.start("z", chat="11111111-1111-4111-8111-111111111111")
    with pytest.raises(ValueError, match="vacío"):
        await chats.start("   ", chat=cid)
    off, _ = make(tmp_path, enabled=False)
    with pytest.raises(ValueError, match="desactivado"):
        await off.start("hola", new={"engine": "fake", "model": "", "effort": ""})


async def test_spawn_failure_becomes_error_event(tmp_path):
    chats, _ = make(tmp_path)

    async def boom(cmd, input):
        raise OSError("no conecta")

    chats.spawn = boom
    q = chats.subscribe()
    cid = await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})
    await settle()
    evs = drain(q)
    assert any(e["t"] == "error" and "no conecta" in e["msg"] for e in evs) and evs[-1]["t"] == "idle"
    assert chats.busy() == 0 and cid


async def test_report_level_and_secret_by_stdin(tmp_path):
    chats, procs = make(tmp_path, level="all", key="secreto")
    cid = await chats.start("revisa", new={"engine": "fake", "model": "", "effort": ""}, level="read",
                            kind="report", title="Resumen 04/12")
    assert "--level read" in procs[0].cmd and "secreto" not in procs[0].cmd
    assert procs[0].input == "secreto\n" and procs[0].cmd.startswith("IFS= read -r FAKE_KEY")
    rec = chats.store.get(cid)
    assert rec["kind"] == "report" and rec["title"] == "Resumen 04/12"
    procs[0].finish()
    await settle()
    await chats.start("¿y?", chat=cid)
    assert "--level read" in procs[1].cmd  # una conversación de resumen sigue en solo mirar


def test_summary_and_last_text():
    evs = [{"t": "user", "d": "x"}, {"t": "text", "d": "uno "}, {"t": "tool", "name": "a"},
           {"t": "text", "d": "dos " * 50}]
    assert last_text(evs) == "dos " * 50 and summary(evs).endswith("…") and len(summary(evs)) == 141
    assert summary([{"t": "error", "msg": "boom"}]) == "Error: boom"
    assert summary([{"t": "done", "error": "x"}]) == "Error: x"
    assert summary([{"t": "stopped"}]) == "Parado" and summary([]) == "Listo"


async def test_rename_during_running_turn_persists(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("viejo", new={"engine": "fake", "model": "", "effort": ""})
    assert chats.rename(cid, "  nuevo   título ")["title"] == "nuevo título"
    procs[0].feed({"say": "hola"}, {"end": None})
    procs[0].finish()
    await settle()
    assert chats.store.get(cid)["title"] == "nuevo título"
    assert chats.rename("11111111-1111-4111-8111-111111111111", "x") is None
    assert chats.rename(cid, "ya parado")["title"] == "ya parado"


async def test_new_model_and_effort_validated(tmp_path):
    chats, procs = make(tmp_path)
    with pytest.raises(ValueError, match="modelo no válido"):
        await chats.start("x", new={"engine": "fake", "model": "-x", "effort": ""})
    with pytest.raises(ValueError, match="esfuerzo no válido"):
        await chats.start("x", new={"engine": "fake", "model": "m", "effort": "--bad"})
    assert procs == [] and chats.busy() == 0


async def test_exception_mid_stream_stops_the_process(tmp_path):
    chats, procs = make(tmp_path)
    q = chats.subscribe()
    cid = await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})

    def boom(rec):
        raise OSError("disco lleno")

    chats.store.save = boom  # falla al guardar a mitad del turno
    procs[0].feed({"sid": SID})
    await settle()
    assert procs[0].stopped and chats.busy() == 0
    assert drain(q)[-1]["t"] == "idle" and cid


async def test_normal_end_does_not_stop_process(tmp_path):
    chats, procs = make(tmp_path)
    await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].feed({"end": None})
    procs[0].finish()
    await settle()
    assert not procs[0].stopped


async def test_save_failure_in_start_frees_the_chat(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].finish()
    await settle()
    chats.store.save = lambda rec: (_ for _ in ()).throw(OSError("sin espacio"))
    with pytest.raises(RuntimeError, match="no se pudo guardar la conversación"):
        await chats.start("dos", chat=cid)
    assert chats.busy() == 0 and len(procs) == 1
    chats.store.save = type(chats.store).save.__get__(chats.store)
    await chats.start("tres", chat=cid)  # ya no queda bloqueada
    assert chats.busy() == 1


async def test_cancel_during_spawn_cleans_up(tmp_path):
    chats, procs = make(tmp_path)
    gate = asyncio.Event()

    async def slow(cmd, input):
        await gate.wait()

    chats.spawn = slow
    t = asyncio.create_task(chats.start("x", new={"engine": "fake", "model": "", "effort": ""}))
    await settle()
    assert chats.busy() == 1
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert chats.busy() == 0


async def test_final_save_failure_still_emits_idle_and_on_finish(tmp_path):
    chats, procs = make(tmp_path)
    q = chats.subscribe()
    finished = []
    chats.on_finish = lambda rec, evs: finished.append(rec["id"])
    cid = await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})

    def boom(rec):
        raise OSError("fallo")

    chats.store.save = boom
    procs[0].finish()
    await settle()
    assert drain(q)[-1]["t"] == "idle" and finished == [cid] and chats.busy() == 0


async def test_same_chat_from_two_devices_while_resolving_paths(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].finish()
    await settle()
    gate = asyncio.Event()
    orig = chats.paths_for

    async def slow(engine, opts):  # p. ej. SSH con la caché vacía
        await gate.wait()
        return await orig(engine, opts)

    chats.paths_for = slow
    first = asyncio.create_task(chats.start("dos", chat=cid))
    await settle()
    with pytest.raises(RuntimeError, match="ya está trabajando"):
        await asyncio.wait_for(chats.start("tres", chat=cid), 1)  # sin la reserva se quedaría esperando
    gate.set()
    await first
    assert len(procs) == 2


async def test_paths_failure_frees_the_reserved_chat(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].finish()
    await settle()
    orig = chats.paths_for

    async def boom(engine, opts):
        raise OSError("sin SSH")

    chats.paths_for = boom
    with pytest.raises(OSError):
        await chats.start("dos", chat=cid)
    assert chats.busy() == 0
    chats.paths_for = orig
    await chats.start("tres", chat=cid)
    assert chats.busy() == 1


async def test_continue_uses_folder_and_home_from_creation(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("uno", new={"engine": "fake", "model": "", "effort": ""})
    procs[0].feed({"sid": SID}, {"end": None})
    procs[0].finish()
    await settle()
    rec = chats.store.get(cid)
    assert rec["cwd"] == "/srv" and rec["home"] == "/home/u"

    async def moved(engine, opts):  # han cambiado la carpeta y el HOME en ⚙
        return Paths("/home/otro", "/srv/demo", "/home/u/.local/bin/fake")

    chats.paths_for = moved
    await chats.start("dos", chat=cid)
    assert "cd /srv &&" in procs[1].cmd and "HOME=/home/u " in procs[1].cmd
    procs[1].finish()
    await settle()
    old = chats.store.get(cid)  # registros de antes: sin carpeta guardada, la actual
    old.pop("cwd")
    old.pop("home")
    chats.store.save(old)
    await chats.start("tres", chat=cid)
    assert "cd /srv/demo &&" in procs[2].cmd and "HOME=/home/otro " in procs[2].cmd


async def test_stop_during_spawn_kills_once_the_process_exists(tmp_path):
    chats, procs = make(tmp_path)
    gate = asyncio.Event()
    orig = chats.spawn

    async def slow(cmd, input):
        await gate.wait()
        return await orig(cmd, input)

    chats.spawn = slow
    t = asyncio.create_task(chats.start("x", new={"engine": "fake", "model": "", "effort": ""}))
    await settle()
    cid = chats.state()["running"][0]
    await chats.stop(cid)  # aún no hay proceso
    gate.set()
    await t
    await settle()
    assert procs[0].stopped and chats.busy() == 0
    assert chats.store.get(cid)["messages"][-1]["t"] == "stopped"


async def test_stop_errors_do_not_escape(tmp_path):
    chats, procs = make(tmp_path)
    cid = await chats.start("x", new={"engine": "fake", "model": "", "effort": ""})

    async def boom():
        raise OSError("SSH caído")

    procs[0].stop = boom
    await chats.stop(cid)  # no revienta
    await chats.stop("no-es-un-id")
