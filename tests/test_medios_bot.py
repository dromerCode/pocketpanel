"""El bot de Telegram: la conversación (app/modules/medios/bot.py) y el que la lleva (extras/telegram-medios/bot.py)."""
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.modules.medios import bot as charla
from tests.medios_fakes import MB  # noqa: F401
from tests.test_medios_api import H1, H2, bot, con_torrentio, espera_tarea, panel, stream  # noqa: F401

U = "/api/medios/bot"


def habla(c, texto=None, **kw):
    r = c.post(U, json={"texto": texto, **kw})
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) == {"texto", "foto", "botones"}
    for f in d["botones"]:
        assert f and len(f) <= 8
        for b in f:
            assert b["texto"] and 0 < len(b["boton"].encode()) <= 64  # lo que admite Telegram
    return d


def pulsa(c, d, que):
    b = next(b for f in d["botones"] for b in f if que in b["texto"])
    return habla(c, boton=b["boton"])


def test_film_from_search_to_qbittorrent(panel):
    con_torrentio(panel, [stream(H1, "Night.of.the.Living.Dead.1968.1080p <b>Castellano", seeds=9)])
    c = bot(panel)
    d = habla(c, "living dead")
    assert any(b["boton"].startswith("t|movie|tt") and "🎬" in b["texto"] for f in d["botones"] for b in f), d
    d = habla(c, boton="t|movie|tt0063350")
    assert "1080p" in d["texto"] and "9 seeds" in d["texto"] and "&lt;b&gt;" in d["texto"]  # el nombre no mete etiquetas
    d = pulsa(c, d, "⬇ 1")
    assert "Añadido" in d["texto"] and len(panel.qbit.puestos) == 1
    assert "%" in pulsa(c, d, "Ver descargas")["texto"]


def test_collection_asks_first(panel):
    con_torrentio(panel, [stream(H1, "Horror Collection [27 Movies] 1080p Castellano")])
    c = bot(panel)
    d = pulsa(c, habla(c, boton="t|movie|tt0063350"), "⬇ 1")
    assert "varias películas" in d["texto"] and not panel.qbit.puestos
    assert "Añadido" in pulsa(c, d, "Bajarlas todas")["texto"] and len(panel.qbit.puestos) == 1


def test_series_seasons_episodes_and_missing_ones(panel):
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E02.1080p Castellano", seeds=9)])
    c = bot(panel)
    d = pulsa(c, habla(c, boton="t|series|tt1748166"), "Temporada 1")
    assert [b["texto"] for b in d["botones"][0]][:3] == ["1", "2", "3"]
    d2 = habla(c, boton=d["botones"][0][1]["boton"])
    assert "1x02" in d2["texto"] and "Pioneer.One.S01E02" in d2["texto"]
    d = pulsa(c, pulsa(c, d, "que faltan"), "Ver cómo va")
    espera_tarea(panel, next(iter([*d["botones"][0]]))["boton"].split("|")[-1]) if "Actualizar" in json.dumps(d, ensure_ascii=False) else None
    assert panel.qbit.puestos


@pytest.mark.parametrize("boton", ["x", "t", "s|tt1748166|uno|0", "o|series|tt1748166|1|2||sobra|más", "a|nada|", "t|movie|../etc", "j|nada", "s|tt1748166|99|0"])
def test_old_or_made_up_buttons(panel, boton):
    d = habla(bot(panel), boton=boton)
    assert "⚠" in d["texto"] or d["texto"] == charla.CADUCADO
    assert not panel.qbit.puestos


def test_commands_and_errors_are_text(panel):
    c = bot(panel)
    for t in ("/start", "/ayuda", "/buscar", "/loquesea"):
        assert habla(c, t)["texto"] == charla.AYUDA
    assert habla(c, "/descargas@mi_bot")["botones"]
    assert "ningún proveedor" in habla(c, boton="t|movie|tt0063350")["texto"]
    panel.ctx.downloads_qbit = None
    assert "qBittorrent" in habla(c, "/descargas")["texto"]
    assert c.post(U, json={"texto": "x" * 501}).status_code == 400


def test_the_key_is_good_for_nothing_else(panel):
    """403 en todo el panel fuera de /api/medios, salvo /api/agent (quién soy) y lo que es público para cualquiera."""
    c, nadie = bot(panel), TestClient(panel.app, client=("10.0.0.7", 4001))
    vistas = 0
    for ruta, ops in panel.app.openapi()["paths"].items() if panel.app.openapi_url else []:
        for m in ops:
            vistas += _cerrada(c, nadie, m, ruta)
    if not vistas:  # sin openapi: las rutas, a mano
        for r in _rutas(panel.app):
            for m in r.methods - {"HEAD", "OPTIONS"}:
                vistas += _cerrada(c, nadie, m, r.path)
    assert vistas > 20
    assert bot(panel, write=False).post(U, json={"texto": "x"}).status_code == 403


def _rutas(app):
    from fastapi.routing import APIRoute
    pila, out = list(app.routes), []
    while pila:
        r = pila.pop()
        if isinstance(r, APIRoute):
            out.append(r)
        elif getattr(r, "original_router", None) is not None:
            pila += r.original_router.routes
    return out


def _cerrada(c, nadie, metodo, ruta) -> int:
    if not ruta.startswith("/api/") or ruta.startswith("/api/medios") or ruta == "/api/agent":
        return 0
    u = ruta.replace("{", "").replace("}", "")
    if nadie.request(metodo, u).status_code != 401:
        return 0  # pública
    r = c.request(metodo, u)
    assert r.status_code == 403, (metodo, ruta, r.status_code)
    return 1


# --- el que lleva y trae ------------------------------------------------------------------------------------------

@pytest.fixture
def lleva(monkeypatch):
    spec = importlib.util.spec_from_file_location("bot_telegram", Path(__file__).parent.parent / "extras/telegram-medios/bot.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.TOKEN, m.CLAVE, m.USUARIOS, m.visto = "123:SECRETO", "ppk_x", {"7"}, []
    m.respuesta = (200, {"texto": "hola", "foto": None, "botones": [[{"texto": "A", "boton": "d"}]]})

    def pide(url, datos, cabeceras, timeout):
        m.visto.append((url.rsplit("/", 1)[1], datos))
        return m.respuesta if url.endswith("/api/medios/bot") else (200, {"ok": True})
    monkeypatch.setattr(m, "pide", pide)
    return m


def mensaje(quien, **kw):
    return {"message_id": 5, "from": {"id": quien}, "chat": {"id": quien, "type": "private"}, **kw}


def test_carries_text_and_buttons(lleva):
    lleva.atiende({"message": mensaje(7, text="dune")})
    assert [v[0] for v in lleva.visto] == ["sendChatAction", "bot", "sendMessage"] and lleva.visto[1][1] == {"texto": "dune"}
    assert lleva.visto[2][1]["reply_markup"] == {"inline_keyboard": [[{"text": "A", "callback_data": "d"}]]}
    lleva.visto.clear()
    lleva.atiende({"callback_query": {"id": "9", "from": {"id": 7}, "data": "d", "message": mensaje(1)}})
    assert [v[0] for v in lleva.visto] == ["answerCallbackQuery", "sendChatAction", "bot", "editMessageText"]


def test_strangers_never_reach_the_panel(lleva):
    lleva.atiende({"message": mensaje(8, text="dune")})
    lleva.atiende({"callback_query": {"id": "9", "from": {"id": 8}, "data": "d", "message": mensaje(7)}})
    lleva.atiende({"message": {**mensaje(8, text="x"), "chat": {"id": -1, "type": "group"}}})
    assert [v[0] for v in lleva.visto] == ["sendMessage", "answerCallbackQuery"] and "Tu ID es 8" in lleva.visto[0][1]["text"]


@pytest.mark.parametrize("codigo, dice", [(403, "clave"), (0, "no contesta"), (502, "no contesta")])
def test_panel_errors(lleva, codigo, dice):
    lleva.respuesta = (codigo, {"detail": "x"})
    lleva.atiende({"message": mensaje(7, text="dune")})
    assert dice in lleva.visto[-1][1]["text"]


def test_the_token_is_not_logged(capsys):
    spec = importlib.util.spec_from_file_location("bot_telegram2", Path(__file__).parent.parent / "extras/telegram-medios/bot.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.TOKEN = "123:SECRETO"

    def falla(req, timeout):
        raise OSError(req.full_url)
    m.urllib.request.urlopen, antes = falla, m.urllib.request.urlopen
    try:
        assert m.telegram("getMe")[0] == 0
    finally:
        m.urllib.request.urlopen = antes
    assert "SECRETO" not in "".join(capsys.readouterr())
