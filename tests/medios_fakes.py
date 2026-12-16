"""Un Docker, unos addons y un reloj de mentira para los tests de Medios."""
import types

import httpx

from app.docker_api import DockerError
from app.modules.medios import MODULE

H1, H2, H3 = "a" * 40, "b" * 40, "c" * 40
MB = 1024 ** 2


class Reloj:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s


def stream(h=H1, nombre="Peli.2020.1080p", seeds=5, **kw):
    return {"name": "x", "infoHash": h, "title": f"{nombre}\n👤 {seeds} 💾 1 GB ⚙️ web", **kw}


class Addons:
    """Contesta por host. `respuestas[host]` = lista de streams, código HTTP, excepción o función(request)."""
    def __init__(self, **respuestas):
        self.respuestas = respuestas
        self.vistas = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._h))

    def _h(self, r):
        self.vistas.append(str(r.url))
        x = self.respuestas.get(r.url.host.split(".")[0], 404)
        if callable(x):
            x = x(r)
        if isinstance(x, Exception):
            raise x
        if isinstance(x, httpx.Response):
            return x
        if isinstance(x, int):
            return httpx.Response(x)
        if r.url.path.endswith("manifest.json"):
            return httpx.Response(200, json={"id": "x", "name": "x"})
        return httpx.Response(200, json={"streams": x})

    def pedidos(self, host):
        return [v for v in self.vistas if f"//{host}." in v and "/stream/" in v]


class Docker:
    """Lo justo de DockerClient. El contenedor «contesta» mientras está en marcha."""
    def __init__(self):
        self.cs: dict[str, dict] = {"pocketpanel": self._c("pocketpanel", {"Labels": {}}, True)}
        self.imagenes, self.log = set(), []
        self.mem = {"pocketpanel": 100 * MB}
        self.cpu = 10.0
        self.al_arrancar = None

    def _c(self, nombre, body, running=False):
        return {"Id": f"id-{nombre}", "Config": {"Labels": body.get("Labels") or {}}, "body": body,
                "State": {"Running": running, "ExitCode": 0}}

    async def containers(self):
        return [{"Id": c["Id"], "Names": [f"/{n}"], "State": "running" if c["State"]["Running"] else "exited"}
                for n, c in self.cs.items()]

    async def inspect_container(self, n):
        if n not in self.cs:
            raise DockerError("no existe")
        return self.cs[n]

    async def inspect_image(self, ref):
        return {"Id": ref} if ref in self.imagenes else None

    async def pull(self, repo, tag, on_line=None):
        self.log.append(("pull", f"{repo}:{tag}"))
        self.imagenes.add(f"{repo}:{tag}")

    async def create(self, n, body):
        assert n not in self.cs
        self.log.append(("create", n))
        self.cs[n] = self._c(n, body)
        return self.cs[n]["Id"]

    async def remove(self, n):
        self.log.append(("remove", n))
        self.cs.pop(n, None)

    async def action(self, n, verb):
        self.log.append((verb, n))
        self.cs[n]["State"]["Running"] = verb == "start"
        if verb == "start" and self.al_arrancar:
            self.al_arrancar(self.cs[n])

    async def stats(self, ids, prune=True):
        assert prune is False, "olvidaría la CPU de los demás contenedores"
        out = {}
        for i in ids:
            m = self.mem.get(i[3:], 50 * MB)
            out[i] = {"mem": m() if callable(m) else m, "cpu": self.cpu}
        return out

    def running(self, n):
        return n in self.cs and self.cs[n]["State"]["Running"]


def opts(**kw):
    return {**MODULE.defaults(), **kw}


def ctx(docker=None, **kw):
    return types.SimpleNamespace(docker=docker or Docker(), container_action=None, **kw)
