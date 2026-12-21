"""Qué versión de un título interesa, según los idiomas que ha marcado el usuario. Dos perfiles:

- doblaje: castellano > latino > versión original.
- vos (versión original con subtítulos): con subtítulos en español > puede que los traiga > no lo dice > no los trae >
  doblada al español.

En automático va en versión original si el idioma del título está entre los marcados (anime, con el japonés), y si no,
en español. Cada opción sale con su `grupo`, `necesita_subs` (True, False o None: puede que los traiga, el nombre dice
«Multi-Sub» o «Spanish» sin aclarar más) y `subs_es`, que es lo que se enseña: si, quiza, no, no_dice o None (no hacen falta)."""
import re

from . import NOMBRES
from .parsers import idiomas_del_nombre

ORDEN = {"doblaje": ("castellano", "latino", "vo", "otro"),
         "vos": ("subs", "quiza", "vo", "sin_subs", "doblaje", "otro")}
ESPANOL = {"es", "lat"}

MULTISUB = re.compile(r"\b(multi(ple)?[ -]*sub(s|titles?|t[ií]tulos?)?|m-?subs)\b", re.I)
SPANISH = re.compile(r"\b(spanish|spa)\b", re.I)
DUAL = re.compile(r"\b(dual|multi)[ -]*audio\b|\bdual\b", re.I)
DICE_ES = re.compile(r"\b(castellano|español|espanol|latino|lat|doblad[oa]|dub(bed)?)\b", re.I)
CASTELLANO = re.compile(r"\b(castellano|cast|esp)\b", re.I)  # «Spanish» o «Español» a secas los usan también los latinos
VOST = re.compile(r"\bvost(fr)?\b", re.I)  # versión original con subtítulos en francés
MUCHOS = 5
DOBLADO = re.compile(r"\b(castellano|español|espanol|latino|lat|dual|doblad[oa]|dub(bed)?|audio)\b", re.I)
# Grupos de anime que publican con subtítulos en inglés y nada más
INGLES = re.compile(r"(?<!\w)(SubsPlease|HorribleSubs|Yameii|Commie|GJM|MTBB|DameDesuYo|Coalgirls)(?!\w)", re.I)

# El idioma en que se suele rodar en cada país, tal como lo escribe Cinemeta. Los que tienen varios no están
PAISES = {"Japan": "ja", "South Korea": "ko", "China": "zh", "Taiwan": "zh", "Hong Kong": "zh", "Thailand": "th",
          "United States": "en", "USA": "en", "United Kingdom": "en", "UK": "en", "Ireland": "en", "Australia": "en",
          "New Zealand": "en", "Canada": "en", "Spain": "es", "Mexico": "es", "Argentina": "es", "Colombia": "es",
          "Chile": "es", "Peru": "es", "Uruguay": "es", "Venezuela": "es", "Cuba": "es", "France": "fr", "Germany": "de",
          "Austria": "de", "Italy": "it", "Portugal": "pt", "Brazil": "pt", "Russia": "ru", "Sweden": "sv",
          "Denmark": "da", "Norway": "no", "Finland": "fi", "Netherlands": "nl", "Poland": "pl", "Turkey": "tr",
          "Vietnam": "vi", "Indonesia": "id", "Israel": "he"}


def por_pais(t: dict) -> dict | None:
    """Lo mismo que dice TMDB, deducido del país del título (el primero, si son varios)."""
    k = PAISES.get(str(t.get("pais") or "").split(",")[0].strip())
    return {"idioma": k, "anime": k == "ja" and "Animation" in (t.get("generos") or [])} if k else None


def decidir(info: dict | None, idiomas: list[str]) -> tuple[str, str]:
    """(perfil, por qué) de un título."""
    if not info:
        return "doblaje", "no se sabe el idioma original"
    k = info["idioma"]
    return ("vos" if k in idiomas and k not in ESPANOL else "doblaje"), f"idioma original: {NOMBRES.get(k, k)}"


def _leer(o: dict) -> tuple[str, set, bool, bool]:
    """(texto, audio, es una lista, dudoso). ¿Audio o subtítulos? «Spanish» a secas no lo dice, y una ristra de banderas
    suele ser la de los subtítulos."""
    texto = re.sub(r"[._]", " ", f"{o['nombre']} {o['archivo']}")
    audio = set(o["idiomas"])
    del_nombre = {*idiomas_del_nombre(o["nombre"]), *idiomas_del_nombre(o["archivo"])}
    if "lat" in del_nombre and "es" not in del_nombre:
        audio -= {"es"}  # dice «Latino»: la bandera de España es por el idioma
    if o.get("consta"):  # no hay nada que adivinar
        return texto, audio, False, False
    lista = len(audio) >= MUCHOS and not ESPANOL & del_nombre
    dudoso = "es" in audio and (lista or bool(SPANISH.search(texto)) and not DOBLADO.search(texto))
    return texto, audio, lista, dudoso


def audio_de(o: dict, vo: str | None) -> set[str]:
    """En qué idiomas se oye, hasta donde se sabe. Vacío: ni idea."""
    texto, audio, lista, dudoso = _leer(o)
    if lista:
        audio = set() if dudoso else audio & ESPANOL
    elif not o.get("consta") and len(audio) >= MUCHOS and MULTISUB.search(texto) and not DICE_ES.search(texto):
        audio = {"en"} if DUAL.search(texto) else set()  # «[Multiple Subtitle] [ENG][SPA]…»: esos son los subtítulos
    if VOST.search(texto):
        audio = audio - {"fr"}
    if vo and (not audio or DUAL.search(texto)):  # sin decir nada, es la versión original; «dual» la incluye
        audio = audio | {vo}
    return audio


def clasificar(o: dict, perfil: str, vo: str | None) -> tuple[str, bool | None]:
    """(grupo, necesita_subs). `vo`: el idioma original, o None si no se sabe."""
    texto, audio, lista, dudoso = _leer(o)
    multi = bool(MULTISUB.search(texto))
    if ESPANOL & set(o["subs"]) or (multi and SPANISH.search(texto)):
        necesita = False
    elif o["subs"]:
        necesita = True  # dice cuáles trae, y no está
    else:
        necesita = None if multi or (lista and dudoso) else True
    if lista and dudoso:
        audio -= ESPANOL
    if perfil == "doblaje" or vo == "es":
        if "es" in audio:
            return "castellano", False
        if "lat" in audio:
            return "latino", False
        # Casi ninguno dice que está en inglés: sin idioma, es la versión original
        if not audio or lista or (vo or "en") in audio:
            return "vo", False if vo == "es" else necesita
        return "otro", necesita
    if audio & ESPANOL and vo not in audio and not dudoso:
        return "doblaje", False
    if dudoso and necesita and not o["subs"]:
        necesita = None
    if not necesita:
        return ("subs" if necesita is False else "quiza"), necesita
    if o["subs"] or INGLES.search(o["nombre"]):
        return "sin_subs", True
    if not audio or lista or vo is None or vo in audio:
        return "vo", True
    return ("sin_subs" if "en" in audio else "otro"), True


def es_dudoso(o: dict) -> bool:
    """Español solo por las banderas del proveedor, junto a otros idiomas, y sin que el nombre diga nada: suelen ser los
    subtítulos que trae («the.show.s01e02.1080p.web» con 🇬🇧🇵🇹🇪🇸🇫🇷). «DUAL» no basta: dice que hay dos audios, no cuáles
    (portugués e inglés, a veces). Y con las banderas de España y de Latinoamérica a la vez, solo vale si el nombre dice
    cuál: «SPANiSH» a secas puede ser latino."""
    if o.get("consta"):
        return False
    if CASTELLANO.search(re.sub(r"[._]", " ", f"{o['nombre']} {o['archivo']}")):
        return False
    del_nombre = {*idiomas_del_nombre(o["nombre"]), *idiomas_del_nombre(o["archivo"])}
    if ESPANOL <= set(o["idiomas"]) and "lat" not in del_nombre:
        return True
    return not (ESPANOL & del_nombre or set(o["idiomas"]) <= ESPANOL)


def marcar(opciones: list[dict], perfil: str, vo: str | None) -> list[dict]:
    """Pone a cada opción su grupo, sus subtítulos, en qué se oye y el puesto del grupo (para pool.ordenar). `dudoso`: va
    en castellano o latino solo según las banderas (es_dudoso): detrás de las que lo dicen."""
    for o in opciones:
        g, subs = clasificar(o, perfil, vo)
        o.update(grupo=g, necesita_subs=subs, puesto=ORDEN["doblaje" if vo == "es" else perfil].index(g),
                 dudoso=g in ("castellano", "latino", "doblaje") and es_dudoso(o),
                 audio=sorted(audio_de(o, vo)),
                 subs_es=None if g in ("castellano", "latino", "doblaje") or vo == "es" else "si" if subs is False
                 else "quiza" if subs is None else "no" if o["subs"] or INGLES.search(o["nombre"]) else "no_dice")
    return opciones


def en_idiomas(opciones: list[dict], idiomas: set[str]) -> list[dict]:
    """Las que se oyen en alguno de esos idiomas, o no se sabe en cuál."""
    return [o for o in opciones if not o["audio"] or idiomas & set(o["audio"])]
