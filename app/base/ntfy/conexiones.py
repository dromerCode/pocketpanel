"""El servidor de ntfy (Ajustes → Conexiones)."""
import httpx

from ...module import Connection, ConnectionFailed, field


async def _ntfy(v: dict, http) -> None:
    server = v["server"].strip().rstrip("/")
    try:
        r = await http.get(f"{server}/v1/health")
        if r.status_code != 200 or r.json().get("healthy") is not True:
            raise ConnectionFailed(f"{server} respondió {r.status_code}")
        if v.get("token"):
            r = await http.get(f"{server}/v1/account", headers={"Authorization": f"Bearer {v['token']}"})
            if r.status_code != 200:
                raise ConnectionFailed(f"no acepta el token (respondió {r.status_code})")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError) as e:
        raise ConnectionFailed(f"{server} no responde como ntfy ({type(e).__name__})") from None


CONNECTIONS = {
    "ntfy": Connection(
        "✉", "ntfy", "Solo si usas tu propio servidor o temas protegidos: con ntfy.sh no hace falta nada.",
        [field("server", "Servidor", default="https://ntfy.sh"),
         field("token", "Token de acceso", "secret", "Solo si tus temas están protegidos (tk_…)")],
        _ntfy, None, ("server",), optional=True),
}
