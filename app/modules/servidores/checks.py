import os


async def http_checks(v: dict, http) -> list[dict]:
    """Para que otro panel vea este, tiene que escuchar en la red (por defecto solo en 127.0.0.1)."""
    bind = os.environ.get("PANEL_BIND", "127.0.0.1")
    port = os.environ.get("PANEL_PORT", "9300")
    ok = bind not in ("127.0.0.1", "localhost", "::1")
    return [{"label": "Otros paneles pueden llegar a este", "ok": ok, "level": "warn",
             "detail": "" if ok else f"escucha solo en {bind}:{port}. Para que otro panel lo vea, pon "
                                     "PANEL_BIND=0.0.0.0 (o su IP de la red) en .env y reinicia. Si solo vas a usar "
                                     "este como principal, no hace falta."}]
