"""OpenCode (`opencode run --standalone --format json …`). Sus permisos no van por flags: el panel le inyecta la
config en OPENCODE_CONFIG_CONTENT (se aplica a todos sus agentes, y lo que se deniega desaparece del modelo)."""
import json
import re
import shlex

from .base import Engine, Paths, clip

_READ = {"*": "deny",  # lo primero: las reglas de detrás ganan
         "read": {"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"},
         "glob": "allow", "grep": "allow", "list": "allow", "todowrite": "allow",  # sin webfetch: podría sacar datos
         "external_directory": "allow"}  # sin esto no lee fuera de su carpeta


class OpenCode(Engine):
    id, label, icon, color = "opencode", "OpenCode", "⌬", "#3fb950"
    bins = ("opencode",)
    bin_dirs = (".opencode/bin", ".local/bin", ".npm-global/bin")
    efforts = ()  # las variantes (#high…) dependen del modelo y no hay forma de listarlas
    login_optional = True  # los modelos gratis de OpenCode y los locales van sin cuenta
    read_tools = False  # en «Solo mirar» no tiene shell
    READ = _READ
    # OpenCode compara la ruta relativa a su carpeta: lo de fuera empieza por «../» (o es absoluta). Escribir fuera
    # (~/.bashrc…) sería ejecutar comandos por la puerta de atrás; por lo mismo, nada oculto (.bashrc, .config/…),
    # que la carpeta puede ser el HOME. Probado con OpenCode 2.3.2.
    EDIT = {**_READ, "edit": {"*": "allow", "../*": "deny", "/*": "deny", ".*": "deny", "*/.*": "deny"}}
    SESSION_RE = re.compile(r"^ses_[A-Za-z0-9]{20,40}$")
    login_steps = ("Hace falta solo para usar tu cuenta de un proveedor (OpenAI, Anthropic, OpenRouter…): los "
                   "modelos gratis de OpenCode y los de Ollama van sin cuenta.",
                   "Se abre la Terminal con «opencode auth login»: elige el proveedor y pega tu clave o sigue el enlace.",
                   "Vuelve aquí y pulsa ↻ en la lista de modelos.")
    # El instalador aún pone la 1.x (sin --standalone): hay que pasarla a la 2
    install_hint = ("En el servidor: curl -fsSL https://opencode.ai/install | bash && "
                    "~/.opencode/bin/opencode upgrade --major")
    level_help = {"read": "Lee archivos, pero no ejecuta comandos ni cambia nada.",
                  "edit": "Además puede crear y editar archivos dentro de su carpeta de trabajo, salvo los ocultos (sin ejecutar comandos).",
                  "all": "Puede ejecutar cualquier comando sin preguntarte."}

    def __init__(self):
        super().__init__()
        self._session_sent = False
        self._text_seen = False
        self._cost = 0.0

    def valid_session(self, s: str) -> bool:
        return bool(self.SESSION_RE.match(s or ""))

    def env(self, level: str) -> dict:
        perm = {"read": self.READ, "edit": self.EDIT}.get(level)
        if not perm:
            return {}
        # También en el agente: sus permisos van detrás de los globales y, si no, una config del usuario los ganaría
        return {"OPENCODE_CONFIG_CONTENT": json.dumps({"permission": perm, "agent": {"build": {"permission": perm}}})}

    def args(self, text, session, model, effort, level):
        a = ["run", "--standalone", "--format", "json", "--agent", "build"]
        if level == "all":
            a.append("--auto")
        if model:
            a += ["-m", model]
        if session:
            a += ["--session", session]
        return [*a, "--", text]

    def parse(self, o: dict) -> list:
        out = []
        sid = o.get("sessionID")
        if not self._session_sent and isinstance(sid, str) and self.valid_session(sid):
            self._session_sent = True
            out.append({"t": "session", "id": sid})
        t, p = o.get("type"), o.get("part") or {}
        if t == "text" and p.get("text"):
            out.append({"t": "text", "d": ("\n\n" if self._text_seen else "") + p["text"]})
            self._text_seen = True
        elif t == "tool_use":
            s = p.get("state") or {}
            if s.get("status") in ("completed", "error"):
                tid = p.get("id") or p.get("callID")
                err = s.get("status") == "error"
                out += [{"t": "tool", "id": tid, "name": p.get("tool"), "input": s.get("input") or {}},
                        {"t": "tool_result", "id": tid, "output": clip(str((s.get("error") if err else s.get("output")) or "")),
                         "error": err}]
        elif t == "step_finish":
            self._cost += float(p.get("cost") or 0)
            if p.get("reason") not in ("tool-calls", "tool_calls"):
                out.append({"t": "done", "cost": self._cost or None, "error": None})
        elif t == "error":
            e = o.get("error") or {}
            out.append({"t": "done", "cost": None, "error": str(e.get("message") or e.get("type") or "error")})
        return out

    def _base(self, paths: Paths) -> str:
        return f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)}"

    async def models(self, run, paths: Paths) -> list:
        out = await run(f"cd {shlex.quote(paths.cwd)} && {self._base(paths)} models --standalone </dev/null", timeout=60)
        ids = [l.strip() for l in out.splitlines() if re.match(r"^[A-Za-z0-9._-]+/\S+$", l.strip())]
        return [{"id": m, "label": m, "efforts": []} for m in ids]

    def login_check(self, paths: Paths) -> str:
        return "true"  # sin cuenta también funciona (login_optional)

    def login_cmd(self, paths: Paths) -> str:
        return f"cd {shlex.quote(paths.cwd)} && {self._base(paths)} auth login"

    def delete_script(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"cd {shlex.quote(paths.cwd)} && {self._base(paths)} session delete --standalone {session}"

    def resume_cmd(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"{self._base(paths)} --session {session}"
