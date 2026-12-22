"""Cambios de formato de config.yml: se hacen una vez, al arrancar. Reescriben el fichero conservando comentarios y dejan una
copia en <config>.bak-<qué>, o en la carpeta de datos si la del config no se puede escribir o config.yml va montado suelto
(como en Docker: lo que se deje a su lado es del contenedor y se pierde al recrearlo). Si no se puede escribir, el cambio
vale solo en memoria y se vuelve a intentar en el próximo arranque."""
import io
import logging
import os
from pathlib import Path

log = logging.getLogger("pocketpanel.config")


def rewrite(path: Path, data_dir: str, what: str, change) -> None:
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    text = path.read_text()
    data = y.load(text)
    change(data)
    buf = io.StringIO()
    y.dump(data, buf)
    bak = Path(f"{path}.bak-{what}")
    other = Path(data_dir) / bak.name
    if os.path.ismount(path):
        bak, other = other, bak
    try:
        bak.write_text(text)
    except OSError:
        bak = other
        bak.write_text(text)
    bak.chmod(path.stat().st_mode & 0o777)  # la copia no la lee nadie que no pudiera leer el original
    with open(path, "w") as fh:  # in situ: suele ser un bind mount de un fichero
        fh.write(buf.getvalue())
    log.info("config.yml: actualizado al formato nuevo (copia en %s)", bak)


# Lo que eran módulos y ahora son partes fijas (app/base), y si venían activados
WERE_MODULES = {"actions": True, "updates": True, "packages": False, "ntfy": False, "downloads": False}
SECRETS = {"qbittorrent_user": ("qbittorrent", "user"), "qbittorrent_pass": ("qbittorrent", "pass"),
           "sonarr_key": ("sonarr", "key"), "radarr_key": ("radarr", "key")}
WIDTH = {"actions": 4}


def base_parts(path: Path, raw: dict, data_dir: str) -> dict:
    """Descargas, ntfy, Paquetes, Actualizaciones y Acciones dejan de ser módulos: sus direcciones y claves pasan a
    `connections`, sus opciones a lo general y, para que nadie se encuentre la pantalla cambiada, el widget del que
    estuviera apagado queda oculto."""
    from .layout import load_layout, save_layout
    from .secrets import load_secrets, save_secrets
    mods = raw.get("modules")
    if not isinstance(mods, dict) or not set(WERE_MODULES) & set(mods):
        return raw
    old = {n: mods[n] if isinstance(mods.get(n), dict) else {} for n in WERE_MODULES}
    on = {n: old[n].get("enabled", d) is True for n, d in WERE_MODULES.items()}
    top, conns, d = {}, {}, old["downloads"]
    for k in ("qbittorrent", "sonarr", "radarr"):
        if isinstance(d.get(f"{k}_url"), str) and d[f"{k}_url"].strip():
            conns[k] = {"url": d[f"{k}_url"].strip()}
    if conns:
        top["notify_downloads"] = on["downloads"] and d.get("notify_finished", True) is True
        top["notify_arr"] = on["downloads"]
    if isinstance(old["ntfy"].get("server"), str) and old["ntfy"]["server"].strip().rstrip("/") not in ("", "https://ntfy.sh"):
        conns["ntfy"] = {"server": old["ntfy"]["server"].strip()}
    if on["ntfy"] and old["ntfy"].get("notify") is True:
        top["notify_ntfy"] = True
    if not on["updates"]:
        top["updates_at"] = None
    elif "check_at" in old["updates"]:
        top["updates_at"] = old["updates"]["check_at"]
    top = {k: v for k, v in top.items() if k not in raw}
    given = raw.get("connections") if isinstance(raw.get("connections"), dict) else {}
    conns = {**conns, **{k: {**conns.get(k, {}), **v} if isinstance(v, dict) else v for k, v in given.items()}}
    out = {**raw, **top, "modules": {k: v for k, v in mods.items() if k not in WERE_MODULES}}
    if conns:
        out["connections"] = conns

    def change(data) -> None:
        from .config import yaml_safe
        for n in WERE_MODULES:
            data["modules"].pop(n, None)
        at = list(data).index("modules")
        new = {**top, **({"connections": conns} if conns else {})}
        for k, v in new.items():
            if k in data:
                data[k] = yaml_safe(v)
            else:
                data.insert(at, k, yaml_safe(v))
                at += 1
    try:
        saved = load_secrets(data_dir).get("downloads") or {}
        for k, (conn, key) in SECRETS.items():
            if saved.get(k) and not (load_secrets(data_dir).get(conn) or {}).get(key):
                save_secrets(data_dir, conn, {key: saved[k]})
        if saved:
            save_secrets(data_dir, "downloads", {}, clear=set(saved))
        items = load_layout(data_dir)["widgets"]
        new = [{"id": n, "size": WIDTH.get(n, 2), "hidden": not on[n]} for n in ("actions", "packages", "ntfy", "downloads")
               if n not in {it["id"] for it in items} and (not on[n] or n == "actions")]  # Acciones nace oculta
        if new:
            save_layout(data_dir, items + new)
        rewrite(path, data_dir, "conexiones", change)
    except Exception as e:  # noqa: BLE001 — sin poder escribir, vale solo en memoria
        log.warning("config.yml: no se pudo pasar al formato nuevo (%s: %s); vale solo en memoria", type(e).__name__, e)
    return out


def telegram_bot(path: Path, raw: dict, data_dir: str) -> dict:
    """El bot de Telegram era de Bolsa y ahora es una conexión del panel: su chat y su token pasan a `connections`."""
    from .secrets import load_secrets, save_secrets
    mods = raw.get("modules")
    old = mods.get("stocks") if isinstance(mods, dict) else None
    if not isinstance(old, dict) or "telegram_chat" not in old:
        return raw
    conns = raw.get("connections") if isinstance(raw.get("connections"), dict) else {}
    chat = str(old["telegram_chat"] or "").strip()
    new = {**conns, "telegram": {"chat": chat}} if chat and "telegram" not in conns else conns
    out = {**raw, "modules": {**mods, "stocks": {k: v for k, v in old.items() if k != "telegram_chat"}}}
    if new:
        out["connections"] = new

    def change(data) -> None:
        from .config import yaml_safe
        data["modules"]["stocks"].pop("telegram_chat", None)
        if new is conns:
            return
        if isinstance(data.get("connections"), dict):
            data["connections"]["telegram"] = yaml_safe(new["telegram"])
        elif "connections" in data:
            data["connections"] = yaml_safe(new)
        else:
            data.insert(list(data).index("modules"), "connections", yaml_safe(new))
    try:
        token = (load_secrets(data_dir).get("stocks") or {}).get("telegram_token")
        if token:
            if not (load_secrets(data_dir).get("telegram") or {}).get("token"):
                save_secrets(data_dir, "telegram", {"token": token})
            save_secrets(data_dir, "stocks", {}, clear={"telegram_token"})
        rewrite(path, data_dir, "telegram", change)
    except Exception as e:  # noqa: BLE001 — sin poder escribir, vale solo en memoria
        log.warning("config.yml: no se pudo pasar al formato nuevo (%s: %s); vale solo en memoria", type(e).__name__, e)
    return out
