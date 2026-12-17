"""Mandar una opción a qBittorrent, con las carpetas como las espera Jellyfin. La conexión es la del panel (Descargas)."""
import json
import os
import posixpath
import re
import secrets
import time
from pathlib import Path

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


def subcarpetas(opts: dict, tipo: str) -> list[str]:
    """[la normal, la de anime (vacía: no se separa)]."""
    return [opts[k].strip() for k in (("carpeta_peliculas", "carpeta_anime_pelis") if tipo == "movie" else ("carpeta_series", "carpeta_anime"))]


def carpeta(opts: dict, t: dict, temporada: int | None = None, anime: bool = False) -> str:
    """Películas/Título (Año) · Series/Título/Season 01, o las de anime. Sin temporada (un pack de varias), la de la serie."""
    normal, suya = subcarpetas(opts, t["tipo"])
    raiz = posixpath.join(opts["carpeta_base"], anime and suya or normal)
    if t["tipo"] == "movie":
        nombre = limpio(f"{t['titulo']} ({t['anio']})" if t.get("anio") else t["titulo"])
        return posixpath.join(raiz, nombre)
    base = posixpath.join(raiz, limpio(t["titulo"]))
    return base if temporada is None else posixpath.join(base, f"Season {temporada:02d}")


def parece_anime(t: dict, info: dict | None) -> bool | None:
    """Por las etiquetas: animación japonesa. None: es animación y no está claro de dónde."""
    if info and info["anime"]:
        return True
    return None if "Animation" in (t.get("generos") or []) and (not info or "Japan" in str(t.get("pais") or "")) else False


class Carpetas:
    """Los títulos a los que se les ha elegido la carpeta a mano (data/medios/carpetas.json): {id: si va con el anime}."""
    def __init__(self, data_dir: str):
        self.path = Path(data_dir) / "medios" / "carpetas.json"
        try:
            self.d = {k: v for k, v in json.loads(self.path.read_text()).items() if isinstance(v, bool)}
        except (OSError, ValueError, AttributeError):
            self.d = {}

    def poner(self, iid: str, anime: bool) -> None:
        self.d[iid] = anime
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d))
        os.replace(tmp, self.path)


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
    ruta = carpeta(opts, t, None if o["pack"] == "varias" else x["temporada"], bool(x.get("anime")))
    await qbit.add_magnet(make_magnet(o["hash"], o["nombre"], o["trackers"]), opts["categoria"], ruta, **({"parar": True} if parar else {}))
    return {"ok": True, "nombre": o["nombre"], "carpeta": ruta}


__all__ = ["Carpetas", "DownloadsError", "Opciones", "SIN_QBIT", "anadir", "carpeta", "limpio", "parece_anime", "subcarpetas"]
