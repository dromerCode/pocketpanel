"""La cartera: posiciones, lista de seguimiento, «Descubrir», gráficas y avisos (Telegram y push)."""
import asyncio
import bisect
import logging
import re
from datetime import datetime, timezone

import httpx

from ...monitor import due_daily
from . import engine as E
from .pngchart import price_chart
from .store import Store, now_iso
from .yahoo import Yahoo, YahooError, unit

log = logging.getLogger("pocketpanel.stocks")

# rango → (periodo de Yahoo, intervalo, quedarse solo con la última sesión)
RANGES = {"dia": ("5d", "15m", True), "semana": ("5d", "60m", False), "mes": ("1mo", "1d", False),
          "anio": ("1y", "1d", False)}
CONF_EMOJI = {"ALTA": "🟢", "MEDIA": "🟠", "BAJA": "🔴"}


class StocksError(Exception):
    """Algo que el usuario tiene que corregir (400)."""


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(v, what: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise StocksError(f"{what} tiene que ser un número") from None
    if x != x or x in (float("inf"), float("-inf")):
        raise StocksError(f"{what} tiene que ser un número")
    return x


def ticker_of(t: str) -> str:
    t = (t or "").strip().upper()
    if not E.TICKER_RE.match(t):
        raise StocksError("ticker no válido")
    return t


class Stocks:
    def __init__(self, opts: dict, data_dir: str, secrets: dict, yahoo: Yahoo | None = None, http=None, tz=None):
        self.opts, self.tz = opts, tz
        self.store = Store(data_dir)
        self.y = yahoo or Yahoo()
        self.http = http or httpx.AsyncClient(timeout=30)
        self.token = secrets.get("telegram_token") or ""
        self.lock = asyncio.Lock()   # una compra/venta a la vez: los JSON se leen y reescriben enteros
        self._digest_day = None

    @property
    def max_positions(self) -> int:
        return self.opts.get("max_positions") or 3

    @property
    def max_crypto(self) -> int:
        v = self.opts.get("max_crypto")
        return 2 if v is None else max(0, v)

    def _limit(self, crypto: bool) -> int:
        """La cripto tiene su propio máximo: las acciones de siempre no le quitan sitio (ni al revés)."""
        return self.max_crypto if crypto else self.max_positions

    def _free(self, holdings: list[dict]) -> dict[bool, bool]:
        """¿Cabe otra posición? Por clase: {False: acciones, True: cripto}."""
        n = {c: sum(1 for h in holdings if E.is_crypto(h) == c) for c in (False, True)}
        return {c: n[c] < self._limit(c) for c in (False, True)}

    def commission(self) -> float:
        try:
            return float(str(self.opts.get("commission") or 0).replace(",", "."))
        except ValueError:
            return 0.0

    async def market(self, t: str) -> dict:
        return await E.market_data(self.y, t)

    async def etf(self, t: str, wait: float | None = 8.0) -> dict | None:
        """Lo que dicen las empresas de un ETF (caché de 6 h). La primera vez son decenas de peticiones: si tarda más de
        `wait` s, la cartera se pinta sin ello y el cálculo sigue solo; a la siguiente recarga ya está."""
        try:
            return await asyncio.wait_for(E.etf_analysis(self.y, t), wait)
        except asyncio.TimeoutError:
            return None
        except Exception as e:  # noqa: BLE001 — sin composición, el ETF se valora solo por su técnica
            log.warning("composición de %s: %s", t, e)
            return None

    # ---------- Cartera ----------

    async def portfolio(self) -> dict:
        hs, ws = self.store.holdings(), self.store.watchlist()
        held = [h["ticker"] for h in hs["holdings"]]
        free = self._free(hs["holdings"])
        watch = [w for w in ws["watchlist"] if w["ticker"] not in held]
        markets = await asyncio.gather(*(self.market(t) for t in held + [w["ticker"] for w in watch]))
        mk = dict(zip(held + [w["ticker"] for w in watch], markets))
        etfs = [t for t, m in mk.items() if m.get("asset") == "etf"]
        an = dict(zip(etfs, await asyncio.gather(*(self.etf(t) for t in etfs))))

        holdings, value = [], 0.0
        for h in hs["holdings"]:
            m = mk[h["ticker"]]
            rec = E.recommend_holding(h, self.store.tracking(h["ticker"]), m)
            if h["ticker"] in an:
                rec = E.with_holdings(rec, an[h["ticker"]])
            row = {**h, "market": m, "recommendation": rec, "etf": an.get(h["ticker"])}
            if "error" not in m:
                # En euros, con el cambio de hoy: lo que de verdad ganas o pierdes (antes solo se miraba en USD)
                row["value_eur"] = round(h["approx_shares"] * m["price"] / m["rate"], 2)
                row["pl_eur"] = round(row["value_eur"] - h["invested_eur"], 2)
                row["pl_pct"] = round(row["pl_eur"] / h["invested_eur"] * 100, 2) if h["invested_eur"] else None
                value += row["value_eur"]
            else:
                value += h["invested_eur"]
            holdings.append(row)
        watchlist = []
        for w in watch:
            m = mk[w["ticker"]]
            rec = E.recommend_watchlist(w, m, free[E.is_crypto(w, m)])
            if w["ticker"] in an:
                rec = E.with_holdings(rec, an[w["ticker"]])
            watchlist.append({**w, "market": m, "recommendation": rec, "etf": an.get(w["ticker"])})
        sold = [{**s, "realized_pl_eur": round(self._proceeds(s) - s.get("invested_eur", 0), 2)} for s in hs["sold"]]
        realized = sum(s["realized_pl_eur"] for s in sold)
        open_ = any(m.get("market_state") == "open" for m in markets)
        n_crypto = sum(1 for h in hs["holdings"] if E.is_crypto(h))
        return {"holdings": holdings, "watchlist": watchlist, "sold": sold[::-1],
                "cash_eur": round(hs.get("cash_eur", 0), 2), "value_eur": round(value, 2),
                "invested_eur": round(sum(h["invested_eur"] for h in hs["holdings"]), 2),
                "realized_pl_eur": round(realized, 2), "max_positions": self.max_positions,
                "positions_free": free[False], "stock_positions": len(held) - n_crypto,
                "crypto_positions": n_crypto, "max_crypto": self.max_crypto, "crypto_free": free[True],
                "market_open": open_, "broker": self.opts.get("broker") or ""}

    @staticmethod
    def _proceeds(s: dict) -> float:
        if s.get("sale_price_eur") and s.get("approx_shares"):
            return s["approx_shares"] * s["sale_price_eur"]
        pl = s.get("realized_pl_pct")
        return s.get("invested_eur", 0) * (1 + pl / 100) if pl is not None else s.get("invested_eur", 0)

    async def set_cash(self, value) -> dict:
        async with self.lock:
            hs = self.store.holdings()
            hs["cash_eur"] = round(_num(value, "el efectivo"), 2)
            hs["updated"] = now_iso()
            self.store.write("holdings.json", hs)
        return {"cash_eur": hs["cash_eur"]}

    async def add_watch(self, ticker: str, low=None, high=None, notes: str = "") -> dict:
        t = ticker_of(ticker)
        async with self.lock:
            hs, ws = self.store.holdings(), self.store.watchlist()
            if t in {h["ticker"] for h in hs["holdings"]}:
                raise StocksError(f"{t} ya está en cartera")
            if t in {w["ticker"] for w in ws["watchlist"]}:
                raise StocksError(f"{t} ya está en seguimiento")
            m = await self.market(t)
            if "error" in m:
                raise StocksError(f"«{t}» no parece un ticker válido ({m['error']})")
            crypto = m.get("asset") == "crypto"
            entry = {"ticker": t, "name": m["name"], "current_price": m["price"], "notes": (notes or "").strip()[:500],
                     "added": now_iso()}
            if m.get("asset") in ("crypto", "etf"):
                entry["asset"] = m["asset"]  # las acciones no lo llevan: así siguen como los JSON de antes
            if low not in (None, "") and high not in (None, ""):
                # La zona se escribe en euros y se guarda en la moneda del valor (como todo lo demás)
                lo, hi = _num(low, "la zona") * m["rate"], _num(high, "la zona") * m["rate"]
                entry.update(entry_zone=sorted([E.rp(lo, crypto), E.rp(hi, crypto)]), zone_source="manual")
            elif zone := E.auto_zone(m):
                entry.update(entry_zone=zone, zone_source="auto (SMA200-SMA50)")
            ws["watchlist"].append(entry)
            ws["updated"] = entry["added"]
            self.store.write("watchlist.json", ws)
        return entry

    async def remove_watch(self, ticker: str) -> None:
        t = ticker_of(ticker)
        async with self.lock:
            ws = self.store.watchlist()
            keep = [w for w in ws["watchlist"] if w["ticker"] != t]
            if len(keep) == len(ws["watchlist"]):
                raise StocksError(f"{t} no estaba en seguimiento")
            ws["watchlist"] = keep
            ws["removed"].append({"ticker": t, "reason": "Quitado desde el panel", "removed": now_iso()})
            self.store.write("watchlist.json", ws)

    async def buy(self, ticker: str, invested_eur, quantity=None) -> dict:
        """Apunta una compra que ya has hecho en tu bróker: aquí no se ejecuta ninguna orden.

        `quantity` (opcional): lo que de verdad recibiste (0,00062 BTC, 3,5 acciones…). Con ella el precio de entrada
        sale de lo que pagaste, con comisiones y diferencial dentro; sin ella se estima con el precio de ahora."""
        t, amount = ticker_of(ticker), _num(invested_eur, "lo invertido")
        if amount <= 0:
            raise StocksError("lo invertido tiene que ser mayor que 0")
        qty = None
        if quantity not in (None, ""):
            qty = _num(str(quantity).replace(",", "."), "la cantidad")
            if qty <= 0:
                raise StocksError("la cantidad tiene que ser mayor que 0")
        async with self.lock:
            hs, ws = self.store.holdings(), self.store.watchlist()
            w = next((x for x in ws["watchlist"] if x["ticker"] == t), None)
            if not w:
                raise StocksError(f"{t} no está en seguimiento")
            m = await self.market(t)
            crypto = E.is_crypto(w, m)
            if not self._free(hs["holdings"])[crypto]:
                n, kind = self._limit(crypto), "posiciones en cripto" if crypto else "posiciones"
                raise StocksError(f"ya tienes {n} {kind}: vende algo antes de comprar {t}")
            if "error" in m:
                raise StocksError(m["error"])
            at = now_iso()
            if qty:
                shares, entry_eur = qty, amount / qty
                entry_native = entry_eur * m["rate"]
            else:
                shares, entry_eur, entry_native = amount * m["rate"] / m["price"], m["price_eur"], m["price"]
            h = {"ticker": t, "name": w.get("name") or m["name"], "exchange": m["exchange"],
                 # Cripto: hasta el satoshi (8 decimales); acciones: como siempre, salvo que digas la cantidad
                 "invested_eur": round(amount, 2), "approx_shares": round(shares, 8 if crypto or qty else 4),
                 "approx_entry_price_eur": E.rp(entry_eur, crypto), "approx_entry_price_usd": E.rp(entry_native, crypto),
                 "currency": m["currency"], "usd_eur_rate": round(m["rate"], 4), "type": "buy", "bought_at": at,
                 "thesis": w.get("notes") or f"Comprado desde seguimiento ({w.get('zone_source') or 'sin zona'})."}
            if m.get("asset") in ("crypto", "etf"):
                h["asset"] = m["asset"]
            hs["holdings"].append(h)
            hs["total_invested_eur"] = round(sum(x["invested_eur"] for x in hs["holdings"]), 2)
            hs["cash_eur"] = round(hs.get("cash_eur", 0) - amount - self.commission(), 2)  # la comisión también sale
            hs["estimated_commissions_eur"] = round(hs.get("estimated_commissions_eur", 0) + self.commission(), 2)
            hs["updated"] = at
            self.store.write("holdings.json", hs)
            ws["watchlist"] = [x for x in ws["watchlist"] if x["ticker"] != t]
            ws["removed"].append({"ticker": t, "reason": f"Comprado: pasó a cartera ({amount} €)", "removed": at})
            self.store.write("watchlist.json", ws)
        return h

    async def sell(self, ticker: str) -> dict:
        """Cierra la posición entera y la guarda en el historial con lo ganado o perdido (en euros)."""
        t = ticker_of(ticker)
        async with self.lock:
            hs = self.store.holdings()
            h = next((x for x in hs["holdings"] if x["ticker"] == t), None)
            if not h:
                raise StocksError(f"{t} no está en cartera")
            m = await self.market(t)
            sale = {**h, "sold_at": now_iso()}
            if "error" not in m:
                entry = h.get("approx_entry_price_usd")
                sale.update(sale_price_usd=m["price"], sale_price_eur=m["price_eur"],
                            realized_pl_pct=round((m["price"] - entry) / entry * 100, 2) if entry else None)
                proceeds = h["approx_shares"] * m["price_eur"]
                sale["realized_pl_eur"] = round(proceeds - h["invested_eur"], 2)
            else:
                proceeds = h["invested_eur"]  # sin precio, al menos no se pierde el dinero de vista
            hs["holdings"] = [x for x in hs["holdings"] if x["ticker"] != t]
            hs["sold"].append(sale)
            hs["total_invested_eur"] = round(sum(x["invested_eur"] for x in hs["holdings"]), 2)
            hs["cash_eur"] = round(hs.get("cash_eur", 0) + proceeds - self.commission(), 2)
            hs["estimated_commissions_eur"] = round(hs.get("estimated_commissions_eur", 0) + self.commission(), 2)
            hs["updated"] = sale["sold_at"]
            self.store.write("holdings.json", hs)
            self._forget_alert(f"holding:{t}")
        return sale

    def _forget_alert(self, key: str) -> None:
        """Si vuelves a comprarlo, el primer aviso no debe compararse con el veredicto de la posición que ya no tienes."""
        state = self.store.read("alerts.json", {})
        if key in state:
            del state[key]
            self.store.write("alerts.json", state)

    # ---------- Descubrir ----------

    def _followed(self) -> set[str]:
        return ({h["ticker"] for h in self.store.holdings()["holdings"]}
                | {w["ticker"] for w in self.store.watchlist()["watchlist"]})

    @staticmethod
    def _top(rows: list[dict], followed: set[str], limit: int) -> tuple[list[dict], bool]:
        """Los `limit` primeros que no tienes ni sigues. Los que sí, si caen antes del corte, van también (marcados con
        `status`): la pantalla no los enseña, pero al dejar de seguirlos o venderlos vuelven a su sitio sin preguntar
        otra vez. Devuelve además si quedaban más fuera."""
        out, n = [], 0
        for i, r in enumerate(rows):
            if n >= limit:
                return out, any(x["ticker"] not in followed for x in rows[i:])
            out.append(r)
            n += r["ticker"] not in followed
        return out, False

    def _mark(self, rows: list[dict]) -> list[dict]:
        held = {h["ticker"] for h in self.store.holdings()["holdings"]}
        watched = {w["ticker"] for w in self.store.watchlist()["watchlist"]}
        for r in rows:
            r["status"] = "held" if r["ticker"] in held else "watched" if r["ticker"] in watched else None
        return rows

    async def _stock_rows(self) -> list[dict]:
        """Las candidatas de «Descubrir» (zona de compra o posible entrada), de mejor a peor. Se miran también las que ya
        tienes o sigues: están en caché por la cartera, y así pueden volver a la lista sin repetir nada."""
        pool = list(E.DISCOVERY_POOL)
        markets = dict(zip(pool, await asyncio.gather(*(self.market(t) for t in pool))))
        # Los fundamentales (la llamada lenta) solo de los que están dentro de su zona: son los únicos que los usan
        in_zone = [t for t, m in markets.items() if "error" not in m and (z := E.auto_zone(m)) and z[0] <= m["price"] <= z[1]]
        vals = dict(zip(in_zone, await asyncio.gather(*(E.valuation(self.y, t) for t in in_zone))))
        picks = []
        for t, m in markets.items():
            rec = E.discover_verdict(m, vals.get(t))
            if rec.get("candidate"):
                picks.append({"ticker": t, "name": E.DISCOVERY_POOL[t], "market": m, "recommendation": rec,
                              "score": E.discover_score(m, rec), "valuation": vals.get(t)})
        picks.sort(key=lambda p: p["score"], reverse=True)
        return picks

    async def discover(self, limit: int = 10) -> dict:
        """Las mejores entradas entre unas 50 grandes empresas, sin las que ya tienes o sigues."""
        followed = self._followed()
        rows = await self._stock_rows()
        picks, more = self._top(rows, followed, max(1, min(20, limit)))
        return {"picks": self._mark(picks), "more": more, "scanned": len(E.DISCOVERY_POOL) - len(followed & set(E.DISCOVERY_POOL)),
                "total_candidates": sum(r["ticker"] not in followed for r in rows)}

    async def remove_holding(self, ticker: str) -> dict:
        """Quita una posición apuntada por error (p. ej. el ETF «BTC» cuando querías Bitcoin) sin apuntar ninguna
        venta: lo invertido vuelve al efectivo. La comisión que se descontó al comprar no se toca."""
        t = ticker_of(ticker)
        async with self.lock:
            hs = self.store.holdings()
            h = next((x for x in hs["holdings"] if x["ticker"] == t), None)
            if not h:
                raise StocksError(f"{t} no está en cartera")
            hs["holdings"] = [x for x in hs["holdings"] if x["ticker"] != t]
            hs["total_invested_eur"] = round(sum(x["invested_eur"] for x in hs["holdings"]), 2)
            hs["cash_eur"] = round(hs.get("cash_eur", 0) + h.get("invested_eur", 0), 2)
            hs.setdefault("removed", []).append({**h, "removed": now_iso(), "reason": "Quitado sin venta (apunte erróneo)"})
            hs["updated"] = now_iso()
            self.store.write("holdings.json", hs)
            self._forget_alert(f"holding:{t}")
        return {"ticker": t, "cash_eur": hs["cash_eur"]}

    # ---------- Buscar ----------

    async def _probe(self, t: str) -> dict | None:
        """¿Existe en Yahoo? Solo la cabecera de 5 días (ligera y en caché), no el año entero con indicadores."""
        try:
            meta = (await self.y.chart(t, "5d", "1d"))["meta"]
        except (YahooError, Exception):  # noqa: BLE001 — si no responde, simplemente no sale como opción
            return None
        return meta if meta.get("currency") and meta.get("regularMarketPrice") else None

    async def search(self, q: str) -> dict:
        """Lo que puede querer decir lo escrito en «Seguir»: BTC es Bitcoin pero también un ETF de bolsa, así que salen
        las dos, la cripto primero y cada una con su etiqueta. «bitcoin» encuentra la moneda por su nombre; «VWCE», «world»
        o «s&p» los ETFs de la lista."""
        q = (q or "").strip()[:40]
        if not q:
            return {"options": [], "ambiguous": False}
        up = q.upper()
        opts: list[dict] = []
        etfs = E.etf_matches(q)
        pairs: list[str] = []
        if E.looks_crypto(up):  # ya viene el par (BTC-EUR): no hay duda
            cry = [up]
        else:
            cry = E.crypto_matches(q)[:4]
            if not cry and not etfs and E.TICKER_RE.match(up) and len(up) <= 10:
                pairs = [f"{up}-EUR", f"{up}-USD"]  # una moneda fuera del top, en euros o si no en dólares
        stock = up if E.TICKER_RE.match(up) and not E.looks_crypto(up) and up not in etfs else None
        # Todo a la vez: las del top ya se conocen; se pregunta por las demás, por el ticker de bolsa y por los pares
        # (en caché 5 min)
        metas = list(await asyncio.gather(*(self._probe(t) if t not in E.CRYPTO_POOL else asyncio.sleep(0) for t in cry),
                                          self._probe(stock) if stock else asyncio.sleep(0),
                                          *(self._probe(p) for p in pairs)))
        pair_metas, metas = metas[len(cry) + 1:], metas[:len(cry) + 1]
        stock_meta = metas[-1]
        if not (stock_meta and stock_meta.get("instrumentType") != "CRYPTOCURRENCY"):
            # La moneda desconocida solo si no hay una acción con ese ticker (META es Meta, no Metadium)
            for pair, meta in zip(pairs, pair_metas):
                if meta and meta.get("instrumentType") == "CRYPTOCURRENCY":
                    cry, metas = [pair], [meta, stock_meta]
                    break
        for t, meta in zip(cry, metas):
            if t in E.CRYPTO_POOL or (meta and meta.get("instrumentType") == "CRYPTOCURRENCY"):
                name = E.CRYPTO_POOL.get(t) or re.sub(r"\s+(EUR|USD)$", "", meta.get("shortName") or t)
                opts.append({"ticker": t, "symbol": E.symbol(t), "name": name, "asset": "crypto", "kind": "Cripto",
                             "exchange": ""})
        if not etfs and stock and not metas[-1] and "." not in up and len(up) <= 6:
            # No existe tal cual: quizá un ETF europeo escrito sin la bolsa (VUSA → VUSA.AS). Se prueba Xetra y Ámsterdam
            for t, meta in zip((f"{up}.DE", f"{up}.AS"), await asyncio.gather(self._probe(f"{up}.DE"), self._probe(f"{up}.AS"))):
                if meta and meta.get("instrumentType") == "ETF":
                    etfs = [t]
                    break
        for t in etfs[:6]:
            name = E.ETF_POOL[t][0] if t in E.ETF_POOL else ((await self._probe(t)) or {}).get("longName") or t
            opts.append({"ticker": t, "symbol": t.split(".")[0], "name": name, "asset": "etf", "kind": "ETF",
                         "exchange": {"DE": "Xetra", "AS": "Ámsterdam", "PA": "París", "MI": "Milán", "L": "Londres"}.get(
                             t.split(".")[-1], "") if "." in t else ""})
        meta = metas[-1]
        if stock and meta and meta.get("instrumentType") != "CRYPTOCURRENCY":
            kind = {"ETF": "ETF", "MUTUALFUND": "Fondo", "INDEX": "Índice"}.get(meta.get("instrumentType"), "Acción")
            opts.append({"ticker": stock, "symbol": stock, "asset": "etf" if kind == "ETF" else "stock", "kind": kind,
                         "name": meta.get("longName") or meta.get("shortName") or stock,
                         "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or ""})
        held = {h["ticker"] for h in self.store.holdings()["holdings"]}
        watched = {w["ticker"] for w in self.store.watchlist()["watchlist"]}
        for o in opts:
            o["status"] = "held" if o["ticker"] in held else "watched" if o["ticker"] in watched else None
        symbols = [o["symbol"] for o in opts]
        return {"options": opts, "ambiguous": len(opts) > 1 and len(set(symbols)) < len(symbols)}

    # ---------- Top ETFs ----------

    async def _etf_rows(self) -> list[dict]:
        pool = list(E.ETF_POOL)
        markets, analyses = await asyncio.gather(asyncio.gather(*(self.market(t) for t in pool)),
                                                 asyncio.gather(*(self.etf(t, None) for t in pool)))
        rows = []
        for t, m, an in zip(pool, markets, analyses):
            rec = E.etf_verdict(m, an)
            rows.append({"ticker": t, "name": E.ETF_POOL[t][0], "market": m, "recommendation": rec, "etf": an,
                         "score": E.etf_score(rec, an)})
        rows.sort(key=lambda r: r["score"], reverse=True)
        return rows

    async def etf_top(self, limit: int = 10) -> dict:
        """Los ETFs de la lista que no tienes ni sigues, de mejor a peor momento de entrada según su técnica y la de sus
        principales empresas. La primera vez tarda (las empresas de 16 fondos); luego, caché de 6 h."""
        followed = self._followed()
        rows, more = self._top(await self._etf_rows(), followed, max(1, min(len(E.ETF_POOL), limit)))
        return {"etfs": self._mark(rows), "more": more, "pool": len(E.ETF_POOL)}

    # ---------- Top cripto ----------

    async def crypto_top(self, limit: int = 10) -> dict:
        """Las mayores criptomonedas (sin estables) que no tienes ni sigues, con su precio y veredicto técnico. Un top 10
        sigue enseñando 10: si sigues Bitcoin, entra la 11.ª."""
        limit = max(1, min(20, limit))
        followed = self._followed()
        caps = await E.crypto_caps(self.y)  # una sola petición para todo el pool
        pool = sorted(E.CRYPTO_POOL, key=lambda t: -caps.get(t, 0)) if caps else list(E.CRYPTO_POOL)
        top, more = self._top([{"ticker": t} for t in pool], followed, limit)
        top = [r["ticker"] for r in top]  # solo se piden las velas de las que se van a enseñar
        markets = await asyncio.gather(*(self.market(t) for t in top))
        coins = [{"ticker": t, "name": E.CRYPTO_POOL[t], "rank": pool.index(t) + 1, "market": m,
                  "recommendation": E.discover_verdict(m, None), "market_cap_eur": round(caps[t]) if t in caps else None}
                 for t, m in zip(top, markets)]
        return {"coins": self._mark(coins), "more": more, "pool": len(pool), "by_cap": bool(caps)}

    async def _crypto_rows(self) -> list[dict]:
        pool = [t for t in E.CRYPTO_POOL if not E.is_stable(t)]
        markets = await asyncio.gather(*(self.market(t) for t in pool))
        return [{"ticker": t, "name": E.CRYPTO_POOL[t], "market": m, "recommendation": E.discover_verdict(m, None)}
                for t, m in zip(pool, markets)]

    # ---------- Mejores entradas ahora (las tres juntas) ----------

    KINDS = ("stock", "etf", "crypto")
    BEST_WAIT = 45  # s: lo que tarde más se avisa como pendiente (lo que estaba pidiendo sigue y queda en caché)

    async def best(self, kinds=KINDS, per_kind: int = 5) -> dict:
        """Solo las candidatas de verdad (zona de compra o posible entrada) de acciones, ETFs y cripto, con una
        puntuación común (E.entry_score) y como mucho `per_kind` de cada tipo que no tengas ni sigas. Cada tipo va por
        su lado: si uno falla o tarda, salen los demás y se dice cuál falta. La pantalla pide cada tipo por separado
        para ir pintando lo que llega."""
        kinds = [k for k in self.KINDS if k in kinds]
        followed = self._followed()
        rows_of = {"stock": self._stock_rows, "etf": self._etf_rows, "crypto": self._crypto_rows}

        async def one(kind):
            try:
                return kind, await asyncio.wait_for(rows_of[kind](), self.BEST_WAIT), None
            except asyncio.TimeoutError:
                return kind, [], "tarda demasiado: prueba otra vez en un momento"
            except Exception as e:  # noqa: BLE001 — un tipo que falla no tumba a los demás
                log.warning("mejores entradas (%s): %s", kind, e)
                return kind, [], str(e) or e.__class__.__name__

        items, missing, scanned = [], [], {}
        for kind, rows, err in await asyncio.gather(*(one(k) for k in kinds)):
            if err:
                missing.append({"kind": kind, "error": err})
                continue
            scanned[kind] = len(rows) if kind != "stock" else len(E.DISCOVERY_POOL)
            cands = []
            for r in rows:
                rec, m = r["recommendation"], r["market"]
                if rec.get("verdict") not in E.ENTRY or "error" in m:
                    continue
                val, an = r.get("valuation"), r.get("etf")
                cands.append({"ticker": r["ticker"], "name": r["name"], "kind": kind, "market": m, "recommendation": rec,
                              "etf": an, "score": E.entry_score(kind, m, rec, val, an),
                              "why": E.entry_why(kind, m, rec, val, an)})
            cands.sort(key=lambda c: c["score"], reverse=True)
            # Las que sigues van también, para que vuelvan si las dejas; de las demás, las `per_kind` primeras y una de
            # reserva por si sigues alguna desde la lista
            picked, n = [], 0
            for c in cands:
                if c["ticker"] in followed:
                    picked.append(c)
                elif n < per_kind + 1:
                    picked.append(c)
                    n += 1
            items += picked
        items.sort(key=lambda c: c["score"], reverse=True)
        return {"items": self._mark(items), "per_kind": per_kind, "missing": missing, "scanned": scanned}

    # ---------- Gráficas ----------

    async def series(self, t: str, range_: str) -> tuple[list[int], list[float], dict]:
        period, interval, last_day = RANGES[range_]
        d = await self.y.chart(t, period, interval)
        ts, cs = d["t"], d["c"]
        if last_day and ts:
            if d["meta"].get("instrumentType") == "CRYPTOCURRENCY":
                # Sin sesiones: «Día» son las últimas 24 h (a las 00:30 la «sesión» de hoy tendría media hora)
                keep = [i for i, x in enumerate(ts) if x > ts[-1] - 86400]
            else:
                off = d["meta"].get("gmtoffset") or 0
                day = (ts[-1] + off) // 86400  # la última sesión, en la hora de ese mercado
                keep = [i for i, x in enumerate(ts) if (x + off) // 86400 == day]
            ts, cs = [ts[i] for i in keep], [cs[i] for i in keep]
        return ts, cs, d["meta"]

    async def charts(self, tickers: list[str], range_: str) -> dict:
        async def one(t):
            try:
                ts, cs, meta = await self.series(t, range_)
                rate = await self.y.eur_rate(meta.get("currency") or "USD")
            except YahooError:
                return t, {"labels": [], "prices": []}
            # 4 decimales bastan para una acción; una moneda de 0,000003 € necesita cifras significativas
            r = (lambda v: round(v, 4)) if meta.get("instrumentType") != "CRYPTOCURRENCY" else (lambda v: float(f"{v:.6g}"))
            return t, {"labels": [_iso(x) for x in ts], "prices": [r(c / rate) for c in cs]}
        return dict(await asyncio.gather(*(one(t) for t in tickers)))

    async def history(self, range_: str) -> dict:
        """Lo que valían tus posiciones actuales a lo largo del rango, en euros (con el cambio de cada momento)."""
        hs = self.store.holdings()["holdings"]
        lines, crypto = [], False
        for h in hs:
            try:
                ts, cs, meta = await self.series(h["ticker"], range_)
            except YahooError:
                continue
            crypto |= meta.get("instrumentType") == "CRYPTOCURRENCY"
            # El cambio de cada momento, de la moneda principal (9000 GBp = 90 £: el cambio de la libra, por 100)
            cur, k = unit(meta.get("currency") or "USD")
            if (cur != "EUR" or k != 1) and ts:
                fts, fcs = [], []
                if cur != "EUR":
                    try:
                        fts, fcs, _ = await self.series(f"EUR{cur}=X", range_)
                    except YahooError:
                        pass
                if fts:
                    cs = [c / (k * fcs[_nearest(fts, x)]) for x, c in zip(ts, cs)]
                else:
                    rate = await self.y.eur_rate(meta.get("currency") or "USD")
                    cs = [c / rate for c in cs]
            if ts:
                lines.append((ts, [c * h["approx_shares"] for c in cs]))
        if not lines:
            return {"labels": [], "values_eur": [], "buy_dates": []}
        stamps = sorted({x for ts, _ in lines for x in ts})
        if crypto and RANGES[range_][2]:
            # «Día» con cripto: las últimas 24 h. Un sábado, la sesión del viernes de las acciones quedaría delante
            # con un hueco enorme; así las acciones van planas con su último cierre y la cripto se mueve
            stamps = [s for s in stamps if s > stamps[-1] - 86400]
        total = [0.0] * len(stamps)
        for ts, vs in lines:  # cada valor arrastra su último precio donde no tiene vela (y el primero al inicio)
            j = 0
            for i, s in enumerate(stamps):
                while j + 1 < len(ts) and ts[j + 1] <= s:
                    j += 1
                total[i] += vs[j]
        return {"labels": [_iso(s) for s in stamps], "values_eur": [round(v, 2) for v in total],
                "buy_dates": [h["bought_at"] for h in hs if h.get("bought_at")]}

    # ---------- Avisos ----------

    async def _telegram(self, method: str, **kw) -> None:
        r = await self.http.post(f"https://api.telegram.org/bot{self.token}/{method}", **kw)
        if r.status_code != 200:
            raise RuntimeError(f"Telegram {method}: HTTP {r.status_code} {r.text[:200]}")

    async def notify(self, caption: str, ticker: str | None = None, zone=None, entry=None) -> None:
        """Mensaje a Telegram, con la gráfica del último mes si se puede. Sin Telegram configurado no hace nada."""
        chat = str(self.opts.get("telegram_chat") or "").strip()
        if not (self.token and chat):
            return
        png = None
        if ticker:
            try:
                _, cs, meta = await self.series(ticker, "mes")
                png = await asyncio.to_thread(price_chart, cs, zone, entry)
            except Exception as e:  # noqa: BLE001 — sin gráfica se manda el texto igual
                log.warning("gráfica de %s: %s", ticker, e)
        if png:
            try:
                await self._telegram("sendPhoto", data={"chat_id": chat, "caption": caption[:1000], "parse_mode": "HTML"},
                                     files={"photo": ("chart.png", png, "image/png")})
                return
            except Exception as e:  # noqa: BLE001
                log.warning("foto a Telegram: %s", e)
        await self._telegram("sendMessage", json={"chat_id": chat, "text": caption, "parse_mode": "HTML"})

    @staticmethod
    def caption(t: str, rec: dict, m: dict) -> str:
        lines = [f"{CONF_EMOJI.get(rec['confidence'], '⚪')} <b>{t}</b> — {rec['verdict']} ({rec['confidence']})",
                 _esc(rec["reason"]), f"Precio: {E.eur(m['price'], m['rate'])}"]
        e = m.get("earnings")
        if e and 0 <= e["days_until"] <= 10:
            lines.append(f"📅 Resultados en {e['days_until']} días ({e['date']})")
        return "\n".join(lines)

    async def _verdicts(self):
        """(clave, ticker, recomendación, mercado, zona, precio de compra) de cada posición y cada seguido."""
        hs, ws = self.store.holdings(), self.store.watchlist()
        held = {h["ticker"] for h in hs["holdings"]}
        free = self._free(hs["holdings"])
        for h in hs["holdings"]:
            m = await self.market(h["ticker"])
            rec = E.recommend_holding(h, self.store.tracking(h["ticker"]), m)
            if m.get("asset") == "etf":  # en segundo plano no se analizan sus empresas: solo lo que ya esté en caché
                rec = E.with_holdings(rec, await E.etf_analysis(self.y, h["ticker"], cached_only=True))
            yield f"holding:{h['ticker']}", h["ticker"], rec, m, None, h.get("approx_entry_price_usd")
        for w in ws["watchlist"]:
            if w["ticker"] not in held:
                m = await self.market(w["ticker"])
                rec = E.recommend_watchlist(w, m, free[E.is_crypto(w, m)])
                if m.get("asset") == "etf":
                    rec = E.with_holdings(rec, await E.etf_analysis(self.y, w["ticker"], cached_only=True))
                yield f"watch:{w['ticker']}", w["ticker"], rec, m, w.get("entry_zone"), None

    async def check_changes(self) -> list[tuple[str, str]]:
        """Avisa solo cuando cambia el veredicto de algo desde la última vez. Devuelve los avisos para el push."""
        state, notes = self.store.read("alerts.json", {}), []
        async for key, t, rec, m, zone, entry in self._verdicts():
            if "error" in m:
                continue
            prev = state.get(key)
            if prev is not None and prev != rec["verdict"]:
                notes.append((f"{t}: {rec['verdict']} — {rec['reason']}", "/#stocks"))
                try:
                    await self.notify(self.caption(t, rec, m), t, zone, entry)
                except Exception as e:  # noqa: BLE001
                    log.warning("aviso de %s: %s", t, e)
            state[key] = rec["verdict"]
        self.store.write("alerts.json", state)
        return notes

    async def digest(self) -> int:
        """El resumen diario: una foto por valor, cambie o no (por si un día no abres el panel)."""
        n = 0
        async for _, t, rec, m, zone, entry in self._verdicts():
            await self.notify(self.caption(t, rec, m) if "error" not in m else f"⚪ {t}: sin datos", t, zone, entry)
            n += 1
        return n

    async def tick(self, n: int, now: float) -> list:
        """Lo llama el monitor cada 30 s."""
        notes = []
        every = max(5, self.opts.get("alert_every") or 30) * 2  # en vueltas de 30 s
        if self.opts.get("alerts", True) and n % every == 0:
            notes += await self.check_changes()
        at = self.opts.get("digest_at")
        local = datetime.fromtimestamp(now, self.tz)
        if due_daily(local, at, self._digest_day or self.store.read("digest.json", {}).get("day")):
            self._digest_day = local.strftime("%Y-%m-%d")
            self.store.write("digest.json", {"day": self._digest_day})
            await self.digest()
        return notes


def _nearest(ts: list[int], x: int) -> int:
    i = bisect.bisect_left(ts, x)
    if i == 0:
        return 0
    if i >= len(ts):
        return len(ts) - 1
    return i if ts[i] - x < x - ts[i - 1] else i - 1


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
