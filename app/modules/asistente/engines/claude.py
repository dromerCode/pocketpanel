"""Claude Code (`claude -p … --output-format stream-json`)."""
import re
import shlex

from .base import Engine, Paths, clip


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for b in content or []:
        if b.get("type") == "text":
            parts.append(b.get("text", ""))
        elif b.get("type") == "image":
            parts.append("[imagen]")
    return "\n".join(parts)


def _blocks(content) -> list:
    out = []
    if isinstance(content, str):
        return out
    for b in content or []:
        t = b.get("type")
        if t == "tool_use":
            out.append({"t": "tool", "id": b.get("id"), "name": b.get("name"), "input": b.get("input")})
        elif t == "tool_result":
            out.append({"t": "tool_result", "id": b.get("tool_use_id"),
                        "output": clip(_result_text(b.get("content"))), "error": bool(b.get("is_error"))})
    return out


class Claude(Engine):
    id, label, icon, color = "claude", "Claude Code", "✳", "#d97757"
    bins = ("claude",)
    bin_dirs = (".local/bin", ".npm-global/bin", ".claude/local")
    efforts = ("low", "medium", "high", "xhigh", "max")
    MODELS = [{"id": "opus", "label": "Opus"}, {"id": "sonnet", "label": "Sonnet"}, {"id": "haiku", "label": "Haiku"}]
    PERMS = {"read": "plan", "edit": "acceptEdits", "all": "bypassPermissions"}
    login_steps = ("Se abre la Terminal con el inicio de sesión de Claude.",
                   "Abre el enlace que sale, entra con tu cuenta de Claude y copia el código.",
                   "Pega el código en la Terminal y pulsa Intro.",
                   "Vuelve aquí: se comprueba solo.")
    login_site = "Claude"
    login_url = re.compile(r"https://(?:claude\.com|claude\.ai|platform\.claude\.com|console\.anthropic\.com)/\S+")
    install_hint = "En el servidor: curl -fsSL https://claude.ai/install.sh | bash"
    level_help = {"read": "Mira archivos y ejecuta comandos que no cambian nada (modo plan).",
                  "edit": "Además puede crear y editar archivos.",
                  "all": "Puede ejecutar cualquier comando sin preguntarte."}

    def args(self, text, session, model, effort, level):
        a = ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
             "--permission-mode", self.PERMS[level]]
        if model:
            a += ["--model", model]
        if effort:
            a += ["--effort", effort]
        if session:
            a += ["--resume", session]
        return [*a, "--", text]  # tras «--»: un mensaje que empiece por «-» no se toma por una opción

    def parse(self, o: dict) -> list:
        if o.get("parent_tool_use_id"):
            return []  # lo de los subagentes no sale en el chat
        t = o.get("type")
        if t == "system" and o.get("subtype") == "init":
            return [{"t": "session", "id": o.get("session_id")}]
        if t == "stream_event":
            e = o.get("event") or {}
            d = e.get("delta") or {}
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                return [{"t": "text", "d": d.get("text", "")}]
            return []
        if t in ("assistant", "user"):  # el texto ya llegó por deltas
            return _blocks((o.get("message") or {}).get("content"))
        if t == "result":
            err = (o.get("result") or o.get("subtype") or "error") if o.get("is_error") else None
            return [{"t": "done", "cost": o.get("total_cost_usd"), "error": err}]
        return []

    async def models(self, run, paths):
        return [{**m, "efforts": list(self.efforts)} for m in self.MODELS]

    def login_check(self, paths: Paths) -> str:
        return (f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)} auth status 2>/dev/null "
                f"| grep -q '\"loggedIn\": *true'")

    def login_cmd(self, paths: Paths) -> str:
        return f"cd {shlex.quote(paths.cwd)} && HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)} auth login"

    def _session_file(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        # Claude Code guarda las sesiones en projects/<carpeta con lo que no es letra o número → ->
        return f"{paths.home}/.claude/projects/{re.sub(r'[^A-Za-z0-9]', '-', paths.cwd)}/{session}.jsonl"

    def delete_script(self, paths: Paths, session: str) -> str:
        return f"rm -f {shlex.quote(self._session_file(paths, session))}"

    def resume_cmd(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)} --resume {session}"
