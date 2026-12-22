"""Los trackers los elige un addon de fuera y los visita qBittorrent: ninguno puede acabar en la red de casa."""
import asyncio

from app.modules.medios import descargas

DNS = {"bueno.example": ["93.184.216.34"], "casa.example": ["10.0.0.1"], "mixto.example": ["93.184.216.34", "10.0.0.5"],
       "tailscale.example": ["100.64.0.9"], "seis.example": ["::ffff:127.0.0.1"], "zona.example": ["fe80::1%eth0"], "cero.example": ["0.0.0.0"]}


async def resolver(host):
    if host not in DNS:
        raise OSError("no existe")
    return DNS[host]


async def test_only_names_that_resolve_to_public_addresses():
    todos = [f"udp://{h}:80/announce" for h in (*DNS, "noexiste.example")]
    assert await descargas.publicos(todos, resolver) == ["udp://bueno.example:80/announce"]
    assert await descargas.publicos(["http://8.8.8.8/x", "http://10.0.0.1/x"], resolver) == ["http://8.8.8.8/x"]
    assert await descargas.publicos([], resolver) == []


async def test_a_slow_name_is_dropped(monkeypatch):
    monkeypatch.setattr(descargas, "DNS_WAIT", 0.05)

    async def lento(host):
        if host == "lento.example":
            await asyncio.sleep(5)
        return ["93.184.216.34"]
    assert await asyncio.wait_for(descargas.publicos(["udp://lento.example/", "udp://bueno.example/"], lento), 2) == ["udp://bueno.example/"]


async def test_adding_filters_before_qbittorrent_sees_them(monkeypatch):
    visto = []

    class Q:
        async def add_magnet(self, magnet, *a, **kw):
            visto.append(magnet)
    monkeypatch.setattr(descargas, "_direcciones", resolver)
    monkeypatch.setattr(descargas, "carpeta", lambda *a: "/x")
    o = {"hash": "a" * 40, "nombre": "N", "pack": None, "trackers": ["udp://casa.example/", "udp://bueno.example/"]}
    await descargas.anadir(Q(), {"categoria": ""}, {"opcion": o, "titulo": {}, "temporada": None})
    assert "bueno.example" in visto[0] and "casa.example" not in visto[0]
