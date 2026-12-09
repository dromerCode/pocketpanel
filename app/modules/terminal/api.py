import json

from fastapi import APIRouter, WebSocket

from ... import auth
from ...ssh import SSHError
from .terminal import bridge, shell_command, tmux_command


def setup(ctx) -> APIRouter:
    r = APIRouter()
    cfg = ctx.cfg
    ctx.info["terminal"] = {"tmux": cfg.enabled("asistente") and cfg.mod("asistente")["engines"]["claude"]["enabled"]}

    @r.websocket("/ws/term")
    async def ws_term(ws: WebSocket, mode: str = "shell", session: str | None = None, cols: int = 80, rows: int = 24):
        if not await auth.ws_authed(ws):
            return
        await ws.accept()
        try:
            if mode == "shell":
                cmd = shell_command()
            elif ctx.asistente and mode in ("tmux", "resume", "login"):
                name, cwd, inner = await ctx.asistente.terminal(mode, session)
                cmd = tmux_command(name, cwd, f"{inner}; exec bash -l" if mode == "login" else inner)
            else:
                raise ValueError("modo no válido")
            await bridge(ws, ctx.ssh, cmd, cols, rows)
        except (ValueError, SSHError) as e:
            await ws.send_text(json.dumps({"error": str(e)}))
            await ws.close()

    return r
