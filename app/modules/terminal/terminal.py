import asyncio
import contextlib
import json
import logging
import re
import shlex

from fastapi import WebSocket, WebSocketDisconnect

log = logging.getLogger(__name__)


# Sin esto, tmux y Claude pintan los acentos como "_" (la sesión SSH no trae locale)
UTF8 = "export LANG=C.UTF-8 LC_ALL=C.UTF-8; "


TMUX_NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def shell_command() -> str:
    return f"{UTF8}bash -l"


def tmux_command(name: str, cwd: str, inner: str) -> str:
    """`inner` en una sesión de tmux con nombre (si ya existe, se engancha a ella)."""
    if not TMUX_NAME.match(name):
        raise ValueError("nombre de sesión no válido")
    return f"{UTF8}tmux -u new-session -A -s {name} -c {shlex.quote(cwd)} {shlex.quote(inner)}"


async def bridge(ws: WebSocket, ssh, cmd: str, cols: int, rows: int) -> None:
    """Binario del cliente → stdin; texto del cliente = control JSON; salida de la PTY → binario."""
    proc = await ssh.process(cmd, term_type="xterm-256color", term_size=(cols, rows), encoding=None)

    async def pump_out():
        try:
            while data := await proc.stdout.read(65536):
                await ws.send_bytes(data)
        except (WebSocketDisconnect, RuntimeError):
            return  # el navegador ya se fue: no hay a quién avisar
        except Exception as e:  # noqa: BLE001 — la conexión SSH se cayó: se avisa cerrando
            log.info("terminal: %s", e)
        # La shell terminó (exit): el navegador lo ve como sesión cerrada. Si a quien se ha cancelado es a esta tarea
        # (el navegador se fue), no se llega aquí y no queda «Task exception was never retrieved» en el registro.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await ws.close()

    out = asyncio.create_task(pump_out())
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                proc.stdin.write(msg["bytes"])
            elif msg.get("text"):
                try:
                    ctl = json.loads(msg["text"])
                    c, r = ctl["resize"]
                    proc.change_terminal_size(int(c), int(r))
                except (ValueError, KeyError, TypeError):
                    pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        proc.close()
        out.cancel()
