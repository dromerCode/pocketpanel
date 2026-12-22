"""Contenedores a los que aún no lleva ningún dominio: para crearles uno con un toque."""
from collections import Counter
from urllib.parse import urlsplit

from ...npm import NPM_IMAGE_RE


def suggestions(containers: list, hosts: list, panel_port: int) -> list[dict]:
    """Contenedores en marcha con un puerto publicado al que no lleva ningún host de NPM (ni por IP:puerto ni por su
    nombre). El destino propuesto usa el host más repetido entre los que ya hay: NPM suele ir en Docker y 127.0.0.1
    sería él mismo; sin hosts, se deja para escribirlo."""
    used = {h.get("port") for h in hosts}
    destinations = Counter()
    for host in hosts:
        try:
            target = urlsplit(host.get("forward") or "").hostname
        except ValueError:
            continue  # Un destino mal formado no debe impedir que se vean los demás.
        if target:
            destinations[target] += 1
    ip = destinations.most_common(1)[0][0] if destinations else ""
    out = []
    for c in containers:
        if c.get("State") != "running" or NPM_IMAGE_RE.search(c.get("Image") or ""):
            continue
        name = ((c.get("Names") or ["?"])[0]).lstrip("/")
        ports = sorted({p["PublicPort"] for p in c.get("Ports") or [] if p.get("PublicPort")})
        if not ports or panel_port in ports or name.lower() in destinations or any(p in used for p in ports):
            continue
        out.append({"container": name, "port": ports[0], "forward": f"http://{ip}:{ports[0]}" if ip else ""})
    return sorted(out, key=lambda s: s["container"])
