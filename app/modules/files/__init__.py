import posixpath

from ...module import Module, field

AGENT_ROOT = "~/agentes"


def hidden(path: str) -> bool:
    """¿Tiene algún componente oculto (.ssh, .config, .env…)?"""
    return any(part.startswith(".") for part in path.split("/") if part)


def check_agent_root(spec) -> str:
    """La carpeta para agentes tiene que ser una concreta: ni /, ni ~, ni oculta (el resto se mira al usarla, en
    agent.py: que no sea la carpeta personal entera ni tenga dentro la del panel)."""
    s = str(spec or "").strip()
    norm = posixpath.normpath(s) if s else ""
    if not s or norm in ("/", "~", ".") or not (s.startswith("/") or s.startswith("~/")):
        raise ValueError("agent_root: una carpeta concreta para los agentes, p. ej. ~/agentes (ni / ni ~)")
    if ".." in s.split("/") or hidden(s.removeprefix("~")):
        raise ValueError("agent_root: sin «..» ni carpetas ocultas")
    return s


def _validate(m: dict) -> dict:
    return {**m, "agent_root": check_agent_root(m.get("agent_root"))}


MODULE = Module(
    icon="❐", title="Archivos",
    desc="Gestor de archivos del servidor: navegar, copiar y pegar, mover, renombrar, borrar, subir y descargar "
         "(carpetas como .tar) y enlaces públicos para compartir (🔗). Va por el mismo SSH que el resto: ve lo que puede ver el usuario del host.",
    order=55,
    uses=("npm",),
    validate=_validate,
    fields=[
        field("roots", "Carpetas de inicio", "list", default=["~"],
              help="Lo único que se puede ver y tocar (y lo de dentro). ~ es la carpeta personal; p. ej. ~ y /mnt, o / para "
                   "todo el disco (con los permisos del usuario del host, sin sudo)."),
        field("agent_root", "Carpeta para agentes (claves de API)", default=AGENT_ROOT,
              help="Con una clave de API, Archivos solo ve esta carpeta (se crea si no existe): deja aquí lo que un "
                   "agente tenga que compartir. Nunca / ni ~, y los agentes no ven nada oculto ni la carpeta del panel."),
    ],
)
