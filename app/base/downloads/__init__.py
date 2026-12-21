from ...module import Module
from .conexiones import CONNECTIONS

MODULE = Module(
    icon="↓", title="Descargas", desc="Las descargas de qBittorrent y, si los conectas, la cola y los estrenos de Sonarr y Radarr.",
    order=80,
    connections=CONNECTIONS,
)
