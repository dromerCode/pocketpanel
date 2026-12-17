async def http_checks(values, http):
    """Que se llega a Yahoo (curl_cffi aún puede no estar: se usa httpx)."""
    out = []
    try:
        r = await http.get("https://query2.finance.yahoo.com/v8/finance/chart/AAPL", params={"range": "1d"},
                           headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        ok, detail = r.status_code in (200, 429), "" if r.status_code in (200, 429) else f"HTTP {r.status_code}"
    except Exception as e:  # noqa: BLE001
        ok, detail = False, str(e) or type(e).__name__
    out.append({"label": "Llega a Yahoo Finance", "ok": ok, "level": "error", "detail": detail})
    return out
