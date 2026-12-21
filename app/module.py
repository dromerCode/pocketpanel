"""Qué es un módulo. Cada uno es una carpeta en app/modules/<nombre>/ con:

  __init__.py   MODULE = Module(...): lo que enseña la tienda y sus opciones. Se importa siempre: que sea ligero.
  api.py        setup(ctx) -> APIRouter. Solo se importa si el módulo está activo.
  checks.py     opcional, para «Comprobar requisitos»: script(values) -> (script, etiquetas) que se ejecuta en el
                host y/o async http_checks(values, http) -> [comprobación].
  web/index.js  opcional: su parte de la interfaz (pestaña, tarjetas en Estado…). El navegador solo la descarga
                si el módulo está activo. Ver web/js/registry.js.

El nombre del módulo es el de la carpeta. Para añadir uno basta con crear la carpeta: no hay listas que tocar.
"""
import copy
from dataclasses import dataclass, field as dc_field

TYPES = ("bool", "str", "int", "time", "list", "choice", "secret")


def field(key, label, type="str", help="", default=None, **kw) -> dict:
    """Una opción del módulo: sale en su formulario y, salvo las `secret` (van a data/secrets.json), en config.yml.

    `default` es el valor por defecto (y su tipo, el que se exige en config.yml). Extras: `choices` (choice),
    `nullable` (time: admite null) y `required` (no puede quedar vacía si el módulo está activo). Para no teclear:
    `options` ([[valor, texto], …]; en `int` es un desplegable y en `list` se marcan) y `other` (list: deja añadir más, con
    ese texto). Son ayudas del formulario: en config.yml vale cualquier valor del tipo. `group`: en qué apartado sale (el
    que se llame «Avanzado», plegado)."""
    if type not in TYPES:
        raise ValueError(f"{key}: tipo desconocido {type!r}")
    if type == "secret":
        default = None
    elif default is None:
        default = {"bool": False, "int": 0, "list": []}.get(type, "")
    return {"key": key, "label": label, "type": type, "help": help, "default": default, **kw}


class ConnectionFailed(Exception):
    """Por qué no conecta, para enseñárselo al usuario (sin claves)."""


@dataclass(frozen=True)
class Connection:
    icon: str
    title: str
    desc: str
    fields: list
    check: object             # async (valores, http): no devuelve nada; ConnectionFailed si no conecta
    suggest: object = None    # async (env) -> {campo: {"value", "why"}}, ver app/suggest.py
    needs: tuple = ("url",)   # sin esto está sin conectar
    optional: bool = False    # funciona sin poner nada (ntfy.sh)

    def secret_keys(self) -> set:
        return {f["key"] for f in self.fields if f["type"] == "secret"}

    def defaults(self) -> dict:
        return {f["key"]: f["default"] for f in self.fields if f["type"] != "secret"}


@dataclass(frozen=True)
class Module:
    icon: str
    title: str
    desc: str
    fields: list = dc_field(default_factory=list)
    enabled: bool = False     # activado en una instalación nueva
    order: int = 100          # posición en la tienda y en las pestañas
    after: tuple = ()         # módulos que deben cargarse antes (dejan en ctx algo que este usa al arrancar)
    name: str = ""            # lo pone el registro: el nombre de la carpeta
    options: dict = dc_field(default_factory=dict)  # opciones sin formulario genérico (diccionarios…): sus valores
                                                   # por defecto. Las edita la interfaz propia del módulo
    validate: object = None   # función(valores) -> valores: comprueba y completa sus opciones; ValueError("clave: motivo")
    api_keys: bool = True     # sus rutas se pueden dar a una clave de API (app/apikeys.py); False en los que ejecutan
                              # órdenes en el host, que solo se usan desde el panel
    connections: dict = dc_field(default_factory=dict)  # las cuentas de otros programas que trae: {nombre: Connection}
    uses: tuple = ()          # las que usa y son de otra parte del panel ("npm", "qbittorrent"…): se dice en su pantalla

    def defaults(self) -> dict:
        return {"enabled": self.enabled, **copy.deepcopy(self.options),
                **{f["key"]: copy.deepcopy(f["default"]) for f in self.fields if f["type"] != "secret"}}

    def secret_keys(self) -> set:
        return {f["key"] for f in self.fields if f["type"] == "secret"}

    def field(self, key: str) -> dict | None:
        return next((f for f in self.fields if f["key"] == key), None)

    def catalog(self) -> dict:
        """Lo que necesita la tienda de módulos para pintarlo."""
        return {"icon": self.icon, "title": self.title, "desc": self.desc, "fields": self.fields}
