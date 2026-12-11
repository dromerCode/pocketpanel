"""Codex, la CLI de OpenAI (`codex exec --json …`). Probado con codex-cli 0.177 contra un servidor que imita la API
de OpenAI: falta probarlo con una cuenta de verdad."""
import json
import re
import shlex

from .base import Engine, Paths, clip

KIND = {"add": "añadido", "delete": "borrado", "update": "cambiado"}


def _command(cmd: str) -> str:
    """«/bin/bash -lc 'ls'» → «ls» (Codex envuelve cada orden en la shell del usuario)."""
    try:
        t = shlex.split(cmd)
    except ValueError:
        return cmd
    if len(t) == 3 and t[1] in ("-c", "-lc") and t[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh", "dash", "fish"):
        return t[2]
    return cmd


class Codex(Engine):
    id, label, icon, color = "codex", "ChatGPT (Codex)", "◎", "#10a37f"
    bins = ("codex",)
    bin_dirs = (".local/bin", ".npm-global/bin", ".bun/bin")
    efforts = ("low", "medium", "high", "xhigh")  # cada modelo dice los suyos (models)
    key_env = "CODEX_API_KEY"
    key_help = "Opcional: con una clave de API de OpenAI (platform.openai.com) no hace falta iniciar sesión."
    SANDBOX = {"read": "read-only", "edit": "workspace-write", "all": "danger-full-access"}
    login_site = "ChatGPT"
    login_url = re.compile(r"https://auth\.openai\.com/\S+")
    login_device = re.compile(r"\b[A-Z0-9]{4,5}-[A-Z0-9]{4,6}\b")  # el código que hay que escribir en la página
    login_steps = ("Se abre la Terminal con «codex login --device-auth».",
                   "Abre el enlace que sale, entra con tu cuenta de ChatGPT y escribe allí el código que te da.",
                   "Cuando la Terminal diga que ya has entrado, vuelve aquí: se comprueba solo.")
    install_hint = ("En el servidor: npm i -g @openai/codex (o baja el binario de github.com/openai/codex/releases "
                    "a ~/.local/bin/codex).")
    note = "Probado con un servidor simulado, aún no con una cuenta real."
    level_help = {"read": "Mira archivos y ejecuta comandos, pero el sistema no le deja escribir nada ni usar la red.",
                  "edit": "Además puede crear y editar archivos dentro de su carpeta de trabajo (incluidos los "
                          "ocultos) y ejecutar comandos ahí, sin red.",
                  "all": "Puede ejecutar cualquier comando sin preguntarte, con red."}

    def __init__(self):
        super().__init__()
        self._tools: set = set()
        self._text_seen = False

    def args(self, text, session, model, effort, level):
        # Sin -C: la orden ya hace cd a la carpeta. approval_policy=never: exec no puede preguntar y rechazaría
        a = ["exec", "--json", "--skip-git-repo-check", "--sandbox", self.SANDBOX[level],
             "-c", 'approval_policy="never"']
        if model:
            a += ["-m", model]
        if effort:
            a += ["-c", f'model_reasoning_effort="{effort}"']  # NAME_RE ya impide comillas
        if session:
            a += ["resume", session]
        return [*a, "--", text]

    def _tool(self, it: dict) -> dict | None:
        t = it.get("type")
        if t == "command_execution":
            return {"name": "Bash", "input": {"command": _command(str(it.get("command") or ""))}}
        if t == "file_change":
            return {"name": "Editar", "input": {"files": [c.get("path") for c in it.get("changes") or []]}}
        if t == "mcp_tool_call":
            return {"name": f"{it.get('server')}.{it.get('tool')}", "input": it.get("arguments") or {}}
        if t == "web_search":
            return {"name": "Buscar en la web", "input": {"query": it.get("query")}}
        return None

    def _result(self, it: dict) -> tuple[str, bool]:
        t, status = it.get("type"), it.get("status")
        if t == "command_execution":
            out, code = str(it.get("aggregated_output") or ""), it.get("exit_code")
            err = status in ("failed", "declined") or (code not in (None, 0))
            return out or (f"(código {code})" if err and code is not None else ""), err
        if t == "file_change":
            lines = [f"{KIND.get(c.get('kind'), c.get('kind'))} {c.get('path')}" for c in it.get("changes") or []]
            return "\n".join(lines), status == "failed"
        if t == "mcp_tool_call":
            e = it.get("error") or {}
            if e:
                return str(e.get("message") or e), True
            return json.dumps(it.get("result") or {}, ensure_ascii=False), False
        return "", status == "failed"

    def parse(self, o: dict) -> list:
        t = o.get("type")
        if t == "thread.started":
            return [{"t": "session", "id": o.get("thread_id")}]
        if t in ("item.started", "item.completed"):
            it = o.get("item") or {}
            if it.get("type") == "agent_message":
                if t != "item.completed" or not it.get("text"):
                    return []
                d = ("\n\n" if self._text_seen else "") + it["text"]
                self._text_seen = True
                return [{"t": "text", "d": d}]
            tool = self._tool(it)
            if not tool:
                return []  # razonamiento, lista de tareas, avisos («error» de un item no acaba el turno)
            tid = it.get("id")
            out = []
            if tid not in self._tools:
                self._tools.add(tid)
                out.append({"t": "tool", "id": tid, **tool})
            if t == "item.completed":
                res, err = self._result(it)
                out.append({"t": "tool_result", "id": tid, "output": clip(res), "error": err})
            return out
        if t == "turn.completed":
            return [{"t": "done", "cost": None, "error": None}]
        if t == "turn.failed":
            e = o.get("error") or {}
            return [{"t": "done", "cost": None, "error": str(e.get("message") or "error")}]
        return []  # «error» sueltos: reintentos que Codex hace solo; si se rinde llega turn.failed

    def _base(self, paths: Paths) -> str:
        return f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)}"

    async def models(self, run, paths: Paths) -> list:
        """El catálogo que trae el propio CLI (no gasta ni hace falta sesión)."""
        out = await run(f"{self._base(paths)} debug models </dev/null 2>/dev/null", timeout=30)
        try:
            data = json.loads(out[out.index("{"):])
        except ValueError:
            return []
        models = [m for m in data.get("models") or [] if m.get("visibility", "list") == "list" and m.get("slug")]
        models.sort(key=lambda m: m.get("priority") or 0)
        return [{"id": m["slug"], "label": m.get("display_name") or m["slug"],
                 "efforts": [l.get("effort") for l in m.get("supported_reasoning_levels") or [] if l.get("effort")]}
                for m in models]

    def login_check(self, paths: Paths) -> str:
        return f"{self._base(paths)} login status"

    def login_cmd(self, paths: Paths) -> str:
        return f"cd {shlex.quote(paths.cwd)} && {self._base(paths)} login --device-auth"

    def delete_script(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"{self._base(paths)} delete --force {session}"

    def resume_cmd(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"{self._base(paths)} resume {session}"
