"""Los motores disponibles: id → clase (ver base.Engine)."""
from .agy import Agy
from .claude import Claude
from .opencode import OpenCode

ENGINES: dict = {"claude": Claude, "agy": Agy, "opencode": OpenCode}
