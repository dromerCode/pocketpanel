"""Los motores disponibles: id → clase (ver base.Engine)."""
from .claude import Claude

ENGINES: dict = {"claude": Claude}
