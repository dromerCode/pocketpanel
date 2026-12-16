"""Unos addons y un reloj de mentira para los tests de Medios."""
import httpx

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


def opts(**kw):
    return {**MODULE.defaults(), **kw}
