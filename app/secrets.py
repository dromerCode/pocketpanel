"""Contraseñas guardadas desde la app (data/secrets.json, 0600). Nunca salen por la API."""
import json
import os
from pathlib import Path

FILE = "secrets.json"


def load_secrets(data_dir: str) -> dict:
    try:
        return json.loads((Path(data_dir) / FILE).read_text())
    except (OSError, ValueError):
        return {}


def save_secrets(data_dir: str, module: str, values: dict, clear=()) -> None:
    """Guarda los valores no vacíos (vacío = dejar el que había); los de `clear` se quitan."""
    s = load_secrets(data_dir)
    s.setdefault(module, {}).update({k: v for k, v in values.items() if v})
    for k in clear:
        s[module].pop(k, None)
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    f = Path(data_dir) / FILE
    tmp = f.with_name(f".{FILE}.tmp")  # entero o nada: un corte a medias no deja el archivo roto
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(s, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, f)
