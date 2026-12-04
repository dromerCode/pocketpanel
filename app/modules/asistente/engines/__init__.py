"""Los motores disponibles: id → clase (ver base.Engine)."""
from .agy import Agy
from .claude import Claude

ENGINES: dict = {"claude": Claude, "agy": Agy}
