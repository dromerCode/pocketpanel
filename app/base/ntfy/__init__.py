from ...module import Module
from .conexiones import CONNECTIONS

MODULE = Module(
    icon="✉", title="ntfy", desc="Los mensajes de tus temas de ntfy.",
    order=75,
    connections=CONNECTIONS,
)
