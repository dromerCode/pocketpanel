import shlex

from ...requirements import PRELUDE, chk
from . import READY
from .engines import ENGINES
from .engines.base import find_script


def script(v: dict) -> tuple[str, dict]:
    """Por cada motor activo: que el CLI esté y responda a --version, y que exista su carpeta de trabajo."""
    engines = v.get("engines") or {}
    on = [e for e in READY if (engines.get(e) or {}).get("enabled") and e in ENGINES]
    if not on:
        return (PRELUDE + chk("engines", "error", "echo activa al menos un motor en los ajustes del asistente; exit 1"),
                {"engines": "Hay algún motor activo"})
    s, labels = PRELUDE, {}
    for eid in on:
        o, e = engines[eid], ENGINES[eid]()
        find = find_script(o.get("home") or "", e.bins, e.bin_dirs)  # mismo criterio que el Resolver
        given = shlex.quote(o["bin"]) if o.get("bin") else '""'
        s += chk(eid, "error",
                 f'OUT=$( {{ {find}; }} ); H=$(printf "%s\\n" "$OUT" | sed -n 1p); B={given}; '
                 f'[ -n "$B" ] || B=$(printf "%s\\n" "$OUT" | sed -n 2p); '
                 f'[ -n "$B" ] && [ -x "$B" ] || {{ echo no se encuentra {e.bins[0]}; exit 1; }}; '
                 f'HOME="$H" "$B" --version')
        labels[eid] = f"{e.label} instalado y funcionando"
        if o.get("cwd"):
            cwd = shlex.quote(o["cwd"])
            s += chk(f"{eid}_cwd", "error", f"test -d {cwd} || {{ echo no existe {cwd}; exit 1; }}")
            labels[f"{eid}_cwd"] = f"Carpeta de trabajo de {e.label}"
    return s, labels
