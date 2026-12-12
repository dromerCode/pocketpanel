"""«¿Tienes IA local con Ollama?»: mirar si Ollama contesta en el host y añadir sus modelos a la config de OpenCode
del HOME del motor (con copia). El JSON se mezcla aquí, en el contenedor; en el host solo se lee y se escribe."""
import json
import re
import shlex

from . import NAME_RE

DEFAULT_URL = "http://127.0.0.1:11434"
URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?$")
NO = "__NO_OLLAMA__"
MANUAL = "Tu config de OpenCode tiene comentarios o no es JSON normal: añádelo a mano (abajo tienes cómo)."


def clean_url(url: str) -> str:
    u = str(url or "").strip().rstrip("/")
    if not URL_RE.match(u):
        raise ValueError("dirección de Ollama no válida (tipo http://127.0.0.1:11434)")
    return u


def tags_script(url: str) -> str:
    t = shlex.quote(f"{clean_url(url)}/api/tags")
    # wget reintenta 20 veces por defecto: con una IP apagada pasaría del tiempo del SSH en vez de decir «no está»
    return (f"{{ if command -v curl >/dev/null; then curl -fsS -m 5 {t}; else wget -qO- -t 1 -T 5 {t}; fi; }} "
            f"2>/dev/null || echo {NO}")


def parse_tags(out: str) -> list | None:
    try:
        data = json.loads(out or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return None
    names = [m.get("name") for m in data["models"] if isinstance(m, dict)]
    return [n for n in names if isinstance(n, str) and n and NAME_RE.match(n)]


def read_script(home: str) -> str:
    d = shlex.quote(f"{home}/.config/opencode")
    return (f'D={d}; if [ -f "$D/opencode.json" ]; then F="$D/opencode.json"; '
            f'elif [ -f "$D/opencode.jsonc" ]; then F="$D/opencode.jsonc"; else F="$D/opencode.json"; fi; '
            f'echo "PATH:$F"; [ -f "$F" ] && cat "$F"; true')


def parse_read(out: str) -> tuple:
    first, _, rest = (out or "").partition("\n")
    if not first.startswith("PATH:"):
        raise ValueError("no se pudo leer la config de OpenCode")
    return first[len("PATH:"):], rest


def _provider(url: str) -> dict:
    return {"npm": "@ai-sdk/openai-compatible", "name": "Ollama (local)", "options": {"baseURL": f"{url}/v1"},
            "models": {}}


def _check(names) -> list:
    names = [str(n) for n in names]
    for n in names:
        if not n or not NAME_RE.match(n):
            raise ValueError(f"nombre de modelo no válido: {n}")
    return names


def merge(text: str, url: str, names) -> tuple:
    url, names = clean_url(url), _check(names)
    if text.strip():
        try:
            cfg = json.loads(text)
        except ValueError:
            raise ValueError(MANUAL) from None
        if not isinstance(cfg, dict):
            raise ValueError(MANUAL)
    else:
        cfg = {"$schema": "https://opencode.ai/config.json"}
    prov = cfg.setdefault("provider", {})
    if not isinstance(prov, dict):
        raise ValueError(MANUAL)
    o = prov.setdefault("ollama", _provider(url))
    if not isinstance(o, dict):
        raise ValueError(MANUAL)
    o.setdefault("npm", "@ai-sdk/openai-compatible")
    o.setdefault("name", "Ollama (local)")
    if not isinstance(o.setdefault("options", {}), dict) or not isinstance(o.setdefault("models", {}), dict):
        raise ValueError(MANUAL)
    o["options"]["baseURL"] = f"{url}/v1"
    models = o["models"]
    added = [n for n in names if n not in models]
    for n in added:
        models[n] = {"name": n}
    return json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", added


def present(text: str) -> list:
    try:
        return list(((json.loads(text).get("provider") or {}).get("ollama") or {}).get("models") or {})
    except (ValueError, AttributeError):
        return []


def snippet(url: str, names) -> str:
    p = _provider(clean_url(url))
    p["models"] = {n: {"name": n} for n in _check(names)}
    return json.dumps({"provider": {"ollama": p}}, ensure_ascii=False, indent=2)


def write_script(path: str) -> str:
    f = shlex.quote(path)
    return (f'F={f}; mkdir -p "$(dirname "$F")" && {{ [ ! -e "$F" ] || [ -e "$F.bak-pocketpanel" ] || cp -pL "$F" "$F.bak-pocketpanel"; }} && '
            f'T=$(readlink -f "$F" 2>/dev/null || echo "$F") && {{ [ ! -e "$T" ] || cp -p "$T" "$T.pp-tmp"; }} && '
            f'cat > "$T.pp-tmp" && mv "$T.pp-tmp" "$T"')  # cp -p antes: el fichero nuevo guarda los permisos (claves)
