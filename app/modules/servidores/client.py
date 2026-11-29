"""El principal pregunta a otro pocketpanel. Los fallos llegan como NodeError con un texto corto para la ficha."""
import re

import httpx

API = 1  # versión del protocolo entre paneles
VERBS = ("start", "stop", "restart")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")  # nombres de contenedor de Docker
NOT_PANEL = "no parece un pocketpanel con el módulo Servidores"
_STATUS = {401: ("auth", "clave incorrecta o revocada"), 403: ("perm", "la clave es solo de lectura"),
           429: ("limit", "demasiados intentos, espera unos minutos")}


class NodeError(Exception):
    def __init__(self, kind: str, msg: str):
        super().__init__(msg)
        self.kind = kind  # down | auth | perm | limit | notpanel | version | error


def _detail(r: httpx.Response) -> str | None:
    try:
        d = r.json()
    except ValueError:
        return None
    return d.get("detail") if isinstance(d, dict) and isinstance(d.get("detail"), str) else None


class NodeClient:
    def __init__(self, transport=None, timeout: float = 5.0):
        kw = {"timeout": timeout, **({"transport": transport} if transport else {})}
        # Uno con el certificado comprobado (lo normal) y otro para quien marque «No comprobar el certificado»
        self._http = {True: httpx.AsyncClient(verify=True, **kw), False: httpx.AsyncClient(verify=False, **kw)}

    async def aclose(self):
        for h in self._http.values():
            await h.aclose()

    async def _req(self, remote: dict, method: str, path: str) -> httpx.Response:
        http = self._http[not remote.get("insecure")]
        try:
            r = await http.request(method, remote["url"] + path, headers={"Authorization": f"Bearer {remote['key']}"})
        except httpx.TimeoutException:
            raise NodeError("down", "no responde (tiempo agotado)")
        except httpx.HTTPError as e:
            raise NodeError("down", f"no responde ({type(e).__name__})")
        if r.status_code in _STATUS:
            raise NodeError(*_STATUS[r.status_code])
        if r.status_code >= 400:
            detail = _detail(r)
            if r.status_code == 404 and detail in (None, "Not Found"):  # el 404 de FastAPI: panel sin el módulo
                raise NodeError("notpanel", NOT_PANEL)
            raise NodeError("error", detail or f"error {r.status_code}")
        return r

    async def summary(self, remote: dict) -> dict:
        r = await self._req(remote, "GET", "/api/node/summary")
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or "api" not in data:
            raise NodeError("notpanel", NOT_PANEL)
        if data["api"] != API:
            raise NodeError("version", "versión distinta, actualiza este panel")
        return data

    async def action(self, remote: dict, name: str, verb: str) -> None:
        if verb not in VERBS or not NAME_RE.match(name or ""):
            raise NodeError("error", "contenedor o acción no válidos")
        await self._req(remote, "POST", f"/api/node/containers/{name}/{verb}")
