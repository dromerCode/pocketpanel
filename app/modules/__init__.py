"""Registro de módulos y de las partes fijas (app/base, iguales por dentro pero siempre puestas).

Cada módulo: cada subcarpeta con un `MODULE` en su __init__.py es un módulo (ver app/module.py).
Solo se importa el api.py de los que están activos en config.yml (y tienen ya sus dependencias, ver app/deps.py)."""
import dataclasses
import importlib
import pkgutil
from pathlib import Path

from .. import apikeys, base
from ..module import Module


def _discover(pkg: str, path) -> dict[str, Module]:
    found = {}
    for info in pkgutil.iter_modules(path):
        if not info.ispkg:
            continue
        m = getattr(importlib.import_module(f"{pkg}.{info.name}"), "MODULE", None)
        if not isinstance(m, Module):
            raise RuntimeError(f"{pkg}.{info.name}: falta MODULE = Module(...) en su __init__.py")
        found[info.name] = dataclasses.replace(m, name=info.name)
    return dict(sorted(found.items(), key=lambda kv: (kv[1].order, kv[0])))


REGISTRY = _discover(__name__, __path__)
MODULES = list(REGISTRY)
BASE = _discover(base.__name__, base.__path__)
PARTS = {**BASE, **REGISTRY}


def _package(name: str) -> str:
    return f"{base.__name__ if name in BASE else __name__}.{name}"


def load_order() -> list[str]:
    """Todo lo que se monta: los de `after` primero; si no, las partes fijas y luego los módulos como en la tienda."""
    out, seen = [], set()

    def visit(name, path=()):
        if name in seen:
            return
        if name in path:
            raise RuntimeError(f"módulos: dependencia circular {' → '.join((*path, name))}")
        for dep in PARTS[name].after:
            if dep not in PARTS:
                raise RuntimeError(f"módulo {name}: after={dep!r} no existe")
            visit(dep, (*path, name))
        seen.add(name)
        out.append(name)

    for name in PARTS:
        visit(name)
    return out


def load(ctx) -> list:
    """Monta las partes fijas y los módulos activos. Los que aún no tienen sus dependencias quedan en ctx.deps_pending."""
    routers = []
    for name in load_order():
        if name not in BASE and not ctx.cfg.enabled(name):
            continue
        if ctx.deps and not ctx.deps.ready(name):
            ctx.deps_pending.append(name)
            continue
        if ctx.deps:
            ctx.deps.activate(name)
        router = importlib.import_module(f"{_package(name)}.api").setup(ctx)
        apikeys.mark_module(name, router, PARTS[name].api_keys)  # qué rutas puede dar una clave de API
        routers.append(router)
    return routers


def checks(name: str):
    """El checks.py del módulo, o None si no necesita comprobar nada."""
    try:
        return importlib.import_module(f"{__name__}.{name}.checks")
    except ModuleNotFoundError as e:
        if e.name != f"{__name__}.{name}.checks":
            raise
        return None


def suggester(name: str):
    """El suggest.py del módulo (rellena su formulario con lo que encuentra, ver app/suggest.py), o None."""
    try:
        return importlib.import_module(f"{__name__}.{name}.suggest")
    except ModuleNotFoundError as e:
        if e.name != f"{__name__}.{name}.suggest":
            raise
        return None


def web_dir(name: str) -> Path | None:
    """La carpeta web/ del módulo (se sirve en /modules/<nombre>/), si tiene interfaz."""
    d = Path(base.__file__ if name in BASE else __file__).parent / name / "web"
    return d if (d / "index.js").is_file() else None
