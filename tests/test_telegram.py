"""El bot de Telegram del panel (app/telegram.py), su conexión y el paso desde que era de Bolsa."""
import asyncio
import json

import httpx
import pytest
import yaml

from app.connections import CONNECTIONS, ConnectionFailed
from app.secrets import load_secrets, save_secrets
from app.telegram import Telegram, TelegramError
from tests.test_connections import load
from tests.test_modules import client

TOKEN = "123:SECRETO"


class Servidor:
    """api.telegram.org: apunta lo que se le pide; `fallos`: {método: (código, descripción)}."""
    def __init__(self, *tandas, **fallos):
        self.visto, self.tandas, self.fallos = [], list(tandas), fallos
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self))

    async def __call__(self, r):
        m = r.url.path.rsplit("/", 1)[1]
        assert r.url.path.startswith(f"/bot{TOKEN}/")
        self.visto.append((m, json.loads(r.content or "{}")))
        if m in self.fallos:
            return httpx.Response(self.fallos[m][0], json={"ok": False, "description": self.fallos[m][1]})
        if m == "getUpdates":
            await asyncio.sleep(0 if self.tandas else 9)
            return httpx.Response(200, json={"ok": True, "result": self.tandas.pop(0)})
        return httpx.Response(200, json={"ok": True, "result": {}})

    def de(self, *metodos):
        return [(m, d) for m, d in self.visto if m in metodos]


async def contesta(quien, texto, boton):
    assert quien == {"id": quien["id"], "nombre": quien["id"]}
    if texto == "explota":
        raise RuntimeError(TOKEN)
    return {"texto": f"eco {texto or boton}", "foto": None, "botones": [[{"texto": "A", "boton": "d"}]]}


def mensaje(quien, **kw):
    return {"message_id": 5, "from": {"id": quien}, "chat": {"id": quien, "type": "private"}, **kw}


def tg(s, **kw):
    t = Telegram(TOKEN, "7", s.http)
    t.escuchar(contesta, [("ayuda", "x")], **kw)
    return t


async def vive(t, s, hasta, veces=1):
    await t.start()
    for _ in range(200):
        if len(s.de(hasta)) >= veces:
            break
        await asyncio.sleep(.01)
    await t.stop()


async def test_answers_messages_and_buttons():
    s = Servidor([{"update_id": 3, "message": mensaje(7, text="explota")}, {"update_id": 4, "message": mensaje(7, text="dune")}],
                 [{"update_id": 5, "callback_query": {"id": "9", "from": {"id": 7}, "data": "t|x", "message": mensaje(1)}}])
    await vive(tg(s), s, "editMessageText")
    assert [d["text"] for _, d in s.de("sendMessage", "editMessageText")] == ["eco dune", "eco t|x"]
    assert s.de("sendMessage")[0][1]["reply_markup"] == {"inline_keyboard": [[{"text": "A", "callback_data": "d"}]]}
    assert [d["offset"] for _, d in s.de("getUpdates")][:2] == [0, 5] and s.de("answerCallbackQuery")


async def test_only_for_whom_it_is():
    s = Servidor()
    t = tg(s, usuarios=["8"])
    await t._atiende({"message": mensaje(8, text="hola")})
    s.visto.clear()
    await t._atiende({"message": mensaje(6, text="dune")})
    await t._atiende({"callback_query": {"id": "9", "from": {"id": 6}, "data": "d", "message": mensaje(7)}})
    await t._atiende({"message": {**mensaje(6, text="x"), "chat": {"id": -1, "type": "group"}}})
    assert [m for m, _ in s.visto] == ["sendMessage", "answerCallbackQuery"] and "Tu ID es 6" in s.visto[0][1]["text"]


async def test_not_listening_costs_nothing():
    s = Servidor()
    for t in (Telegram(TOKEN, "7", s.http), Telegram("", "", s.http)):
        await t.start()
        assert t._tarea is None
    assert s.visto == []


async def test_says_so_when_another_program_reads_the_bot(monkeypatch, caplog):
    s = Servidor(getUpdates=(409, "Conflict: terminated by other getUpdates request"))
    dormir = asyncio.sleep
    monkeypatch.setattr("app.telegram.asyncio.sleep", lambda n: dormir(0.001))
    t = tg(s)
    await t.start()
    while len(s.de("getUpdates")) < 12:
        await dormir(.01)
    await t.stop()
    assert len(s.de("sendMessage")) == 1 and "Otro programa" in s.de("sendMessage")[0][1]["text"]
    assert "SECRETO" not in caplog.text


async def test_errors_never_carry_the_token():
    def falla(r):
        raise httpx.ConnectError(str(r.url))
    with pytest.raises(TelegramError) as e:
        await Telegram(TOKEN, "7", httpx.AsyncClient(transport=httpx.MockTransport(falla))).call("getMe")
    assert "SECRETO" not in str(e.value) and e.value.__cause__ is None


@pytest.mark.parametrize("fallos, dice", [({}, None), ({"getMe": (401, "Unauthorized")}, "token"), ({"getChat": (400, "chat not found")}, "chat")])
async def test_connection_check(fallos, dice):
    v, s = {"token": TOKEN, "chat": "7"}, Servidor(**fallos)
    if not dice:
        return await CONNECTIONS["telegram"].check(v, s.http)
    with pytest.raises(ConnectionFailed, match=dice):
        await CONNECTIONS["telegram"].check(v, s.http)


@pytest.mark.parametrize("conexiones", ["", "connections:\n  qbittorrent: {url: 'http://127.0.0.1:1'}\n", "connections:\n"])
def test_the_bot_of_stocks_becomes_a_connection(tmp_path, conexiones):
    data = str(tmp_path / "data")
    save_secrets(data, "stocks", {"telegram_token": TOKEN})
    viejo = f"name: casa  # mi servidor\n{conexiones}modules:\n  stocks: {{enabled: true, telegram_chat: 42, max_positions: 2}}\n"
    cfg = load(tmp_path, viejo)
    assert cfg.conn("telegram") == {"chat": "42", "token": TOKEN} and cfg.mod("stocks")["telegram"] is True
    assert "telegram_token" not in load_secrets(data).get("stocks", {})
    nuevo = (tmp_path / "config.yml").read_text()
    assert "# mi servidor" in nuevo and yaml.safe_load(nuevo)["connections"]["telegram"] == {"chat": "42"}
    assert "telegram_chat" not in nuevo and (tmp_path / "config.yml.bak-telegram").read_text() == viejo
    assert load(tmp_path).conn("telegram")["chat"] == "42" and (tmp_path / "config.yml").read_text() == nuevo


def test_stocks_without_telegram_moves_too(tmp_path):
    cfg = load(tmp_path, "modules:\n  stocks: {enabled: true, telegram_chat: ''}\n")
    assert cfg.conn("telegram") == {"chat": ""} and "telegram" not in (tmp_path / "config.yml").read_text()


def test_each_module_has_its_switch(tmp_path):
    save_secrets(str(tmp_path / "data"), "telegram", {"token": TOKEN})
    yml = "connections: {telegram: {chat: '7'}}\nmodules:\n  medios: {enabled: true, telegram: %s, telegram_usuarios: '8, 9'}\n"
    ctx = client(tmp_path, yml % "true").app.state.ctx
    assert ctx.telegram.contesta and ctx.telegram.usuarios == {"7", "8", "9"}
    c = client(tmp_path, yml % "false")
    assert c.app.state.ctx.telegram.contesta is None
    assert TOKEN not in c.get("/api/connections").text
