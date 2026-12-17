#!/usr/bin/env python3
"""Bot de Telegram para el Indexador de pocketpanel. Solo lleva y trae: reenvía lo que se escribe o el botón que se pulsa a
POST /api/medios/bot y pinta lo que conteste. Sin dependencias. Cómo ponerlo en marcha: README.md, al lado."""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
PANEL = os.environ.get("PANEL_URL", "http://127.0.0.1:9300").strip().rstrip("/")
CLAVE = os.environ.get("PANEL_KEY", "").strip()
USUARIOS = {x for x in os.environ.get("TELEGRAM_USUARIOS", "").replace(",", " ").split()}


def di(texto: str) -> None:
    print(texto, flush=True)


def pide(url: str, datos: dict, cabeceras: dict, timeout: float) -> tuple[int, dict]:
    """(código HTTP, JSON). Los errores no llevan nunca la URL: la de Telegram tiene el token dentro."""
    req = urllib.request.Request(url, json.dumps(datos).encode(), {"Content-Type": "application/json", **cabeceras})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, {}
    except (OSError, ValueError) as e:
        return 0, {"description": type(e).__name__, "detail": type(e).__name__}


def telegram(metodo: str, timeout: float = 20, **datos) -> tuple[int, dict]:
    if metodo == "getUpdates":
        datos["timeout"] = 50  # la espera larga, en el servidor de Telegram
    codigo, r = pide(f"https://api.telegram.org/bot{TOKEN}/{metodo}", datos, {}, timeout)
    if codigo != 200 and "not modified" not in str(r.get("description")):
        di(f"Telegram, {metodo}: {codigo} {r.get('description', '')}")
    return codigo, r


def panel(datos: dict) -> dict:
    codigo, r = pide(f"{PANEL}/api/medios/bot", datos, {"Authorization": f"Bearer {CLAVE}"}, 120)
    if codigo == 200 and "texto" in r:
        return r
    di(f"Panel: {codigo} {r.get('detail', '')}")
    return {"texto": "⚠ La clave del panel no vale." if codigo in (401, 403) else "⚠ El panel no contesta. Prueba en un rato."}


def pinta(r: dict) -> dict:
    vista = {"url": r["foto"], "prefer_small_media": True, "show_above_text": True} if r.get("foto") else {"is_disabled": True}
    return {"text": r["texto"], "parse_mode": "HTML", "link_preview_options": vista,
            "reply_markup": {"inline_keyboard": [[{"text": b["texto"], "callback_data": b["boton"]} for b in f] for f in r.get("botones") or []]}}


def atiende(u: dict) -> None:
    pulsado = u.get("callback_query")
    m = (pulsado or {}).get("message") or u.get("message") or {}
    quien, chat = str((pulsado or m).get("from", {}).get("id", "")), m.get("chat", {}).get("id")
    if pulsado:
        telegram("answerCallbackQuery", callback_query_id=pulsado["id"])
    if not chat or not quien:
        return
    if quien not in USUARIOS:
        if m.get("chat", {}).get("type") == "private" and not pulsado:
            telegram("sendMessage", chat_id=chat, text=f"No estás en la lista de quienes pueden usar este bot. Tu ID es {quien}")
        return
    if not pulsado and not m.get("text"):
        return
    telegram("sendChatAction", chat_id=chat, action="typing")
    if pulsado:
        telegram("editMessageText", chat_id=chat, message_id=m["message_id"], **pinta(panel({"boton": pulsado.get("data", "")})))
    else:
        telegram("sendMessage", chat_id=chat, **pinta(panel({"texto": m["text"][:500]})))


def seguro(u: dict) -> None:
    try:
        atiende(u)
    except Exception as e:  # noqa: BLE001 — un mensaje raro no para el bot
        di(f"Error con un mensaje: {type(e).__name__}")


def main() -> None:
    if not TOKEN or not CLAVE:
        sys.exit("Faltan TELEGRAM_TOKEN o PANEL_KEY")
    telegram("setMyCommands", commands=[{"command": "descargas", "description": "Cómo van las descargas"},
                                        {"command": "ayuda", "description": "Qué se puede hacer"}])
    di(f"En marcha, para {len(USUARIOS)} usuarios")
    desde = 0
    with ThreadPoolExecutor(4) as hilos:  # una búsqueda lenta no hace esperar a los demás
        while True:
            codigo, r = telegram("getUpdates", timeout=70, offset=desde, allowed_updates=["message", "callback_query"])
            if codigo != 200:
                time.sleep(60 if codigo in (401, 404, 409) else 5)
                continue
            for u in r.get("result", []):
                desde = u["update_id"] + 1
                hilos.submit(seguro, u)


if __name__ == "__main__":
    main()
