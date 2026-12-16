"""Lo que enseña la tienda de módulos: los ajustes generales y, de cada módulo, lo que dice su manifiesto."""
from .modules import REGISTRY


def f(key, label, type="str", help="", **kw):
    return {"key": key, "label": label, "type": type, "help": help, **kw}


GENERAL = [
    f("name", "Nombre del servidor", help="Sale en la app y en los avisos"),
    f("timezone", "Zona horaria", help="Para las tareas programadas, p. ej. Europe/Madrid"),
    f("disks", "Discos a mostrar", "list", "Puntos de montaje (admite *). Vacío = los discos reales"),
    f("disk_alert_percent", "Avisar con el disco al (%)", "int"),
    f("updates_at", "Buscar actualizaciones de contenedores cada día a las", "time", "Vacío = no buscarlas solas",
      nullable=True),
    f("notify_downloads", "Avisar cuando termine una descarga", "bool"),
    f("notify_arr", "Avisar si Sonarr o Radarr tienen un problema", "bool"),
    f("notify_ntfy", "Avisar de cada mensaje nuevo de ntfy", "bool",
      "Mira cada 30 s; sin esto, cada 10 min y al abrir Estado"),
    f("push_contact", "Contacto para los avisos push", help="mailto:tu@correo (lo pide el estándar Web Push)"),
]

# Lo de cada módulo viene de su manifiesto (app/modules/<nombre>/__init__.py)
CATALOG = {name: m.catalog() for name, m in REGISTRY.items()}


def secret_keys(module: str) -> set:
    return REGISTRY[module].secret_keys()
