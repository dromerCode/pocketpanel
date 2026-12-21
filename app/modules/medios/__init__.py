import re

from ...module import Module, field
from .conexiones import CONNECTIONS

PRUEBA_RE = re.compile(r"^tt\d{7,10}(:\d{1,3}:\d{1,4})?\Z")
PRUEBA = "tt0063350"  # con qué se prueba un proveedor: «La noche de los muertos vivientes», de dominio público
NOMBRES = {"es": "español", "lat": "español latino", "ja": "japonés", "ko": "coreano", "zh": "chino", "th": "tailandés",
           "en": "inglés",
           "fr": "francés", "de": "alemán", "it": "italiano", "pt": "portugués", "ru": "ruso", "hi": "hindi",
           "sv": "sueco", "da": "danés", "no": "noruego", "fi": "finés", "nl": "neerlandés", "pl": "polaco",
           "tr": "turco", "vi": "vietnamita", "id": "indonesio", "ar": "árabe", "he": "hebreo"}
RANGOS = {  # (mínimo, máximo): los enteros fuera de aquí no tienen sentido o maltratan a las instancias públicas
    "timeout": (2, 60), "cache_min": (1, 120), "fallos_max": (1, 20), "pausa_min": (1, 1440), "por_minuto": (1, 60),
    "comprobar_min": (0, 1440),
}


def lista(*valores, u: str = "") -> list:
    """Las opciones de un desplegable: [[8, "8 s"], …]."""
    return [[v, f"{v} {u}".strip()] for v in valores]


def validate(m: dict) -> dict:
    if m["libre_min"] < 0:
        raise ValueError("libre_min: no puede ser negativo")
    if m["calidad_pref"] not in (720, 1080, 2160):
        raise ValueError("calidad_pref: tiene que ser 720, 1080 o 2160")
    for k in ("gb_capitulo", "gb_pelicula"):
        if m[k] < 0:
            raise ValueError(f"{k}: no puede ser negativo")
    for k, (lo, hi) in RANGOS.items():
        if not lo <= m[k] <= hi:
            raise ValueError(f"{k}: tiene que estar entre {lo} y {hi}")
    if not m["carpeta_base"].startswith("/") or ".." in m["carpeta_base"].split("/"):
        raise ValueError("carpeta_base: tiene que ser una ruta absoluta (la que ve qBittorrent)")
    h = m["carpeta_host"].strip()
    if h and (not h.startswith("/") or ".." in h.split("/")):
        raise ValueError("carpeta_host: tiene que ser una ruta absoluta del servidor, o vacía")
    if m["jellyfin_db"].strip() and (not m["jellyfin_db"].strip().startswith("/") or "?" in m["jellyfin_db"]):
        raise ValueError("jellyfin_db: tiene que ser una ruta absoluta del servidor, o vacía")
    for k in ("carpeta_peliculas", "carpeta_series"):
        if not m[k].strip() or "/" in m[k] or m[k].strip() in (".", ".."):
            raise ValueError(f"{k}: tiene que ser el nombre de una carpeta, sin barras")
    for k in ("carpeta_anime", "carpeta_anime_pelis"):
        if "/" in m[k] or m[k].strip() in (".", ".."):
            raise ValueError(f"{k}: tiene que ser el nombre de una carpeta, sin barras, o vacía")
    if p := m["plantilla"].strip():
        from .nombres import nombre
        from .parsers import episodios_de
        if "/" in p or "{serie}" not in p or (episodios_de(nombre(p, "Serie", 3, 7)) or ())[:2] != (3, 7):
            raise ValueError("plantilla: tiene que llevar {serie}, {temporada} y {episodio}, de forma que se entienda cuál es: «{serie} S{temporada}E{episodio}»")
    if m["calidad_max"] not in (0, 720, 1080, 2160):
        raise ValueError("calidad_max: tiene que ser 720, 1080, 2160 o 0 (sin límite)")
    if any(c in m["categoria"] for c in "\\\n") or m["categoria"].startswith("/"):
        raise ValueError("categoria: nombre no válido")
    if not re.match(r"[\d\s,]*\Z", m["telegram_usuarios"]):
        raise ValueError("telegram_usuarios: son números, separados por comas")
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
    connections=CONNECTIONS,
    uses=("qbittorrent", "telegram"),
    after=("downloads",),  # usa su conexión con qBittorrent (ctx.downloads_qbit)
    validate=validate,
    fields=[
        field("carpeta_base", "Carpeta de descargas", default="/downloads", required=True, group="Carpetas",
              help="Tal como la ve qBittorrent: si va en Docker, la de dentro del contenedor"),
        field("carpeta_host", "Esa carpeta, vista desde el servidor", default="", group="Carpetas",
              help="Para mirar los vídeos al terminar. Vacío: la misma ruta (qBittorrent sin Docker)"),
        field("carpeta_peliculas", "Subcarpeta de películas", default="Películas", group="Carpetas"),
        field("carpeta_series", "Subcarpeta de series", default="Series", group="Carpetas"),
        field("carpeta_anime", "Subcarpeta de las series de anime", default="", group="Carpetas",
              help="Se sabe por sus etiquetas (animación japonesa); si no están claras, se pregunta. Vacío: con las demás series"),
        field("carpeta_anime_pelis", "Subcarpeta de las películas de anime", default="", group="Carpetas",
              help="Vacío: con las demás películas"),
        field("plantilla", "Nombre de cada episodio al terminar", default="{serie} S{temporada}E{episodio}", group="Carpetas",
              help="El archivo se cambia en qBittorrent y se sigue compartiendo. Vacío: se queda como venga"),
        field("libre_min", "No descargar nada solo si quedan menos de", "int", default=20, group="Carpetas",
              options=[*lista(10, 20, 50, 100, 200, u="GB"), [0, "no mirarlo"]],
              help="Espacio libre en el disco. Para las series que sigues y las temporadas enteras: lo que elijas a mano se baja igual"),
        field("jellyfin_db", "Base de datos de Jellyfin", group="Carpetas",
              help="Opcional: la ruta de jellyfin.db en el servidor, para marcar lo que ya tienes aunque se llame de otra "
                   "forma. Solo se lee (necesita sqlite3)"),
        field("idiomas", "Idiomas que te interesan", "list", default=["es", "lat", "ja"], group="Idiomas",
              options=[["es", "español (castellano)"], ["lat", "español (latino)"],
                       *([k, v] for k, v in NOMBRES.items() if k not in ("es", "lat"))],
              help="Solo salen las descargas que se oyen en uno de estos. Lo rodado en uno que no sea español (el anime, "
                   "en japonés) sale primero en su idioma, con subtítulos en español"),
        field("calidad_pref", "Calidad que prefieres", "int", default=1080, group="Preferencias",
              options=[[720, "720p"], [1080, "1080p (Full HD)"], [2160, "4K"]],
              help="Sale primero en la lista. Lo que se baje solo en una peor se cambia si en una semana aparece en esta"),
        field("calidad_max", "Calidad máxima al descargar solo", "int", default=1080, group="Preferencias",
              options=[[720, "720p"], [1080, "1080p (Full HD)"], [2160, "4K"], [0, "sin límite"]],
              help="Para las series que sigues y las temporadas enteras. En la lista salen todas, por si quieres una mejor"),
        field("gb_capitulo", "Lo más que puede ocupar un capítulo", "int", default=8, group="Preferencias",
              options=[*lista(1, 2, 3, 5, 8, 15, 30, u="GB"), [0, "sin límite"]],
              help="Lo que pase no se elige solo, y en la lista sale detrás. Cada serie que sigas puede tener el suyo"),
        field("gb_pelicula", "Lo más que puede ocupar una película", "int", default=25, group="Preferencias",
              options=[*lista(3, 5, 10, 15, 25, 50, 80, u="GB"), [0, "sin límite"]]),
        field("codec", "Códec de vídeo", "choice", default="da igual", group="Preferencias", choices=["da igual", "x265", "x264"],
              help="A igualdad de lo demás. x265 ocupa menos; x264 va en cualquier tele"),
        field("hdr", "HDR y Dolby Vision", "choice", default="da igual", group="Preferencias",
              choices=["da igual", "mejor con HDR", "mejor sin HDR"],
              help="En una pantalla que no lo admite se ve descolorido"),
        field("vetadas", "Palabras que no quieres", default="", group="Preferencias",
              help="Separadas por comas: un grupo, un formato… Lo que lleve una en el nombre no se elige solo, y en la lista sale detrás"),
        field("subtitulos", "Al terminar, comprobar si hay subtítulos en español", "bool", default=True,
              group="Idiomas",
              help="Y añadirlos si hacen falta. Necesita ffprobe (paquete ffmpeg) en el servidor"),
        field("avisar_series", "Avisar de los capítulos nuevos de las series que sigues", "bool", default=True, group="Avisos"),
        field("avisar_fin", "Avisar cuando termina una descarga", "bool", default=True, group="Avisos"),
        field("avisar", "Avisar cuando un proveedor cae o vuelve", "bool", default=True, group="Avisos"),
        field("telegram", "Usar el bot: buscar, descargar y recibir los avisos", "bool", default=False, group="Telegram",
              help="Con el bot de Ajustes generales → Conexiones. Solo te contesta a ti"),
        field("telegram_usuarios", "Quién más puede usarlo", default="", group="Telegram",
              help="Sus ID de Telegram, separados por comas. Si le escriben al bot, les dice el suyo. Solo ven y se les "
                   "avisa de lo que piden ellos"),
        field("telegram_gb", "Cuánto puede bajar cada uno en 7 días", "int", default=25, group="Telegram",
              options=[*lista(5, 10, 25, 50, 100, u="GB"), [0, "sin límite"]], help="Tú no tienes límite"),
        field("telegram_libre", "Dejarles de descargar si quedan menos de", "int", default=50, group="Telegram",
              options=[*lista(20, 50, 100, 200, u="GB"), [0, "no mirarlo"]], help="Espacio libre en el disco, contando lo que aún está bajando"),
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
    ],
)
