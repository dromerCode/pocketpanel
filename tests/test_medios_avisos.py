"""Los avisos de las descargas y lo que puede bajar cada persona del bot (app/modules/medios/avisos.py)."""
import pytest

from app.modules.medios.almacen import Almacen
from app.modules.medios.avisos import GB, Avisos, SinHueco, ocupa
from app.telegram import TelegramError
from tests.medios_fakes import Reloj, opts


class Post:
    def __init__(self):
        self.d = {}

    def guardar(self):
        pass


class Tg:
    chat, listo, usuarios = "7", True, {"7", "8"}

    def __init__(self):
        self.chats, self.n, self.sonados, self.fallo, self.fotos, self.sin_foto = {}, 0, [], None, {}, False

    async def call(self, m, json):
        if self.fallo:
            raise self.fallo
        c = self.chats.setdefault(json["chat_id"], {})
        if m == "sendPhoto" and self.sin_foto:
            raise TelegramError(400, "wrong file identifier/HTTP URL specified")
        if m.endswith(("Photo", "Caption")):
            json["text"] = json["caption"]
        if m.startswith("edit"):
            assert (m == "editMessageCaption") == (json["message_id"] in self.fotos)
        if m in ("sendMessage", "sendPhoto"):
            self.n += 1
            if m == "sendPhoto":
                self.fotos[self.n] = json["photo"]
            c[self.n] = json["text"]
            self.sonados.append((json["chat_id"], json["text"]))
            return {"message_id": self.n}
        if m.startswith("edit"):
            c[json["message_id"]] = json["text"]
        else:
            del c[json["message_id"]]

    def ve(self, chat="7"):
        return list(self.chats.get(chat, {}).values())


class Banco:
    def __init__(self, tmp_path, **kw):
        self.post, self.tg, self.reloj = Post(), Tg(), Reloj()
        self.nuevo = lambda: Avisos(opts(telegram=True, **kw), Almacen(str(tmp_path)), self.post, self.tg, clock=self.reloj)
        self.a = self.nuevo()

    def baja(self, h, ep=None, **kw):
        self.post.d[h] = {"id": "tt1", "tipo": "series" if ep else "movie", "titulo": "A & B", "anio": 2020, "estado": "bajando", "temporada": 6,
                          "eps": [[6, ep]] if ep else None, "auto": bool(ep), "avisa": True, **kw}

    async def tick(self, *otros):
        push = self.a.tick(list(otros))
        if self.a.tarea:
            await self.a.tarea
        return push


async def test_one_message_that_ends_ringing(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", 3)
    b.baja("b", 4)
    assert await b.tick() == ["⬇ A & B 6x03, 6x04 · descargando"] and b.tg.ve() == ["⬇ <b>A &amp; B</b> 6x03, 6x04 · descargando"]
    b.post.d["a"]["terminado"] = True
    assert await b.tick() == [] and b.tg.ve() == ["<b>A &amp; B</b>\n✅ 6x03 · listo\n⬇ 6x04 · descargando"] and len(b.tg.sonados) == 1
    b.a = b.nuevo()  # se reinicia el panel
    b.post.d["b"]["estado"] = "quitado"  # atascado: otro lo releva, sin ruido
    b.baja("c", 4, sustituye="b")
    assert await b.tick() == [] and len(b.tg.sonados) == 1
    b.post.d["c"]["terminado"] = True
    assert await b.tick() == ["✅ A & B 6x03, 6x04 · listo"]
    assert b.tg.ve() == ["✅ <b>A &amp; B</b> 6x03, 6x04 · listo"] and len(b.tg.sonados) == 2
    assert await b.tick() == [] and b.a.grupos == []


async def test_what_joins_later_does_not_ring_again(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", 1)
    assert await b.tick() == ["⬇ A & B 6x01 · descargando"]
    for h, ep in (("b", 2), ("c", 3)):  # una serie entera sale en varias vueltas
        b.baja(h, ep)
        assert await b.tick() == []
    assert b.tg.ve() == ["⬇ <b>A &amp; B</b> 6x01, 6x02, 6x03 · descargando"] and len(b.tg.sonados) == 1


@pytest.mark.parametrize("sin_foto", [False, True])
async def test_with_the_poster(tmp_path, sin_foto):
    b = Banco(tmp_path)
    b.tg.sin_foto = sin_foto
    b.baja("a", 1, poster="https://x.example/p.jpg")
    b.baja("b", 2)
    await b.tick()
    b.post.d["a"]["terminado"] = True
    await b.tick()  # se edita como lo que es: foto o texto
    b.post.d["b"]["terminado"] = True
    await b.tick()
    assert b.tg.ve() == ["✅ <b>A &amp; B</b> 6x01, 6x02 · listo"]
    assert list(b.tg.fotos.values()) == ([] if sin_foto else ["https://x.example/p.jpg"] * 2)


async def test_who_gets_what(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", de="8", de_nombre="Ana")
    assert await b.tick("Torrentio no funciona") == ["Torrentio no funciona"] and b.tg.ve("8") == []
    b.post.d["a"]["terminado"] = True
    await b.tick()
    assert b.tg.ve("8") == ["✅ <b>A &amp; B (2020)</b> listo"]
    assert b.tg.ve() == ["Torrentio no funciona", "✅ <b>A &amp; B (2020)</b> listo\nPedido por Ana"]


async def test_stuck_removed_and_old_ones(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", 1)
    b.baja("b", 2, auto=False, parado=True)
    await b.tick()
    b.post.d["a"]["terminado"] = True
    assert await b.tick() == ["A & B · ✅ 6x01 · listo · ⏸ 6x02 · parado"]  # no se espera a uno que no avanza
    b.post.d["b"]["estado"] = "quitado"
    assert await b.tick() == [] and b.a.grupos == [] and len(b.tg.ve()) == 1
    b.baja("c", 5)
    await b.tick()
    b.post.d["c"]["estado"] = "quitado"
    assert await b.tick() == [] and b.a.grupos == [] and len(b.tg.ve()) == 1  # el de «descargando» se borra
    b.baja("d", 6)
    del b.post.d["d"]["avisa"]  # de antes de esto, a medias: solo el final
    assert await b.tick() == []
    b.post.d["d"]["terminado"] = True
    assert await b.tick() == ["✅ A & B 6x06 · listo"]


async def test_one_that_goes_before_it_is_told(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", 1, estado="descartado")
    assert await b.tick() == [] and b.a.grupos == [] and b.tg.sonados == []


async def test_switches_and_telegram_down(tmp_path):
    b = Banco(tmp_path, avisar_fin=False, avisar_series=False)
    b.baja("a", 1)
    assert await b.tick() == []
    b.post.d["a"]["terminado"] = True
    assert await b.tick() == [] and b.tg.sonados == []
    b = Banco(tmp_path / "x")
    b.tg.fallo = TelegramError(0, "no responde")
    b.baja("a", 1)
    await b.tick()
    b.tg.fallo = None
    await b.tick()
    assert len(b.tg.ve()) == 1  # llega cuando vuelve


def test_limit(tmp_path):
    b = Banco(tmp_path)
    b.a.reservar("8", "a", 20 * GB)
    with pytest.raises(SinHueco, match="unos 8,0 GB y te quedan 5,0 GB de los 25,0 GB.*Te cabrá"):
        b.a.reservar("8", "b", 8 * GB)
    b.a.reservar("9", "b", 8 * GB)  # cada uno, el suyo
    b.post.d["a"] = {"estado": "bajando", "de": "8", "bytes": 10 * GB}
    b.a._medir()
    assert b.a.queda("8") == 15 * GB  # lo que ocupa de verdad
    b.post.d["a"]["estado"] = "quitado"
    b.a._medir()
    assert b.a.queda("8") == 25 * GB  # no llegó a bajar
    b.a.reservar("8", "c", 25 * GB)
    with pytest.raises(SinHueco):
        b.a.reservar("8", "d", 0)  # no se sabe cuánto ocupa, y no queda nada
    b.reloj.t += 7 * 86400 + 1
    assert b.nuevo().queda("8") == 25 * GB
    b.a.opts["telegram_gb"] = 0
    assert b.a.queda("8") is None and b.a.reservar("8", "e", 900 * GB)


def test_unknown_sizes_one_at_a_time(tmp_path):
    b = Banco(tmp_path)
    b.a.reservar("8", "a", 0)
    with pytest.raises(SinHueco, match="espera un poco"):
        b.a.reservar("8", "b", 0)
    b.a.reservar("8", "c", 2 * GB)  # una que sí lo dice, vale
    assert b.a.sin_medir() == 2 * GB
    b.post.d["a"] = {"estado": "bajando", "de": "8", "bytes": 3 * GB}
    b.post.d["c"] = {"estado": "bajando", "de": "8"}
    b.a._medir()
    b.a.reservar("8", "b", 0)
    assert b.a.queda("8") == 20 * GB and b.a.sin_medir() == 2 * GB


async def test_not_lost_if_restarted_while_telegram_is_down(tmp_path):
    b = Banco(tmp_path)
    b.baja("a", 1)
    await b.tick()
    b.post.d["a"]["terminado"] = True
    b.tg.fallo = TelegramError(0, "no responde")
    await b.tick()
    b.a, b.tg.fallo = b.nuevo(), None
    await b.tick()
    assert b.tg.ve() == ["✅ <b>A &amp; B</b> 6x01 · listo"]
    b.a = b.nuevo()
    await b.tick()
    assert len(b.tg.sonados) == 2


def test_size_of_part_of_a_pack():
    t = {"tipo": "series", "temporadas": [{"temporada": 1, "episodios": [{"emitido": True}] * 10 + [{"emitido": False}]}]}
    x = {"titulo": t, "temporada": 1, "opcion": {"pack": "temporada", "tamano": 10 * GB, "tamano_de": "torrent", "tramo": None}}
    assert ocupa(x, [(1, 1), (1, 2)]) == 2 * GB and ocupa(x, None) == 10 * GB
    x["opcion"]["tamano_de"] = "archivo"
    assert ocupa(x, [(1, 1)]) == 10 * GB and ocupa(x, None) == 100 * GB
