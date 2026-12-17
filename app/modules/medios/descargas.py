"""Mandar una opción a qBittorrent, con las carpetas como las espera Jellyfin. La conexión es la del panel (Descargas)."""
import posixpath
import re
import secrets
import time

from ...base.downloads.downloads import DownloadsError, make_magnet

SIN_QBIT = "qBittorrent está sin conectar: hazlo en ⚙ → Ajustes generales → Conexiones"
TTL = 2 * 3600     # lo que vale una opción enseñada (el bot puede tardar en pulsar el botón)
MAX_OPCIONES = 3000


def limpio(nombre: str) -> str:
    """Un nombre de carpeta válido en cualquier sistema de ficheros, sin nada que salga de la carpeta."""
    n = re.sub(r"\s*:\s*", " - ", nombre)
    n = re.sub(r'[\\/*?"<>|\x00-\x1f\x7f]', " ", n)
    n = " ".join(n.split()).strip(". ")
    while len(n.encode()) > 180:
        n = n[:-1]
    return n.strip(". ") or "Sin título"


def carpeta(opts: dict, t: dict, temporada: int | None = None) -> str:
    """Películas/Título (Año) · Series/Título/Season 01. Sin temporada (un pack de varias), la de la serie."""
    if t["tipo"] == "movie":
        nombre = limpio(f"{t['titulo']} ({t['anio']})" if t.get("anio") else t["titulo"])
        return posixpath.join(opts["carpeta_base"], opts["carpeta_peliculas"].strip(), nombre)
    base = posixpath.join(opts["carpeta_base"], opts["carpeta_series"].strip(), limpio(t["titulo"]))
    return base if temporada is None else posixpath.join(base, f"Season {temporada:02d}")


class Opciones:
    """Lo último que se ha enseñado, con un código corto por opción. Para descargar se manda el código, no un hash ni
    una ruta: así ni el bot ni nadie con su clave puede añadir algo que no haya salido de una búsqueda."""
    def __init__(self, clock=time.time):
        self.clock = clock
        self._d: dict[str, tuple[float, dict]] = {}

    def guardar(self, opcion: dict, titulo: dict, temporada: int | None, episodio: int | None,
                perfil: dict | None = None) -> str:
        cod = secrets.token_hex(6)
        if len(self._d) >= MAX_OPCIONES:
            for k in list(self._d)[:MAX_OPCIONES // 3]:  # las más antiguas
                del self._d[k]
        self._d[cod] = (self.clock(), {"opcion": opcion, "titulo": titulo, "temporada": temporada, "episodio": episodio,
                                         "perfil": perfil})
        return cod

    def get(self, cod) -> dict | None:
        x = self._d.get(cod) if isinstance(cod, str) else None
        return x[1] if x and self.clock() - x[0] < TTL else None


async def anadir(qbit, opts: dict, x: dict, parar: bool = False) -> dict:
    """Añade una opción guardada. DownloadsError si qBittorrent no la acepta."""
    o, t = x["opcion"], x["titulo"]
    ruta = carpeta(opts, t, None if o["pack"] == "varias" else x["temporada"])
    await qbit.add_magnet(make_magnet(o["hash"], o["nombre"], o["trackers"]), opts["categoria"], ruta, **({"parar": True} if parar else {}))
    return {"ok": True, "nombre": o["nombre"], "carpeta": ruta}


__all__ = ["DownloadsError", "Opciones", "SIN_QBIT", "anadir", "carpeta", "limpio"]
