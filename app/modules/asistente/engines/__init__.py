"""Los motores disponibles: id → clase (ver base.Engine)."""
from .agy import Agy
from .claude import Claude
from .codex import Codex
from .opencode import OpenCode

ENGINES: dict = {"claude": Claude, "agy": Agy, "opencode": OpenCode, "codex": Codex}
