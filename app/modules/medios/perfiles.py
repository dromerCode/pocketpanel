"""Qué versión de un título interesa. Dos perfiles:

- doblaje: castellano > latino > versión original.
- vos (versión original con subtítulos): con subtítulos en español > versión original > lo que solo trae inglés >
  doblada al español, como último recurso.

Se elige solo según el idioma original (TMDB) o a mano. Cada opción sale con su `grupo` y `necesita_subs`: True, False o
None (puede que los traiga: el nombre dice «Multi-Sub» o «Spanish», que no aclara de qué idiomas o si es el audio)."""
import re

from .parsers import idiomas_del_nombre

PERFILES = ("doblaje", "vos")
ORDEN = {"doblaje": ("castellano", "latino", "vo", "otro"),
         "vos": ("subs", "vo", "solo_ingles", "doblaje", "otro")}
NOMBRES = {"ja": "japonés", "ko": "coreano", "zh": "chino", "th": "tailandés", "en": "inglés", "es": "español",
           "fr": "francés", "de": "alemán", "it": "italiano", "pt": "portugués", "ru": "ruso", "hi": "hindi",
           "sv": "sueco", "da": "danés", "no": "noruego", "fi": "finés", "nl": "neerlandés", "pl": "polaco",
           "tr": "turco", "vi": "vietnamita", "id": "indonesio", "ar": "árabe", "he": "hebreo"}

MULTISUB = re.compile(r"\b(multi(ple)?[ -]*sub(s|titles?|t[ií]tulos?)?|m-?subs)\b", re.I)
SPANISH = re.compile(r"\b(spanish|spa)\b", re.I)
MUCHOS = 5
DOBLADO = re.compile(r"\b(castellano|español|espanol|latino|lat|dual|doblad[oa]|dub(bed)?|audio)\b", re.I)


def decidir(info: dict | None, idiomas_vo: list[str]) -> tuple[str, str]:
    """(perfil, por qué) para lo que dice TMDB."""
    if not info:
        return "doblaje", "TMDB no conoce este título"
    nombre = NOMBRES.get(info["idioma"], info["idioma"])
    if info["anime"]:
        return "vos", "anime"
    return ("vos" if info["idioma"] in idiomas_vo else "doblaje"), f"idioma original: {nombre}"


def clasificar(o: dict, perfil: str, vo: str | None, solo_ingles: list[str]) -> tuple[str, bool | None]:
    """(grupo, necesita_subs). `vo`: el idioma original, o None si no se sabe."""
    texto = re.sub(r"[._]", " ", f"{o['nombre']} {o['archivo']}")
    audio = set(o["idiomas"])
    multi = bool(MULTISUB.search(texto))
    # ¿Audio o subtítulos? «Spanish» a secas no lo dice, y una ristra de banderas suele ser la de los subtítulos
    lista = len(audio) >= MUCHOS and not {"es", "lat"} & {*idiomas_del_nombre(o["nombre"]), *idiomas_del_nombre(o["archivo"])}
    dudoso = "es" in audio and (lista or bool(SPANISH.search(texto)) and not DOBLADO.search(texto))
    necesita = False if "es" in o["subs"] or (multi and SPANISH.search(texto)) else None if multi or (lista and dudoso) else True
    if lista and dudoso:
        audio -= {"es", "lat"}
    if perfil == "doblaje" or vo == "es":
        if "es" in audio:
            return "castellano", False
        if "lat" in audio:
            return "latino", False
        # Casi ninguno dice que está en inglés: sin idioma, es la versión original
        if not audio or lista or (vo or "en") in audio:
            return "vo", False if vo == "es" else necesita
        return "otro", necesita
    if audio & {"es", "lat"} and vo not in audio and not dudoso:
        return "doblaje", False
    if dudoso and necesita:
        necesita = None
    if not necesita:
        return "subs", necesita
    if any(re.search(rf"(?<!\w){re.escape(g)}(?!\w)", o["nombre"], re.I) for g in solo_ingles):
        return "solo_ingles", True
    if not audio or lista or vo is None or vo in audio:
        return "vo", True
    return ("solo_ingles" if "en" in audio else "otro"), True


def marcar(opciones: list[dict], perfil: str, vo: str | None, solo_ingles: list[str]) -> list[dict]:
    """Pone a cada opción su grupo, si necesita subtítulos y el puesto del grupo (para pool.ordenar)."""
    for o in opciones:
        g, subs = clasificar(o, perfil, vo, solo_ingles)
        o.update(grupo=g, necesita_subs=subs, puesto=ORDEN["doblaje" if vo == "es" else perfil].index(g))
    return opciones
