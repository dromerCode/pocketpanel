"""Archivos para las claves de API (agentes): solo su carpeta, nunca nada oculto ni la carpeta del panel.

Con la cookie del panel, Archivos ve sus carpetas de inicio (`roots`) como siempre. Con una clave de API ve solo la
carpeta para agentes (`agent_root`, por defecto ~/agentes): ahí deja el agente lo que quiere compartir y ahí trabaja.
Aunque esa carpeta esté bien elegida, además (defensa en profundidad) un agente nunca llega a:

- nada con un componente oculto (.ssh, .config, .env…), ni por su nombre ni a través de un enlace;
- la carpeta del panel (PANEL_HOST_DIR: su secreto, sus claves, la config) ni a una carpeta que la contenga;
- nada fuera de su carpeta: `Files.resolve` resuelve los enlaces y comprueba la ruta real.

Vale igual para leer, escribir, crear, renombrar, mover, copiar, borrar, descargar y compartir: todo pasa por
`resolve`. Los enlaces rotos tampoco valen (por SFTP parecerían un nombre libre). Los .tar de carpetas no llevan
lo oculto ni los enlaces, y los listados no enseñan lo oculto.
"""
import posixpath
import shlex

from . import AGENT_ROOT, check_agent_root as check_spec, hidden
from .files import Files, inside
from .fs import FilesError, NotFound

DEFAULT_ROOT = AGENT_ROOT


class AgentFiles(Files):
    def __init__(self, fs, agent_root: str = DEFAULT_ROOT, panel_dir: str = ""):
        super().__init__(fs, [agent_root])
        self.panel_dir = panel_dir.rstrip("/")
        self._error: str | None = None

    async def roots(self) -> list[dict]:
        if self._roots is not None:
            return self._roots
        if self._error:
            raise FilesError(self._error)
        try:
            spec = check_spec(self.root_specs[0] if self.root_specs else "")
        except ValueError as e:
            self._error = f"la carpeta para agentes no vale ({e})"
            raise FilesError(self._error) from None
        home = await self.fs.realpath(".")
        path = posixpath.normpath(home + spec[1:] if spec.startswith("~") else spec)
        try:
            real = await self.fs.realpath(path)
        except NotFound:
            try:  # la primera vez no existe: se crea (solo ella; su carpeta de arriba tiene que existir)
                await self.fs.mkdir(path)
                real = await self.fs.realpath(path)
            except Exception as e:  # noqa: BLE001
                raise FilesError(f"no se puede crear la carpeta para agentes {path}: {e}") from None
        panel = await self._panel()
        why = ("es la raíz del disco" if real == "/" else "es la carpeta personal entera" if real == home
               else "contiene la carpeta personal" if inside(home, real)
               else "tiene una carpeta oculta" if hidden(real)
               else "es o está dentro de la carpeta del panel" if panel and inside(real, panel)
               else "contiene la carpeta del panel" if panel and inside(panel, real) else None)
        if why:
            self._error = f"la carpeta para agentes ({real}) {why}: elige otra en Módulos → Archivos"
            raise FilesError(self._error)
        self._roots = [{"path": real, "name": "Agentes"}]
        return self._roots

    async def _panel(self) -> str:
        if not self.panel_dir:
            return ""
        try:
            return await self.fs.realpath(self.panel_dir)
        except NotFound:
            return self.panel_dir

    async def resolve(self, path, follow: bool = True) -> str:
        if isinstance(path, str) and hidden(posixpath.normpath(path)):
            raise FilesError("los agentes no pueden usar archivos ni carpetas ocultos")
        if not follow:  # borrar, renombrar, mover o copiar el propio enlace: tampoco si lleva fuera (o a algo vetado)
            await self.resolve(path, True)
        real = await super().resolve(path, follow)
        root = (await self.roots())[0]["path"]
        if hidden(real[len(root):]):  # p. ej. un enlace normal que lleva a algo oculto dentro de la carpeta
            raise FilesError("los agentes no pueden usar archivos ni carpetas ocultos")
        panel = await self._panel()
        if panel and (inside(real, panel) or inside(panel, real)):
            raise FilesError("los agentes no pueden tocar la carpeta del panel")
        return real

    async def _real(self, p: str) -> str:
        """Como Files._real, pero un enlace roto por el camino no vale: por SFTP su realpath falla y se tomaría por
        un nombre libre, y escribir en él crearía el archivo adonde apunte (fuera de la carpeta, quizá)."""
        tail, cur = [], p
        while True:
            try:
                real = await self.fs.realpath(cur)
                return posixpath.join(real, *reversed(tail)) if tail else real
            except NotFound:
                if cur in ("/", ""):
                    raise
                parent, name = posixpath.split(cur)
                try:
                    entries = await self.fs.listdir(parent)
                except NotFound:
                    entries = []
                if any(e["name"] == name and e.get("link") for e in entries):
                    raise FilesError("los agentes no pueden usar enlaces rotos") from None
                tail.append(name)
                cur = parent

    async def listing(self, path) -> dict:
        out = await super().listing(path)
        return {**out, "items": [e for e in out["items"] if not e["name"].startswith(".")]}

    async def tar(self, path):
        p, st = await self.file(path)
        if not st["dir"]:
            raise FilesError("no es una carpeta")
        parent, name = posixpath.split(p)
        # Sin lo oculto ni los enlaces (ni siquiera como enlace: diría adónde apuntan, fuera de la carpeta)
        # «./nombre»: una carpeta que se llame «-delete» no es una opción de find; dentro del .tar va sin el «./»
        pick = (f"cd {shlex.quote(parent)} && find {shlex.quote('./' + name)} "
                r"\( -name '.*' -prune \) -o \( ! -type l -print0 \)")
        return f"{name or 'agentes'}.tar", self.fs.stream(
            f"{pick} | tar -cf - --null --no-recursion --transform='s,^\\./,,' -T -")
