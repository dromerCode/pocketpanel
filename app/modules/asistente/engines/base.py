"""Lo común a los motores: la interfaz, las rutas en el host y la orden de shell."""
import re
import shlex
from dataclasses import dataclass, replace

from ....core import UUID_RE
from .. import LEVELS

MAX_OUTPUT = 8000


def clip(s: str) -> str:
    return s if len(s) <= MAX_OUTPUT else s[:MAX_OUTPUT] + "…"


@dataclass(frozen=True)
class Paths:
    home: str
    cwd: str
    bin: str


def for_record(paths: Paths, rec: dict | None) -> Paths:
    """Las rutas de una conversación: la carpeta y el HOME de cuando se creó (las de antes no las guardaban: las
    actuales)."""
    if not rec:
        return paths
    return replace(paths, home=rec.get("home") or paths.home, cwd=rec.get("cwd") or paths.cwd)


ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def wrap(paths: Paths, args: list, secret_names=(), env: dict | None = None) -> str:
    """La orden completa para el host. Los secretos llegan por stdin, una línea cada uno y en orden: así no salen en
    `ps`. `env` son variables que no son secretas (p. ej. la config de permisos de OpenCode). `$$` es el PID del
    shell y `exec` hace que el CLI lo herede: con él se para luego."""
    reads = "".join(f"IFS= read -r {n}; export {n}; " for n in secret_names)
    extra = ""
    for k, v in (env or {}).items():
        if not ENV_NAME.match(k):
            raise ValueError(f"variable de entorno no válida: {k}")
        extra += f"{k}={shlex.quote(v)} "
    return (f"{reads}cd {shlex.quote(paths.cwd)} && echo PID:$$ && "
            f"exec env HOME={shlex.quote(paths.home)} {extra}{shlex.join(args)} </dev/null")


def find_script(home: str, names, dirs) -> str:
    """Script de shell: imprime el HOME y, si lo encuentra, la ruta del CLI (lo que diga la shell de login o la
    interactiva —npm -g suele ir en .bashrc— y si no, los sitios de siempre)."""
    h = shlex.quote(home) if home else '"$HOME"'
    cands = []
    for n in names:
        q = shlex.quote(f"command -v {n}")
        cands += [f'"$(HOME="$H" bash -lc {q} </dev/null 2>/dev/null)"',
                  f'"$(HOME="$H" bash -ic {q} </dev/null 2>/dev/null)"']
        cands += [f'"$H"/{shlex.quote(f"{d}/{n}")}' for d in dirs]
    return (f'H={h}; echo "$H"; for p in {" ".join(cands)}; do '
            f'[ -n "$p" ] && [ -x "$p" ] && {{ echo "$p"; break; }}; done; true')


def parse_status(out: str, has_key: bool = False) -> dict:
    version, login = "", False
    for line in (out or "").splitlines():
        if line.startswith("version:"):
            version = line[len("version:"):].strip() or "?"
        elif line.strip() == "login:yes":
            login = True
    installed = bool(version)
    return {"installed": installed, "version": version if installed else "", "logged_in": installed and (login or has_key)}


class Engine:
    """Un CLI de IA. Cada motor rellena los atributos y los métodos abstractos."""
    id = ""
    label = ""
    icon = "✦"
    color = "#888888"
    bins: tuple = ()        # nombres del ejecutable
    bin_dirs: tuple = ()    # carpetas habituales, relativas al HOME (la primera es la de por defecto)
    efforts: tuple = ()     # esfuerzos que admite (vacío = no hay desplegable de esfuerzo)
    key_env: str | None = None  # variable de entorno de su clave de API, si admite una
    key_help = ""
    login_steps: tuple = ()  # para hacerlo a mano en la Terminal
    login_site = ""           # dónde se entra en el login guiado («Google», «Claude»)
    login_url = re.compile(r"https://\S+")  # el enlace que pinta el CLI al iniciar sesión
    login_keys: tuple = ()    # (texto, teclas): menús que salen antes del enlace y cómo contestarlos
    login_device = None       # regex del código que hay que escribir en la página (login por código de dispositivo)
    install_hint = ""         # cómo se instala en el servidor
    read_tools = True         # en «Solo mirar» puede ejecutar comandos que no cambian nada
    login_optional = False    # funciona sin cuenta: la ficha no pide iniciar sesión, solo ofrece conectar una
    note = ""                 # aviso que sale en su ficha de ⚙
    level_help = {"read": "Solo mirar", "edit": "Editar archivos", "all": "Todo"}

    def __init__(self):
        if not self.bins or not self.bin_dirs:
            raise TypeError(f"{type(self).__name__}: faltan bins/bin_dirs")

    # --- lanzar un turno ---
    def args(self, text: str, session: str | None, model: str, effort: str, level: str) -> list:
        raise NotImplementedError

    def build_cmd(self, text: str, session: str | None, model: str, effort: str, level: str, paths: Paths,
                  secrets: dict | None = None) -> str:
        if level not in LEVELS:
            raise ValueError("nivel de permisos no válido")
        if session is not None and not self.valid_session(session):
            raise ValueError("id de sesión no válido")
        return wrap(paths, [paths.bin, *self.args(text, session, model, effort, level)], list(secrets or {}),
                    env=self.env(level))

    def env(self, level: str) -> dict:
        """Variables (no secretas) para lanzar un turno con este nivel."""
        return {}

    def parse(self, obj: dict) -> list:
        """Una línea JSON del CLI → eventos normalizados (lo que no entiende, lista vacía)."""
        raise NotImplementedError

    def valid_session(self, s: str) -> bool:
        return bool(UUID_RE.match(s or ""))

    # --- estado, modelos, login ---
    async def models(self, run, paths: Paths) -> list:
        """[{"id", "label", "efforts": [...]}]"""
        return []

    def login_check(self, paths: Paths) -> str:
        """Orden de shell que acaba con 0 si hay sesión iniciada."""
        raise NotImplementedError

    def status_script(self, paths: Paths) -> str:
        b, h = shlex.quote(paths.bin), shlex.quote(paths.home)
        return (f'if [ -x {b} ]; then printf "version:%s\\n" "$(HOME={h} {b} --version 2>&1 | head -1)"; '
                f"if {self.login_check(paths)} >/dev/null 2>&1; then echo login:yes; else echo login:no; fi; "
                f"else echo missing; fi")

    def login_cmd(self, paths: Paths) -> str:
        raise NotImplementedError

    # --- sesiones del CLI ---
    def delete_script(self, paths: Paths, session: str) -> str:
        raise NotImplementedError

    def resume_cmd(self, paths: Paths, session: str) -> str:
        raise NotImplementedError

    def info(self) -> dict:
        """Lo que necesita la interfaz para pintarlo."""
        return {"id": self.id, "label": self.label, "icon": self.icon, "color": self.color,
                "efforts": list(self.efforts), "key": bool(self.key_env), "key_help": self.key_help,
                "login_steps": list(self.login_steps), "level_help": self.level_help,
                "login_site": self.login_site, "install_hint": self.install_hint,
                "login_optional": self.login_optional, "device_code": self.login_device is not None,
                "note": self.note}


class Resolver:
    """Dónde está cada motor en el host. Vacío en la config = autodetectar (se pregunta por SSH y se guarda; si no
    se encuentra el binario no se guarda, por si lo instalan luego). CLAUDE_HOME/CLAUDE_CWD del .env valen para todos."""

    def __init__(self, run, env_home: str = "", env_cwd: str = ""):
        self.run, self.env_home, self.env_cwd = run, env_home, env_cwd
        self._cache: dict = {}

    async def paths(self, engine: Engine, opts: dict) -> Paths:
        key = (engine.id, opts.get("home", ""), opts.get("cwd", ""), opts.get("bin", ""))
        if key in self._cache:
            return self._cache[key]
        home = opts.get("home") or self.env_home
        out = [l.strip() for l in (await self.run(find_script(home, engine.bins, engine.bin_dirs))).splitlines()]
        h = (out[0] if out and out[0] else home) or "/root"
        found = out[1] if len(out) > 1 else ""
        cwd = opts.get("cwd") or self.env_cwd or h
        b = opts.get("bin") or found or f"{h}/{engine.bin_dirs[0]}/{engine.bins[0]}"
        p = Paths(h, cwd, b)
        if opts.get("bin") or found:
            self._cache[key] = p
        return p

    def clear(self) -> None:
        self._cache.clear()
