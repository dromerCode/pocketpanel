"""La conversación del Indexador con el bot de Telegram (app/modules/medios/bot.py). El que la lleva: test_telegram.py."""
import json

import pytest
from fastapi.testclient import TestClient

from app.modules.medios import bot as charla
from tests.test_medios_api import H1, H2, bot, con_torrentio, espera_tarea, panel, stream  # noqa: F401


@pytest.fixture
def c(panel):  # noqa: F811
    return panel


def habla(c, texto=None, boton=None, quien="7"):
    d = c.portal.call(c.ctx.telegram.contesta, {"id": quien, "nombre": "Ana"}, texto, boton)
    assert set(d) == {"texto", "foto", "botones"}
    for f in d["botones"]:
        assert f and len(f) <= 8
        for b in f:
            assert b["texto"] and 0 < len(b["boton"].encode()) <= 64  # lo que admite Telegram
    return d


def pulsa(c, d, que, **kw):
    b = next(b for f in d["botones"] for b in f if que in b["texto"])
    return habla(c, boton=b["boton"], **kw)


def test_film_from_search_to_qbittorrent(panel, c):
    con_torrentio(panel, [stream(H1, "Night.of.the.Living.Dead.1968.1080p <b>Castellano", seeds=9)])
    d = habla(c, "living dead")
    assert any(b["boton"].startswith("t|movie|tt") and "🎬" in b["texto"] for f in d["botones"] for b in f), d
    d = habla(c, boton="t|movie|tt0063350")
    assert "1080p" in d["texto"] and "9 seeds" in d["texto"] and "&lt;b&gt;" in d["texto"]  # el nombre no mete etiquetas
    d = pulsa(c, d, "⬇ 1")
    assert "Añadido" in d["texto"] and len(panel.qbit.puestos) == 1
    assert "%" in pulsa(c, d, "Ver descargas")["texto"]


def test_collection_asks_first(panel, c):
    con_torrentio(panel, [stream(H1, "Horror Collection [27 Movies] 1080p Castellano")])
    d = pulsa(c, habla(c, boton="t|movie|tt0063350"), "⬇ 1")
    assert "varias películas" in d["texto"] and not panel.qbit.puestos
    assert "Añadido" in pulsa(c, d, "Bajarlas todas")["texto"] and len(panel.qbit.puestos) == 1


def test_series_seasons_episodes_and_missing_ones(panel, c):
    con_torrentio(panel, [stream(H1, "Pioneer.One.S01E02.1080p Castellano", seeds=9)])
    d = pulsa(c, habla(c, boton="t|series|tt1748166"), "Temporada 1")
    assert [b["texto"] for b in d["botones"][0]][:3] == ["1", "2", "3"]
    d2 = habla(c, boton=d["botones"][0][1]["boton"])
    assert "1x02" in d2["texto"] and "Pioneer.One.S01E02" in d2["texto"]
    d = pulsa(c, pulsa(c, d, "que faltan"), "Ver cómo va")
    espera_tarea(panel, next(iter([*d["botones"][0]]))["boton"].split("|")[-1]) if "Actualizar" in json.dumps(d, ensure_ascii=False) else None
    assert panel.qbit.puestos


@pytest.mark.parametrize("boton", ["x", "t", "s|tt1748166|uno|0", "o|series|tt1748166|1|2||sobra|más", "a|nada|", "t|movie|../etc", "j|nada", "s|tt1748166|99|0"])
def test_old_or_made_up_buttons(panel, boton):
    d = habla(panel, boton=boton)
    assert "⚠" in d["texto"] or d["texto"] == charla.CADUCADO
    assert not panel.qbit.puestos


def test_commands_and_errors_are_text(panel, c):
    for t in ("/start", "/ayuda", "/buscar", "/loquesea"):
        assert habla(c, t)["texto"] == charla.AYUDA
    assert habla(c, "/descargas@mi_bot")["botones"]
    assert "ningún proveedor" in habla(c, boton="t|movie|tt0063350")["texto"]
    panel.ctx.downloads_qbit = None
    assert "qBittorrent" in habla(c, "/descargas")["texto"]


def test_others_have_a_limit_and_see_only_theirs(panel, c):
    con_torrentio(panel, [stream(H1, "Night.of.the.Living.Dead.1968.1080p Castellano"), {**stream(H2, "Night.of.the.Living.Dead.1968.2160p"), "title":
                                                                                          "Night.of.the.Living.Dead.1968.2160p Castellano\n👤 3 💾 30 GB ⚙️ web"}])
    d = habla(c, boton="t|movie|tt0063350", quien="8")
    assert "Te quedan 25,0 GB" in d["texto"] and "Te quedan" not in habla(c, boton="t|movie|tt0063350")["texto"]
    grande = next(i for i in (1, 2) if "30.0 GB" in d["texto"].split(f"<b>{i}.</b>")[1].split("<b>")[0])
    no = pulsa(c, d, f"⬇ {grande}", quien="8")
    assert "ocupa unos 30,0 GB" in no["texto"] and "Te cabrá" not in no["texto"] and not panel.qbit.puestos
    assert "⬇" in str(pulsa(c, no, "Otras opciones", quien="8")["botones"])
    panel.qbit.sitio = 50 * 1024 ** 3
    assert "poco sitio" in pulsa(c, d, f"⬇ {3 - grande}", quien="8")["texto"] and not panel.qbit.puestos
    panel.qbit.sitio *= 10
    assert "Añadido" in pulsa(c, d, f"⬇ {3 - grande}", quien="8")["texto"]
    x = next(h for h in panel.ctx.hooks if hasattr(h, "avisos")).fichas.d[H1]
    assert (x["de"], x["de_nombre"]) == ("8", "Ana")
    assert "Te quedan 24,0 GB" in habla(c, "/descargas", quien="8")["texto"]
    assert "Living Dead" in habla(c, "/descargas", quien="8")["texto"] and "Living Dead" not in habla(c, "/descargas", quien="9")["texto"]
    assert "Añadido" in pulsa(c, habla(c, boton="t|movie|tt0063350"), f"⬇ {grande}")["texto"]  # el dueño, lo que quiera
    assert "desde el panel" not in habla(c, "/ayuda", quien="8")["texto"]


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


