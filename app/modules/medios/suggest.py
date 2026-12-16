import shlex

PELIS = ("películas", "peliculas", "movies", "pelis", "cine")
SERIES = ("series", "tv", "tv shows", "shows")


async def suggest(env) -> dict:
    """Las carpetas, mirando dónde guarda qBittorrent y cómo se llaman las que ya hay dentro."""
    qb = await env.find("qbittorrent")
    datos = [m for m in (qb.mounts if qb else {}) if m != "/config"]
    if not datos:
        return {}
    base = next((m for m in datos if m == "/downloads"), sorted(datos)[0])
    out = {"carpeta_base": {"value": base, "why": f"la carpeta de descargas del contenedor {qb.name}"}}
    out["carpeta_host"] = {"value": qb.mounts[base], "why": f"lo que hay montado en {base}"}
    nombres = (await env.sh(f"ls -1 {shlex.quote(qb.mounts[base])} 2>/dev/null; true")).splitlines()
    for campo, opciones in (("carpeta_peliculas", PELIS), ("carpeta_series", SERIES)):
        if n := next((n for o in opciones for n in nombres if n.lower() == o), None):
            out[campo] = {"value": n, "why": f"ya existe dentro de {base}"}
    return out
