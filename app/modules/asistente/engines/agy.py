"""agy, la CLI de Google Antigravity (`agy -p … --output-format stream-json`)."""
import re
import shlex

from .base import Engine, Paths, clip


class Agy(Engine):
    id, label, icon, color = "agy", "Google (Antigravity)", "◆", "#4285f4"
    bins = ("agy",)
    bin_dirs = (".local/bin", ".gemini/bin")
    efforts = ()  # el esfuerzo va en el id del modelo (gemini-4-neon-high)
    key_env = "GEMINI_API_KEY"
    key_help = "Opcional: con una clave de API de Gemini (aistudio.google.com) no hace falta iniciar sesión."
    DATA = ".gemini/antigravity-cli"
    MODES = {"read": ["--mode", "plan"], "edit": ["--mode", "accept-edits"], "all": ["--dangerously-skip-permissions"]}
    login_steps = ("Se abre la Terminal con agy en marcha.",
                   "Abre el enlace que sale, entra con tu cuenta de Google y copia el código.",
                   "Pega el código en la Terminal; cuando agy esté listo, sal con /exit (o Ctrl+C dos veces).",
                   "Vuelve aquí: se comprueba solo.")
    read_tools = False  # --mode plan no ejecuta nada
    login_site = "Google"
    login_url = re.compile(r"https://accounts\.google\.com/\S+")
    login_keys = (("Select login method", "\r"),)  # 1. Google OAuth
    install_hint = "Instala la CLI de Antigravity en el servidor (antigravity.google) y pulsa Comprobar."
    level_help = {"read": "Lee archivos, pero no ejecuta comandos ni cambia nada (agy no tiene un modo intermedio).",
                  "edit": "Además puede crear y editar archivos.",
                  "all": "Puede ejecutar cualquier comando sin preguntarte."}

    def __init__(self):
        super().__init__()
        self._tools: set = set()  # step_index de las herramientas ya anunciadas en este turno

    def args(self, text, session, model, effort, level):
        # El texto va pegado a -p: agy no admite «--» (-p se lo come como mensaje) y así un «-h» no es una opción
        a = [f"-p={text}", "--output-format", "stream-json", *self.MODES[level]]
        if model:
            a += ["--model", model]
        if session:
            a += ["--conversation", session]
        return a

    def parse(self, o: dict) -> list:
        ev = o.get("event")
        if ev == "init":
            return [{"t": "session", "id": o.get("conversation_id")}]
        if ev == "step_update":
            s = o.get("step_update") or {}
            if s.get("step_type") == "agent_response" and s.get("text_delta"):
                return [{"t": "text", "d": s["text_delta"]}]
            if s.get("step_type") == "tool":
                tid = f"s{s.get('step_index')}"
                info = s.get("tool_info") or {}
                out = []
                if tid not in self._tools:
                    self._tools.add(tid)
                    out.append({"t": "tool", "id": tid, "name": s.get("tool_name") or info.get("name"),
                                "input": info.get("parameters") or {}})
                if s.get("state") == "DONE":
                    out.append({"t": "tool_result", "id": tid, "output": clip(str(info.get("output") or "")),
                                "error": False})
                return out
            return []
        if ev == "result":
            r = o.get("result") or {}
            out = []
            denied = sorted({d.get("display_name") or d.get("action") or "?" for d in r.get("denied_actions") or []})
            if denied:
                out.append({"t": "text", "d": f"\n\n_(agy no ha podido usar: {', '.join(denied)}: "
                                              f"no lo permite el nivel de permisos de este motor.)_",
                            "note": True})  # nota del motor, no del modelo (el resumen diario la ignora)
            status = r.get("status")
            out.append({"t": "done", "cost": None, "error": None if status == "SUCCESS" else (status or "error")})
            return out
        return []

    async def models(self, run, paths: Paths) -> list:
        out = await run(f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)} models </dev/null", timeout=30)
        models = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.endswith("..."):
                continue
            mid, _, label = line.partition("\t")
            models.append({"id": mid.strip(), "label": label.strip() or mid.strip(), "efforts": []})
        return models

    def login_check(self, paths: Paths) -> str:
        return f"test -s {shlex.quote(f'{paths.home}/{self.DATA}/antigravity-oauth-token')}"

    def login_cmd(self, paths: Paths) -> str:
        return f"cd {shlex.quote(paths.cwd)} && HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)}"

    def delete_script(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        d = f"{paths.home}/{self.DATA}"
        parts = [f"{d}/conversations/{session}.db", f"{d}/conversations/{session}.db-wal",
                 f"{d}/conversations/{session}.db-shm", f"{d}/brain/{session}", f"{d}/implicit/{session}.pb"]
        return "rm -rf " + " ".join(shlex.quote(p) for p in parts)

    def resume_cmd(self, paths: Paths, session: str) -> str:
        if not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return f"HOME={shlex.quote(paths.home)} {shlex.quote(paths.bin)} --conversation {session}"
