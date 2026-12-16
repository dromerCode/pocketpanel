import re

from ...module import Module, field

PRUEBA_RE = re.compile(r"^tt\d{7,10}(:\d{1,3}:\d{1,4})?\Z")
# Títulos de prueba: cine en dominio público y una serie con licencia Creative Commons
PRUEBAS = {"tt0063350": "La noche de los muertos vivientes (1968)", "tt0017136": "Metrópolis (1927)",
           "tt0013442": "Nosferatu (1922)", "tt0032599": "Luna nueva (1940)",
           "tt1748166:1:1": "Pioneer One 1x01", "tt1748166:1:2": "Pioneer One 1x02"}
NOMBRES = {"es": "español", "lat": "español latino", "ja": "japonés", "ko": "coreano", "zh": "chino", "th": "tailandés",
           "en": "inglés",
           "fr": "francés", "de": "alemán", "it": "italiano", "pt": "portugués", "ru": "ruso", "hi": "hindi",
           "sv": "sueco", "da": "danés", "no": "noruego", "fi": "finés", "nl": "neerlandés", "pl": "polaco",
           "tr": "turco", "vi": "vietnamita", "id": "indonesio", "ar": "árabe", "he": "hebreo"}
RANGOS = {  # (mínimo, máximo): los enteros fuera de aquí no tienen sentido o maltratan a las instancias públicas
    "timeout": (2, 60), "cache_min": (1, 120), "fallos_max": (1, 20), "pausa_min": (1, 1440), "por_minuto": (1, 60),
    "comprobar_min": (0, 1440), "local_mem_mb": (128, 8192), "apagar_min": (1, 1440),
    "ram_reposo_mb": (1, 65536), "ram_uso_mb": (1, 65536),
}


def lista(*valores, u: str = "") -> list:
    """Las opciones de un desplegable: [[8, "8 s"], …]."""
    return [[v, f"{v} {u}".strip()] for v in valores]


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
    if not m["idiomas"]:
        raise ValueError("idiomas: marca al menos uno")
    for k in m["idiomas"]:
        if not isinstance(k, str) or k not in NOMBRES:
            raise ValueError(f"idiomas: «{k}» no es de los conocidos ({', '.join(NOMBRES)})")
    return m


MODULE = Module(
    icon="▷", title="Indexador",
    desc="Busca películas y series, en los idiomas que elijas, y las manda a qBittorrent con sus subtítulos.",
    order=85,
    after=("downloads",),  # usa su conexión con qBittorrent (ctx.downloads_qbit)
    validate=validate,
    fields=[
        field("carpeta_base", "Carpeta de descargas", default="/downloads", required=True, group="Carpetas",
              help="Tal como la ve qBittorrent: si va en Docker, la de dentro del contenedor"),
        field("carpeta_host", "Esa carpeta, vista desde el servidor", default="", group="Carpetas",
              help="Para mirar los vídeos al terminar. Vacío: la misma ruta (qBittorrent sin Docker)"),
        field("carpeta_peliculas", "Subcarpeta de películas", default="Películas", group="Carpetas"),
        field("carpeta_series", "Subcarpeta de series", default="Series", group="Carpetas"),
        field("idiomas", "Idiomas que te interesan", "list", default=["es", "lat", "ja"], group="Idiomas",
              options=[["es", "español (castellano)"], ["lat", "español (latino)"],
                       *([k, v] for k, v in NOMBRES.items() if k not in ("es", "lat"))],
              help="Solo salen las descargas que se oyen en uno de estos. Lo rodado en uno que no sea español (el anime, "
                   "en japonés) sale primero en su idioma, con subtítulos en español"),
        field("subtitulos", "Al terminar, comprobar si hay subtítulos en español", "bool", default=True,
              group="Idiomas",
              help="Y añadirlos si hacen falta. Necesita ffprobe (paquete ffmpeg) en el servidor"),
        field("avisar_subs", "Avisar de los subtítulos de cada descarga", "bool", default=True, group="Avisos"),
        field("avisar", "Avisar cuando un proveedor cae o vuelve", "bool", default=True, group="Avisos"),
        field("categoria", "Categoría en qBittorrent", default="medios", required=True, group="Avanzado"),
        field("timeout", "Espera máxima por proveedor", "int", default=8, group="Avanzado", options=lista(5, 8, 12, 20, 30, u="s"),
              help="Cada proveedor puede tener la suya"),
        field("cache_min", "Recordar los resultados", "int", default=12, group="Avanzado", options=lista(5, 12, 30, 60, 120, u="min")),
        field("por_minuto", "Peticiones por minuto a cada proveedor", "int", default=10, group="Avanzado",
              options=lista(5, 10, 20, 30), help="Las instancias públicas no admiten uso masivo"),
        field("fallos_max", "Fallos seguidos antes de apartar un proveedor", "int", default=3, group="Avanzado",
              options=lista(2, 3, 5, 10)),
        field("pausa_min", "Tiempo apartado", "int", default=10, group="Avanzado", options=lista(5, 10, 30, 60, u="min")),
        field("comprobar_min", "Comprobar los proveedores cada", "int", default=15, group="Avanzado",
              options=[[0, "nunca"], *lista(5, 15, 30, 60, u="min")], help="Solo pide su manifest.json"),
        field("local_mem_mb", "Memoria máxima de cada contenedor", "int", default=512, group="Avanzado",
              options=lista(256, 512, 1024, 2048, u="MB")),
        field("apagar_min", "Bajo demanda: apagar sin uso tras", "int", default=10, group="Avanzado",
              options=lista(5, 10, 30, 60, u="min")),
        field("ram_reposo_mb", "Presupuesto de RAM en reposo", "int", default=50, group="Avanzado",
              options=lista(50, 100, 200, 500, u="MB")),
        field("ram_uso_mb", "Presupuesto de RAM en uso", "int", default=300, group="Avanzado",
              options=lista(300, 500, 1000, 2000, u="MB")),
        field("titulos_prueba", "Títulos para probar y medir", "list", default=list(PRUEBAS), group="Avanzado",
              options=[[k, v] for k, v in PRUEBAS.items()]),
    ],
)
