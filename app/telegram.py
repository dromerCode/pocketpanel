"""El bot de Telegram del panel: uno para todo, puesto en Conexiones. Los módulos lo tienen en ctx.telegram, con su interruptor
en sus ajustes. Para mandar, `call`. Para que conteste, `escuchar`: solo entonces se leen los mensajes del bot (preguntando a
Telegram; no hace falta abrir ningún puerto). El token va en la URL de cada petición: ningún error la lleva."""
import asyncio
import json
import logging

import httpx

log = logging.getLogger("pocketpanel.telegram")
ESPERA = 50          # s que Telegram deja abierta la pregunta si no hay mensajes
A_LA_VEZ = 4
OCUPADO = 5          # 409 seguidos (uno o dos son normales al reiniciar): otro programa lee este bot


class TelegramError(Exception):
    def __init__(self, codigo: int, texto: str):
        super().__init__(texto)
        self.codigo = codigo


class Telegram:
    def __init__(self, token: str, chat: str, http=None):
        self.token, self.chat = (token or "").strip(), str(chat or "").strip()
        self._http = http
        self.contesta, self.usuarios, self.ordenes = None, set(), []
        self._tarea: asyncio.Task | None = None
        self._vivas: set[asyncio.Task] = set()

    @property
    def listo(self) -> bool:
        return bool(self.token and self.chat)

    @property
    def http(self):
        self._http = self._http or httpx.AsyncClient(timeout=30)
        return self._http

    async def call(self, metodo: str, **kw):
        """Una llamada a la API del bot (json=…, data=…, files=…). Devuelve `result`; TelegramError si no va."""
        try:
            r = await self.http.post(f"https://api.telegram.org/bot{self.token}/{metodo}", **kw)
            d = json.loads(r.text)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise TelegramError(0, f"Telegram no responde ({type(e).__name__})") from None
        except ValueError:
            d = {}
        if r.status_code != 200:
            raise TelegramError(r.status_code, f"Telegram {metodo}: {r.status_code} {d.get('description', '')}".strip())
        return d.get("result")

    # ---------- contestar ----------

    def escuchar(self, contesta, ordenes: list[tuple[str, str]], usuarios=()) -> None:
        """`contesta(quien, texto, boton)`, con `quien` {"id", "nombre"} → {"texto": HTML, "foto": URL o None, "botones": filas de {"texto", "boton"}}. Solo se
        atiende al chat de Conexiones y a los `usuarios` que se añadan."""
        self.contesta, self.ordenes, self.usuarios = contesta, ordenes, {self.chat, *map(str, usuarios)}

    async def start(self) -> None:
        if self.listo and self.contesta:
            self._tarea = asyncio.create_task(self._bucle())

    async def stop(self) -> None:
        for t in [self._tarea, *self._vivas]:
            if t:
                t.cancel()
        if self._http:
            await self._http.aclose()

    async def _bucle(self) -> None:
        desde, ocupado, puestas = 0, 0, False
        turno = asyncio.Semaphore(A_LA_VEZ)  # una búsqueda lenta no hace esperar a los demás
        while True:
            try:
                if not puestas:
                    await self.call("setMyCommands", json={"commands": [{"command": a, "description": b} for a, b in self.ordenes],
                                                           "scope": {"type": "all_private_chats"}})
                    puestas = True
                us = await self.call("getUpdates", timeout=ESPERA + 15, json={
                    "timeout": ESPERA, "offset": desde, "allowed_updates": ["message", "callback_query"]})
                ocupado = 0
                for u in us or []:
                    desde = u["update_id"] + 1
                    t = asyncio.create_task(self._uno(u, turno))
                    self._vivas.add(t)
                    t.add_done_callback(self._vivas.discard)
            except TelegramError as e:
                ocupado = ocupado + 1 if e.codigo == 409 else 0
                if ocupado == OCUPADO:
                    await self._di_ocupado()
                if e.codigo != 409 or ocupado == OCUPADO:
                    log.warning("%s", e)
                await asyncio.sleep(300 if e.codigo in (401, 404) else 60 if ocupado >= OCUPADO else 5)
            except Exception as e:  # noqa: BLE001 — una respuesta rara no deja al bot sordo
                log.warning("bot: %s", type(e).__name__)
                await asyncio.sleep(5)

    async def _di_ocupado(self) -> None:
        try:
            await self.call("sendMessage", json={"chat_id": self.chat, "text": "⚠ Otro programa está leyendo los mensajes de este bot, "
                                                 "así que el panel no puede contestar. Apaga el otro o usa un bot distinto."})
        except TelegramError:
            pass

    async def _uno(self, u: dict, turno) -> None:
        async with turno:
            try:
                await self._atiende(u)
            except TelegramError as e:
                if "not modified" not in str(e):  # «Actualizar» sin nada nuevo
                    log.warning("%s", e)
            except Exception as e:  # noqa: BLE001 — un mensaje raro no para el bot
                log.warning("bot, un mensaje: %s", type(e).__name__)

    async def _atiende(self, u: dict) -> None:
        pulsado = u.get("callback_query")
        m = (pulsado or {}).get("message") or u.get("message") or {}
        quien, chat = str((pulsado or m).get("from", {}).get("id", "")), m.get("chat", {})
        if pulsado:
            await self.call("answerCallbackQuery", json={"callback_query_id": pulsado["id"]})
        if not quien or not chat.get("id"):
            return
        if quien not in self.usuarios:
            if chat.get("type") == "private" and not pulsado:
                await self.call("sendMessage", json={"chat_id": chat["id"], "text": f"No estás en la lista de quienes pueden usar este bot. Tu ID es {quien}"})
            return
        if not pulsado and not m.get("text"):
            return
        persona = {"id": quien, "nombre": str((pulsado or m)["from"].get("first_name") or quien)[:40]}
        await self.call("sendChatAction", json={"chat_id": chat["id"], "action": "typing"})
        r = await self.contesta(persona, None, pulsado.get("data") or "") if pulsado else await self.contesta(persona, m["text"][:500], None)
        vista = {"url": r["foto"], "prefer_small_media": True, "show_above_text": True} if r["foto"] else {"is_disabled": True}
        cuerpo = {"chat_id": chat["id"], "text": r["texto"], "parse_mode": "HTML", "link_preview_options": vista, "reply_markup": {
            "inline_keyboard": [[{"text": b["texto"], "callback_data": b["boton"]} for b in f] for f in r["botones"]]}}
        if pulsado:
            await self.call("editMessageText", json={**cuerpo, "message_id": m["message_id"]})
        else:
            await self.call("sendMessage", json=cuerpo)
