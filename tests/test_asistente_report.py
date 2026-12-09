import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.asistente.report import Report, extract_summary


class SSH:
    async def run(self, cmd, timeout=15):
        df = ("@df\nFilesystem 1-blocks Used Available Capacity Mounted on\n"
              "/dev/sda1 1000 900 100 90% /srv\n") if "df -P" in cmd else ""
        return "@mem\nMemTotal: 100 kB\nMemAvailable: 50 kB\n" + df


class Docker:
    async def containers(self):
        return [{"Names": ["/sonarr"], "State": "running", "Status": "Up 1 hour"}]

    async def inspect_container(self, name):
        return {"RestartCount": 3, "State": {"StartedAt": "x", "ExitCode": 0}}


class Backup:
    def state(self):
        return {"last": {"ok": True}}


class Updater:
    results = {"jellyfin": {"status": "update"}, "kavita": {"status": "ok"}}
    checked_at = 1


class Chats:
    def __init__(self, running=()):
        self.running = {c: object() for c in running}
        self.started = []

    async def start(self, text, chat=None, new=None, level=None, kind="chat", title=None, nonce=None):
        if new["engine"] == "off":
            raise ValueError("Off está desactivado en ⚙")
        self.started.append(dict(text=text, new=new, level=level, kind=kind, title=title))
        return "11111111-1111-4111-8111-111111111111"


class Push:
    def __init__(self):
        self.sent = []

    async def send(self, title, body, url):
        self.sent.append((title, body, url))


def make(tmp_path, chats, **report):
    cfg = SimpleNamespace(name="casa", data_dir=str(tmp_path), host_dir="/opt/pocketpanel", disks=[])
    ctx = SimpleNamespace(cfg=cfg, ssh=SSH(), docker=Docker(), backup=Backup(), updater=Updater(), raid=None,
                          history=None, push=Push(), tz=ZoneInfo("Europe/Madrid"))
    opts = {"at": "09:00", "engine": "agy", "model": "gemini-4-neon-high", "effort": "", "notes": "",
            "checks": ["containers", "disks", "backups", "updates"], **report}
    return Report(ctx, chats, lambda: opts)


async def test_run_puts_the_data_in_the_prompt_and_uses_the_chosen_engine(tmp_path):
    ch = Chats()
    r = make(tmp_path, ch, notes="el disco viejo al 95% es normal")
    assert await r.run() is True
    s = ch.started[0]
    assert s["new"] == {"engine": "agy", "model": "gemini-4-neon-high", "effort": ""}
    assert s["level"] == "read" and s["kind"] == "report" and s["title"].startswith("Resumen ")
    assert '"sonarr"' in s["text"] and "RESUMEN:" in s["text"] and "el disco viejo al 95% es normal" in s["text"]
    assert "/opt/pocketpanel/data/informe-" in s["text"]
    st = r.state()
    assert st["chat"] == "11111111-1111-4111-8111-111111111111" and st["day"]


async def test_checks_choose_what_is_collected(tmp_path):
    ch = Chats()
    r = make(tmp_path, ch, checks=["updates"])
    await r.run()
    data = json.loads(next(tmp_path.glob("informe-*.json")).read_text())
    assert "contenedores" not in data and "backup" not in data and data["actualizaciones"] == ["jellyfin"]
    assert "Contenedores" not in ch.started[0]["text"] and "Actualizaciones" in ch.started[0]["text"]


async def test_still_running_postpones(tmp_path):
    ch = Chats(running=["11111111-1111-4111-8111-111111111111"])
    r = make(tmp_path, ch)
    r._save(chat="11111111-1111-4111-8111-111111111111")
    assert await r.run() is False and ch.started == []


async def test_disabled_engine_raises_and_failed_warns_once(tmp_path):
    r = make(tmp_path, Chats(), engine="off")
    with pytest.raises(ValueError, match="desactivado"):
        await r.run()
    await r.failed("Off está desactivado en ⚙")
    assert r.ctx.push.sent == [("Resumen de casa", "No se pudo hacer: Off está desactivado en ⚙", "/#asistente")]
    assert r.state()["day"] and r.state()["error"]


async def test_finished_pushes_summary(tmp_path):
    r = make(tmp_path, Chats())
    rec = {"id": "11111111-1111-4111-8111-111111111111", "kind": "report"}
    assert r.is_report(rec) and not r.is_report({"id": "x", "kind": "chat"})
    await r.finished(rec, [{"t": "text", "d": "Todo bien.\nRESUMEN: ✅ Todo bien"}])
    assert r.ctx.push.sent == [("Resumen de casa", "✅ Todo bien", "/#asistente/11111111-1111-4111-8111-111111111111")]
    assert r.state()["summary"] == "✅ Todo bien"


def test_extract_summary():
    assert extract_summary("bla\nRESUMEN: **⚠️ Disco** al 91%\n") == "⚠️ Disco al 91%"
    assert extract_summary("sin marca\n\nÚltimo párrafo") == "Último párrafo"
    assert extract_summary("RESUMEN: " + "x" * 400).endswith("…")


async def test_new_run_clears_previous_summary_and_finished(tmp_path):
    ch = Chats()
    r = make(tmp_path, ch)
    r._save(chat="old", summary="✅ ayer", finished=123)
    await r.run()
    st = r.state()
    assert "summary" not in st and "finished" not in st and st["chat"] != "old"


async def test_summary_ignores_engine_permission_notes(tmp_path):
    r = make(tmp_path, Chats())
    rec = {"id": "11111111-1111-4111-8111-111111111111", "kind": "report"}
    note = {"t": "text", "d": "\n\n_(agy no ha podido usar: Bash: no lo permite el nivel.)_", "note": True}
    # con RESUMEN: gana el último, aunque la nota vaya después
    await r.finished(rec, [{"t": "text", "d": "Va bien.\nRESUMEN: ✅ Todo bien"}, note])
    assert r.state()["summary"] == "✅ Todo bien"
    # sin RESUMEN: el último texto del modelo que no sea una nota
    await r.finished(rec, [{"t": "text", "d": "Sin problemas en los datos."}, note])
    assert r.state()["summary"] == "Sin problemas en los datos."
    # RESUMEN: en un texto anterior a una herramienta
    await r.finished(rec, [{"t": "text", "d": "RESUMEN: ⚠️ Mirar disco"}, {"t": "tool", "id": "a", "name": "x"},
                           {"t": "text", "d": "cierre sin marca"}])
    assert r.state()["summary"] == "⚠️ Mirar disco"


REC = {"id": "11111111-1111-4111-8111-111111111111", "kind": "report"}


@pytest.mark.parametrize("events, reason", [
    ([{"t": "text", "d": "Empiezo"}, {"t": "error", "msg": "sin cuota"}], "Error: sin cuota"),
    ([{"t": "done", "error": "QUOTA", "cost": None}], "Error: QUOTA"),
    ([{"t": "text", "d": "RESUMEN: ✅ a medias"}, {"t": "stopped"}], "Parado"),
    ([{"t": "text", "d": "_(agy no ha podido usar: Bash)_", "note": True}, {"t": "done", "error": None}],
     "no ha respondido nada"),
    ([], "no ha respondido nada"),
])
async def test_failed_turn_warns_instead_of_ok(tmp_path, events, reason):
    r = make(tmp_path, Chats())
    r._save(day="2026-12-05", chat=REC["id"], error=None)
    await r.finished(REC, events)
    assert r.ctx.push.sent == [("Resumen de casa", f"No se pudo hacer: {reason}", f"/#asistente/{REC['id']}")]
    st = r.state()
    assert st["error"] == reason and "summary" not in st and st["finished"]


async def test_scheduled_run_saves_the_day_before_collecting(tmp_path):
    r = make(tmp_path, Chats())

    async def hangs():
        raise OSError("socket de Docker colgado")

    r.ctx.docker.containers = hangs
    with pytest.raises(OSError):
        await r.run(scheduled=True)
    assert r.state()["day"]
    (tmp_path / "manual").mkdir()
    r2 = make(tmp_path / "manual", Chats())
    r2.ctx.docker.containers = hangs
    with pytest.raises(OSError):
        await r2.run()
    assert "day" not in r2.state()  # el manual no se come el programado


async def test_two_runs_at_once_only_one_starts(tmp_path):
    import asyncio
    ch = Chats()
    r = make(tmp_path, ch)
    gate = asyncio.Event()
    orig = r.collect

    async def slow(checks):
        await gate.wait()
        return await orig(checks)

    r.collect = slow
    first = asyncio.create_task(r.run())
    for _ in range(5):
        await asyncio.sleep(0)
    assert await asyncio.wait_for(r.run(), 1) is False
    gate.set()
    assert await first is True and len(ch.started) == 1


async def test_engines_that_cant_run_commands_in_read_are_told_not_to_try(tmp_path):
    # agy en «Solo mirar» no ejecuta nada: si se le deja intentarlo, acaba sin responder
    ch = Chats()
    await make(tmp_path, ch).run()
    (tmp_path / "c").mkdir()
    await make(tmp_path / "c", ch, engine="claude").run()
    agy, claude = ch.started[0]["text"], ch.started[1]["text"]
    assert "SIN HERRAMIENTAS" in agy and "opcional" not in agy
    assert "SIN HERRAMIENTAS" not in claude and "docker ps/logs" in claude


async def test_disks_are_in_the_data(tmp_path):
    ch = Chats()
    r = make(tmp_path, ch, checks=["disks"])
    r.ctx.cfg.disks = ["/srv"]
    await r.run()
    data = json.loads(next(tmp_path.glob("informe-*.json")).read_text())
    assert [d["mount"] for d in data["sistema"]["disks"]] == ["/srv"]
