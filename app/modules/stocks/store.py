"""Los datos de la cartera: los mismos JSON que usaba el portfolio de antes, en data/stocks/.

holdings.json (posiciones, ventas y efectivo), watchlist.json, <ticker>_tracking.json (opcional: objetivo y stop
manual de un valor) y alerts.json (el último veredicto avisado de cada uno)."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .yahoo import SUBUNITS

# Antes de saber que Londres cotiza en peniques, las compras allí se apuntaban con el cambio de la libra (≈0,85) en vez
# del del penique (≈85): participaciones 100 veces menos y precio de entrada en € 100 veces más. Un cambio guardado por
# debajo de esto solo puede ser de aquel error (el bueno es 100 veces mayor y estos cambios no se mueven tanto).
OLD_SUBUNIT_RATE = {"GBP": 10.0, "ZAR": 200.0, "ILS": 40.0}
# Las bolsas que cotizan en centésimas (ver SUBUNITS). El seguimiento no guarda la moneda: se mira por el sufijo.
SUBUNIT_SUFFIXES = {".L": "GBp", ".JO": "ZAc", ".TA": "ILA"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, data_dir: str):
        self.dir = Path(data_dir) / "stocks"

    def read(self, name: str, default=None):
        try:
            return json.loads((self.dir / name).read_text())
        except (OSError, ValueError):
            return default

    def write(self, name: str, data) -> None:
        """Escribe en un temporal y lo cambia de golpe: un corte a medias no deja el JSON roto."""
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{name}.tmp"
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        os.replace(tmp, self.dir / name)

    def holdings(self) -> dict:
        h = self.read("holdings.json", None) or {}
        h.setdefault("holdings", [])
        h.setdefault("sold", [])
        h.setdefault("cash_eur", 0)
        if fix_subunits(h):
            self.write("holdings.json", h)
        return h

    def watchlist(self) -> dict:
        w = self.read("watchlist.json", None) or {}
        w.setdefault("watchlist", [])
        w.setdefault("removed", [])
        if fix_watch_subunits(w):
            self.write("watchlist.json", w)
        return w

    def tracking(self, ticker: str) -> dict | None:
        return self.read(f"{ticker.lower()}_tracking.json")


def fix_subunits(hs: dict) -> bool:
    """Corrige, una sola vez, las posiciones abiertas en peniques (o centavos, agorot) que se apuntaron con el cambio
    de la moneda principal: participaciones ×100, precio de entrada en € ÷100 y el cambio guardado ×100. Lo invertido
    no cambia (es lo que pagaste). Es idempotente: ya corregida, su cambio queda por encima del umbral. Las ventas ya
    cerradas no se tocan: compra y venta llevaban el mismo error y se anulaba. Devuelve si cambió algo."""
    changed = False
    for h in hs.get("holdings", []):
        major = SUBUNITS.get(h.get("currency"))
        rate = h.get("usd_eur_rate")
        if not major or not isinstance(rate, (int, float)) or not 0 < rate < OLD_SUBUNIT_RATE[major]:
            continue
        h["approx_shares"] = round(h["approx_shares"] * 100, 4)
        if isinstance(h.get("approx_entry_price_eur"), (int, float)):
            h["approx_entry_price_eur"] = round(h["approx_entry_price_eur"] / 100, 2)
        h["usd_eur_rate"] = round(rate * 100, 4)
        h["fixed"] = f"{now_iso()}: cotiza en {h['currency']} (centésimas de {major}); corregidas participaciones y precio en €"
        changed = True
    return changed


def fix_watch_subunits(ws: dict) -> bool:
    """Lo mismo para las zonas de entrada escritas a mano: se guardaron como euros × cambio de la libra (≈0,85) cuando
    el precio ya venía en peniques (≈85 por euro), así que quedaron 100 veces por debajo. Se reconocen porque caen muy
    lejos del precio que tenía el valor al seguirlo (una zona bien puesta nunca está a 1/20 de él); las automáticas
    salen de las medias, ya en peniques, y no se tocan. Idempotente. Devuelve si cambió algo."""
    changed = False
    for w in ws.get("watchlist", []):
        t, zone, price = w.get("ticker") or "", w.get("entry_zone"), w.get("current_price")
        if (w.get("zone_source") != "manual" or "fixed" in w or not any(t.endswith(s) for s in SUBUNIT_SUFFIXES)
                or not isinstance(price, (int, float)) or not isinstance(zone, list) or len(zone) != 2
                or not all(isinstance(z, (int, float)) and z > 0 for z in zone) or max(zone) * 20 >= price):
            continue
        cur = next(c for s, c in SUBUNIT_SUFFIXES.items() if t.endswith(s))
        w["entry_zone"] = [round(z * 100, 2) for z in zone]
        w["fixed"] = f"{now_iso()}: cotiza en {cur} (centésimas de {SUBUNITS[cur]}); corregida la zona de entrada"
        changed = True
    return changed
