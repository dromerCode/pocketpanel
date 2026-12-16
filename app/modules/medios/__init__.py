import re

from ...module import Module, field

PRUEBA_RE = re.compile(r"^tt\d{7,10}(:\d{1,3}:\d{1,4})?\Z")
# Títulos de prueba: cine en dominio público y una serie con licencia Creative Commons
PRUEBAS = ["tt0063350", "tt0017136", "tt0013442", "tt0032599", "tt1748166:1:1", "tt1748166:1:2"]
RANGOS = {  # (mínimo, máximo): los enteros fuera de aquí no tienen sentido o maltratan a las instancias públicas
    "timeout": (2, 60), "cache_min": (1, 120), "fallos_max": (1, 20), "pausa_min": (1, 1440), "por_minuto": (1, 60),
    "comprobar_min": (0, 1440), "local_mem_mb": (128, 8192), "apagar_min": (1, 1440),
    "ram_reposo_mb": (1, 65536), "ram_uso_mb": (1, 65536),
}


def validate(m: dict) -> dict:
    for k, (lo, hi) in RANGOS.items():
        if not lo <= m[k] <= hi:
            raise ValueError(f"{k}: tiene que estar entre {lo} y {hi}")
    if not m["carpeta_base"].startswith("/") or ".." in m["carpeta_base"].split("/"):
        raise ValueError("carpeta_base: tiene que ser una ruta absoluta (la que ve qBittorrent)")
    h = m["carpeta_host"].strip()
    if h and (not h.startswith("/") or ".." in h.split("/")):
        raise ValueError("carpeta_host: tiene que ser una ruta absoluta del servidor, o vacía")
    for k in ("carpeta_peliculas", "carpeta_series"):
        if not m[k].strip() or "/" in m[k] or m[k].strip() in (".", ".."):
            raise ValueError(f"{k}: tiene que ser el nombre de una carpeta, sin barras")
    if any(c in m["categoria"] for c in "\\\n") or m["categoria"].startswith("/"):
        raise ValueError("categoria: nombre no válido")
    if not m["titulos_prueba"] or len(m["titulos_prueba"]) > 20:
        raise ValueError("titulos_prueba: entre 1 y 20")
    for t in m["titulos_prueba"]:
        if not isinstance(t, str) or not PRUEBA_RE.match(t):
            raise ValueError(f"titulos_prueba: «{t}» no es tt0000000 (película) ni tt0000000:1:1 (episodio)")
    for k in m["idiomas_vo"]:
        if not isinstance(k, str) or not re.match(r"^[a-z]{2}\Z", k):
            raise ValueError(f"idiomas_vo: «{k}» no es un código de dos letras (ja, ko…)")
    if any(not isinstance(g, str) or not g.strip() for g in m["grupos_solo_ingles"]):
        raise ValueError("grupos_solo_ingles: un nombre por línea")
    return m


MODULE = Module(
    icon="▷", title="Medios",
    desc="Busca películas y series en tus proveedores de streams y las manda a qBittorrent. Proveedores por URL o "
         "autoalojados, con su consumo medido.",
    order=85,
    after=("downloads",),  # usa su conexión con qBittorrent (ctx.downloads_qbit)
    validate=validate,
    fields=[
        field("carpeta_base", "Carpeta de descargas", default="/downloads", required=True,
              help="Tal como la ve qBittorrent: si va en Docker, la de dentro del contenedor"),
        field("carpeta_host", "Esa carpeta, vista desde el servidor", default="",
              help="Para mirar los vídeos al terminar. Vacío: la misma ruta (qBittorrent sin Docker)"),
        field("carpeta_peliculas", "Subcarpeta de películas", default="Películas"),
        field("carpeta_series", "Subcarpeta de series", default="Series"),
        field("categoria", "Categoría en qBittorrent", default="medios", required=True),
        field("tmdb_key", "API key de TMDB", "secret",
              help="Para saber el idioma original y elegir solo entre doblaje y VO + subs. Gratis en "
                   "themoviedb.org → Ajustes → API; vale la clave o el token de lectura"),
        field("idiomas_vo", "Idiomas que prefieres en VO + subs", "list", default=["ja", "ko", "zh", "th"],
              help="Códigos de dos letras, uno por línea. El anime va siempre en VO + subs; el resto, en doblaje"),
        field("grupos_solo_ingles", "Grupos que solo traen subtítulos en inglés", "list",
              default=["SubsPlease", "HorribleSubs", "Yameii"], help="Uno por línea. En VO + subs salen más abajo"),
        field("subtitulos", "Al terminar, comprobar si hay subtítulos en español", "bool", default=True,
              help="Y buscarlos en OpenSubtitles si hacen falta. Necesita ffprobe (paquete ffmpeg) en el servidor"),
        field("opensubtitles_key", "API key de OpenSubtitles", "secret", help="Gratis en opensubtitles.com/consumers"),
        field("opensubtitles_user", "Usuario de OpenSubtitles", "secret",
              help="Opcional: con tu cuenta se pueden bajar más al día"),
        field("opensubtitles_pass", "Contraseña de OpenSubtitles", "secret"),
        field("avisar_subs", "Avisar de los subtítulos de cada descarga", "bool", default=True),
        field("timeout", "Espera máxima por proveedor (segundos)", "int", default=8,
              help="Cada proveedor puede tener la suya"),
        field("cache_min", "Recordar los resultados (minutos)", "int", default=12),
        field("por_minuto", "Peticiones por minuto a cada proveedor", "int", default=10,
              help="Las instancias públicas no admiten uso masivo"),
        field("fallos_max", "Fallos seguidos antes de apartar un proveedor", "int", default=3),
        field("pausa_min", "Tiempo apartado (minutos)", "int", default=10),
        field("comprobar_min", "Comprobar los proveedores cada (minutos)", "int", default=15,
              help="Solo pide su manifest.json. 0 = nunca"),
        field("avisar", "Avisar cuando un proveedor cae o vuelve", "bool", default=True),
        field("local_mem_mb", "Memoria máxima de cada contenedor (MB)", "int", default=512),
        field("apagar_min", "Bajo demanda: apagar tras (minutos sin uso)", "int", default=10),
        field("ram_reposo_mb", "Presupuesto de RAM en reposo (MB)", "int", default=50),
        field("ram_uso_mb", "Presupuesto de RAM en uso (MB)", "int", default=300),
        field("titulos_prueba", "Títulos para probar y medir", "list", default=PRUEBAS,
              help="Identificadores de IMDb, uno por línea: tt0063350 (película) o tt1748166:1:1 (episodio)"),
    ],
)
