"""Lo que se avisa de cada descarga y lo que puede bajar cada persona del bot .

De cada título hay un solo mensaje de Telegram mientras baja. Editarlo no suena, así que eso se deja para los cambios sin
importancia: al terminar se borra y se manda otro. El dueño recibe lo de todos; los demás, solo cuando acaba lo que pidieron.
Se mira todo en las fichas (fichas.py): quien manda una descarga no tiene que avisar a nadie."""
import asyncio
import html
import json
import logging
import time
from collections import deque
from contextvars import ContextVar

from ...base.downloads.downloads import DownloadsError
from ...telegram import TelegramError
from .fichas import FUERA
from .seguidas import etiqueta

log = logging.getLogger("pocketpanel.medios")
SEMANA = 7 * 86400
GB = 1024 ** 3
COMO = (("✅", "listo"), ("⬇", "descargando"), ("⏸", "parado"))
# Quién pide lo que se está haciendo, {"id", "nombre"}: None si es el dueño o el panel. Lo hereda la tarea que se lance
QUIEN: ContextVar[dict | None] = ContextVar("quien", default=None)


class SinHueco(DownloadsError):
    """No le cabe en lo que puede bajar."""


def gb(n: float) -> str:
    return f"{n / GB:.1f}".replace(".", ",") + " GB"


def portada(x: dict) -> str | None:
    return x.get("poster") or (f"https://images.metahub.space/poster/small/{x['id']}/img" if x.get("id") else None)


def hecho(x: dict) -> bool:
    return bool(x.get("terminado")) or x["estado"] not in ("bajando", *FUERA)


def ocupa(x: dict, quiere: list | None) -> int:
    """Lo que bajará una opción, en bytes, a ojo: hay proveedores que dicen lo del torrent entero y otros lo del archivo."""
    o, t = x["opcion"], x["titulo"]
    if not o["pack"] or t["tipo"] == "movie":
        return o["tamano"] or 0
    n = o["tramo"][1] - o["tramo"][0] + 1 if o["tramo"] else sum(e["emitido"] for s in t["temporadas"] if s["temporada"] == x["temporada"] for e in s["episodios"])
    uno = (o["tamano"] or 0) / (max(n, 1) if o["tamano_de"] == "torrent" else 1)
    return int(uno * (len(quiere) if quiere else n))


class Avisos:
    def __init__(self, opts: dict, almacen, fichas, tg, push_fin: bool = True, clock=time.time):
        """`push_fin`: si el push de «terminada» es cosa de aquí (no, si ya lo manda Descargas)."""
        self.opts, self.almacen, self.fichas, self.tg, self.push_fin, self.clock = opts, almacen, fichas, tg, push_fin, clock
        self.cola: deque = deque(maxlen=200)  # (grupo o None, chat, texto, "manda" | "edita" | "borra")
        self.tarea: asyncio.Task | None = None
        try:
            d = almacen.leer("avisos")
            self.grupos, self.usos = list(d["grupos"]), dict(d["usos"])
            for g, *resto in d.get("cola", []):  # lo que no llegó a salir, con su grupo si sigue abierto
                self.cola.append((next((x for x in self.grupos if x == g), g), *resto))
        except (ValueError, KeyError, TypeError):
            self.grupos, self.usos = [], {}

    def guardar(self) -> None:
        self.almacen.poner("avisos", {"grupos": self.grupos, "usos": self.usos, "cola": list(self.cola)})

    # ---------- lo que puede bajar cada uno ----------

    def _suyos(self, quien: str) -> list[dict]:
        return [u for u in self.usos.get(quien, []) if u["cuando"] > self.clock() - SEMANA]

    def queda(self, quien: str) -> int | None:
        """Bytes que le quedan. None: sin límite."""
        tope = self.opts["telegram_gb"] * GB
        return max(0, tope - sum(u["bytes"] for u in self._suyos(quien))) if tope else None

    def reservar(self, quien: str, h: str, n: int) -> dict:
        """Lo apunta antes de mandarlo, para que dos a la vez no se cuelen. El tamaño de verdad se pone al saberlo."""
        queda = self.queda(quien)
        if queda is not None and not n and any(not u["bytes"] and not u.get("medido") for u in self._suyos(quien)):
            raise SinHueco("no dice cuánto ocupa, y de la anterior aún no se sabe: espera un poco o elige otra")
        if queda is not None and (n > queda or not queda):
            tope, libre, cuando = self.opts["telegram_gb"] * GB, queda, None
            for u in sorted(self._suyos(quien), key=lambda u: u["cuando"]):
                libre += u["bytes"]
                if libre >= max(n, 1):
                    cuando = time.strftime("%d/%m a las %H:%M", time.localtime(u["cuando"] + SEMANA))
                    break
            raise SinHueco((f"ocupa unos {gb(n)} y te quedan" if n else "te quedan") + f" {gb(queda)} de los {gb(tope)} de cada 7 días"
                           + (f". Te cabrá el {cuando}" if cuando and n <= tope else ""))
        uso = {"cuando": self.clock(), "hash": h, "bytes": n}
        self.usos[quien] = [*self._suyos(quien), uso]
        self.guardar()
        return uso

    def soltar(self, quien: str, uso: dict) -> None:
        self.usos[quien] = [u for u in self.usos.get(quien, []) if u is not uso]
        self.guardar()

    def releva(self, quien: str, viejo: str, nuevo: str, n: int) -> None:
        """Lo que pidió se ha cambiado por otro, que cuenta en su lugar. No se le pregunta si le cabe: no lo ha elegido."""
        for u in self.usos.get(quien, []):
            if u["hash"] == viejo:
                u.update(hash=nuevo, bytes=n, medido=False)
        self.guardar()

    def sin_medir(self) -> int:
        """Lo reservado que qBittorrent aún no cuenta como ocupado."""
        return sum(u["bytes"] for us in self.usos.values() for u in us if not u.get("medido"))

    def _medir(self) -> bool:
        antes = json.dumps(self.usos)
        for quien, us in self.usos.items():
            ultimos = {u["hash"]: u for u in us}
            for u in us:
                x = self.fichas.d.get(u["hash"])
                if ultimos[u["hash"]] is not u or (not x or x.get("de") != quien) and u["cuando"] < self.clock() - 600:
                    u["medido"] = True  # lo ha vuelto a pedir, o ya no hay ficha: se queda en lo que se sabía
                elif x and x.get("de") == quien:
                    fuera = x["estado"] in FUERA and not hecho(x)
                    u["bytes"], u["medido"] = 0 if fuera else u["bytes"] if x.get("bytes") is None else x["bytes"], fuera or hecho(x) or x.get("bytes") is not None
        return json.dumps(self.usos) != antes

    # ---------- los mensajes ----------

    def _texto(self, g: dict, xs: list[dict], dueno: bool) -> str:
        por: dict[str, int] = {}
        for x in xs:
            k = 0 if hecho(x) else 2 if x.get("parado") and not x.get("auto") else 1
            eps = x.get("quiere") or x.get("eps")
            for e in ([""] if x["tipo"] == "movie" else [etiqueta(*e) for e in eps] if eps else [f"T{x['temporada']}"]):
                por[e] = min(k, por.get(e, 9))
        x, lineas = xs[0], []
        nombre = html.escape(f"{x['titulo']} ({x['anio']})" if x["tipo"] == "movie" and x.get("anio") else x["titulo"], quote=False)
        for k, (icono, como) in enumerate(COMO):
            if eps := [e for e in por if por[e] == k]:
                lineas.append((icono, f"{', '.join(eps)} · {como}".removeprefix(" · ")))
        pide = f"\nPedido por {html.escape(x['de_nombre'], quote=False)}" if dueno and x.get("de") else ""
        if len(lineas) == 1:
            return f"{lineas[0][0]} <b>{nombre}</b> {lineas[0][1]}{pide}"
        return f"<b>{nombre}</b>\n" + "\n".join(f"{i} {t}" for i, t in lineas) + pide

    def tick(self, otros: list[str]) -> list[str]:
        """Cada 30 s. `otros`: avisos sueltos para el dueño. Devuelve los que van por push; los de Telegram salen aparte."""
        push, cambia = list(otros), self._medir()
        yo = self.tg.chat if self.tg and self.tg.listo and self.opts["telegram"] else None
        if yo:
            self.cola.extend((None, yo, html.escape(t, quote=False), "manda") for t in otros)
        nuevas = [(h, x) for h, x in self.fichas.d.items() if x.get("avisa", x["estado"] == "bajando" and not x.get("terminado"))]
        for h, x in nuevas:
            g = next((g for g in self.grupos if g["id"] == x["id"] and g["de"] == x.get("de")), None)
            if not g and x.get("mejora"):  # ya se dijo que el capítulo estaba: que mejore no se cuenta
                x["avisa"] = False
                continue
            if not g:
                g = {"id": x["id"], "de": x.get("de"), "hashes": [], "msgs": {}, "texto": "", "hechos": 0}
                self.grupos.append(g)
            g["hashes"] = [*(k for k in g["hashes"] if k != h), h]
            # Suena al empezar lo que nadie ha pedido en ese momento: lo que sale de una serie que se sigue
            g["suena"] = g.get("suena") or x.get("avisa") is True and x.get("auto") and not x.get("pedido") and not x.get("sustituye")
            x["avisa"] = False
        for g in list(self.grupos):
            xs = [x for h in g["hashes"] if (x := self.fichas.d.get(h)) and (x["estado"] not in FUERA or hecho(x))]
            listos = sum(map(hecho, xs))
            siguen = any(not hecho(x) and (x.get("auto") or not x.get("parado")) for x in xs)
            texto = self._texto(g, xs, False) if xs else ""
            if xs:
                g["foto"] = portada(xs[0])
            # Suena una vez por grupo: lo que se va sumando mientras tanto (una serie entera sale en varias vueltas) lo edita
            empieza, acaba = g.pop("suena", False) and bool(xs) and not g.get("sono"), listos > g["hechos"] and not siguen
            g["sono"] = g.get("sono") or empieza
            if all(map(hecho, xs)):
                self.grupos.remove(g)
                cambia = True
            if texto == g["texto"] and not empieza and not acaba:
                continue
            cambia, g["texto"] = True, texto
            avisa = bool(acaba and self.opts["avisar_fin"] or empieza and not acaba and self.opts["avisar_series"])
            if avisa and (self.push_fin or not acaba):
                push.append(html.unescape(self._texto(g, xs, True)).replace("<b>", "").replace("</b>", "").replace("\n", " · "))
            if acaba:
                g["hechos"] = listos
            if yo:
                self.cola.append((g, yo, self._texto(g, xs, True) if xs else "", "manda" if avisa else "edita" if xs else "borra"))
            if yo and g["de"] in self.tg.usuarios and g["de"] != yo and acaba:
                self.cola.append((g, g["de"], texto, "manda"))
        if nuevas:
            self.fichas.guardar()
        if cambia or nuevas:
            self.guardar()
        if self.cola and (self.tarea is None or self.tarea.done()):
            self.tarea = asyncio.create_task(self._reparte())
        return push

    async def _reparte(self) -> None:
        while self.cola:
            try:
                await self._uno(*self.cola[0])
            except TelegramError as e:
                if e.codigo in (0, 429) or e.codigo >= 500:
                    return  # a la próxima
                log.warning("aviso: %s", e)
            except Exception as e:  # noqa: BLE001 — uno raro no para a los demás
                log.warning("aviso: %s", type(e).__name__)
            self.cola.popleft()
            self.guardar()

    async def _uno(self, g: dict | None, chat: str, texto: str, que: str) -> None:
        cuerpo = {"chat_id": chat, "text": texto[:4000], "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
        viejo = g["msgs"].get(chat) if g else None
        con_foto = viejo and chat in g.get("fotos", [])
        pie = {"chat_id": chat, "caption": texto[:1000], "parse_mode": "HTML"}
        if que == "manda":
            m = None
            if g and g.get("foto"):
                try:
                    m = await self.tg.call("sendPhoto", json={**pie, "photo": g["foto"]})
                except TelegramError as e:
                    if e.codigo != 400:  # 400: no ha podido coger la imagen. Va sin ella
                        raise
                g["fotos"] = [c for c in g.get("fotos", []) if c != chat] + ([chat] if m else [])
            m = m or await self.tg.call("sendMessage", json=cuerpo)
            if g:
                g["msgs"][chat] = m["message_id"]
        if not viejo:
            return
        try:
            if que == "edita" and con_foto:
                return await self.tg.call("editMessageCaption", json={**pie, "message_id": viejo})
            if que == "edita":
                return await self.tg.call("editMessageText", json={**cuerpo, "message_id": viejo})
            await self.tg.call("deleteMessage", json={"chat_id": chat, "message_id": viejo})
        except TelegramError as e:  # ya no está, dice lo mismo o tiene más de dos días y no se puede borrar
            log.info("aviso: %s", e)
