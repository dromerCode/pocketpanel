"""Módulo de bolsa: indicadores, reglas, cartera (compras, ventas, efectivo) y avisos, con un Yahoo de mentira."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.config import load_config
from app.main import create_app
from app.modules.stocks import engine as E
from app.modules.stocks import indicators as I
from app.modules.stocks import portfolio as P
from app.modules.stocks.pngchart import price_chart
from app.telegram import Telegram
from app.modules.stocks.yahoo import Yahoo, YahooError, YahooNoData, unit
from tests.test_modules import ReadyDeps

DAY = 86400


class NoNet:
    def __init__(self):
        self.calls = []

    async def get(self, url, *a, **kw):
        self.calls.append(url)
        raise OSError("sin red en los tests")


class FakeYahoo(Yahoo):
    """Series inventadas: `prices[ticker]` es la lista de cierres diarios (la última es el precio de ahora).
    Los «XXX-EUR»/«XXX-USD» son cripto, como en Yahoo: instrumentType CRYPTOCURRENCY y la moneda del par."""
    def __init__(self, prices, currency=None, rate=1.10, caps=None, step=DAY, kinds=None, holdings=None):
        super().__init__(session=NoNet())
        self.prices, self.currency, self.rate, self.caps, self.step = prices, currency or {}, rate, caps, step
        self.kinds = kinds or {}  # instrumentType de las que no son cripto (ETF…); sin él, como antes, ninguno
        self.holdings = holdings or {}  # ETF → [(símbolo, nombre, peso 0-1)], lo que daría topHoldings
        self.summaries = []
        self.flaky = set()  # tickers con los que Yahoo falla de momento (429): ni velas ni fundamentales

    async def chart(self, ticker, range_, interval, ttl=0):
        if ticker in self.flaky:
            raise YahooError("Yahoo pide esperar (429)")
        if ticker.startswith("EUR"):
            cs = [self.rate] * 30
        elif ticker not in self.prices:
            raise YahooNoData("no existe")  # como Yahoo: 404
        else:
            cs = self.prices[ticker]
        t0 = 1_700_000_000
        crypto = E.looks_crypto(ticker)
        meta = {"currency": ticker.rsplit("-", 1)[1] if crypto else self.currency.get(ticker, "USD"),
                "regularMarketPrice": cs[-1] if cs else None, "fullExchangeName": "CCC" if crypto else "NasdaqGS",
                "shortName": f"{ticker.split('-')[0]} {ticker.rsplit('-', 1)[1]}" if crypto else f"{ticker} Inc."}
        if crypto:
            meta["instrumentType"] = "CRYPTOCURRENCY"
        elif ticker in self.kinds:
            meta["instrumentType"] = self.kinds[ticker]
        return {"meta": meta, "t": [t0 + i * self.step for i in range(len(cs))], "o": cs, "h": [c * 1.01 for c in cs],
                "l": [c * 0.99 for c in cs], "c": cs}

    async def quotes(self, symbols, ttl):
        if self.caps is None:
            raise YahooError("sin cotizaciones")
        return {t: {"symbol": t, "marketCap": c, "currency": t.rsplit("-", 1)[1]} for t, c in self.caps.items()}

    async def summary(self, ticker, modules, ttl):
        self.summaries.append(ticker)
        if ticker in self.flaky:
            raise YahooError("Yahoo pide esperar (429)")
        if "topHoldings" in modules:
            if ticker not in self.holdings:
                raise YahooNoData("sin fundamentales")
            return {"topHoldings": {"holdings": [{"symbol": s_, "holdingName": n, "holdingPercent": {"raw": w}}
                                                 for s_, n, w in self.holdings[ticker]]}}
        if "calendarEvents" in modules:
            return {"calendarEvents": {"earnings": {"earningsDate": []}}}
        return {"financialData": {"recommendationKey": "buy", "targetMeanPrice": {"raw": 200}},
                "defaultKeyStatistics": {"pegRatio": {"raw": 1.1}}}

    async def eur_rate(self, currency):
        cur, k = unit(currency)  # en peniques, 100 veces el cambio de la libra (como la de verdad)
        return k * (1.0 if cur == "EUR" else self.rate)


def rising(n=260, start=100.0, step=0.2):
    return [start + i * step for i in range(n)]


def falling_then(n=260):
    """Tendencia alcista larga y un retroceso fuerte al final: precio entre la media de 200 y la de 50."""
    xs = [100 + i * 0.5 for i in range(n - 15)]
    return xs + [xs[-1] - 3 * (i + 1) for i in range(15)]


# ---------- Indicadores (mismas fórmulas que pandas) ----------

def test_indicators():
    assert I.sma([1, 2, 3, 4], 2) == 3.5 and I.sma([1], 2) is None
    assert I.ema([1, 2, 3], 2) == [1, 1 + 2 / 3, (1 + 2 / 3) / 3 + 2 * 3 / 3]
    assert I.rsi(rising(30)) == 100.0
    assert I.rsi([10, 9, 8, 7]) == 0.0
    assert I.macd(rising(60)) == (True, False)       # subida constante: MACD alcista, sin cruces
    assert I.macd(rising(60) + [80.0] * 3)[1] is True  # caída brusca: cambia de signo
    assert I.bollinger_pct([1.0] * 20, 1.0) is None  # sin anchura no hay bandas
    assert round(I.bollinger_pct(list(range(20)), 9.5)) == 50
    assert I.atr([2.0] * 14, [1.0] * 14, [1.5] * 14) == 1.0


# ---------- Reglas ----------

def market(**kw):
    m = {"price": 100.0, "rate": 1.1, "rsi14": 50, "bb_pct": 50, "trend": "alcista", "sma50": 110, "sma200": 90,
         "macd_bullish": True, "atr_stop_pct": None, "change_5d_pct": 0, "market_state": "open"}
    return {**m, **kw}


def test_holding_rules():
    h = {"approx_entry_price_usd": 100.0}
    assert E.recommend_holding(h, None, market(price=80))["verdict"] == "VENDER"  # -20 % con stop manual -15 %
    assert E.recommend_holding(h, None, market(price=90, atr_stop_pct=-8))["verdict"] == "VENDER"
    assert E.recommend_holding(h, {"target": 120}, market(price=125))["verdict"] == "CONSIDERAR VENTA PARCIAL"
    spike = E.recommend_holding(h, None, market(price=110, change_5d_pct=18, rsi14=72))
    assert spike["verdict"] == "CONSIDERAR VENTA PARCIAL" and spike["confidence"] == "ALTA"
    assert E.recommend_holding(h, None, market(trend="bajista", rsi14=35, macd_bullish=False))["verdict"] == "VIGILAR"
    assert E.recommend_holding(h, None, market())["verdict"] == "MANTENER"
    assert E.recommend_holding(h, None, {"error": "x"})["verdict"] == "SIN DATOS"


def test_watchlist_rules():
    w = {"entry_zone": [90, 105], "zone_source": "manual"}
    assert E.recommend_watchlist(w, market(), True)["verdict"] == "ZONA DE COMPRA"
    assert E.recommend_watchlist(w, market(rsi14=35), True)["confidence"] == "ALTA"
    assert E.recommend_watchlist(w, market(price=80), True)["verdict"] == "POR DEBAJO DE ZONA"
    assert E.recommend_watchlist(w, market(price=120), True)["verdict"] == "ESPERAR"
    assert E.recommend_watchlist(w, market(), False)["verdict"] == "CARTERA LLENA"
    assert E.recommend_watchlist({}, market(), True)["verdict"] == "SIN ZONA"


def test_discover_needs_valuation_for_buy_zone():
    m = market()  # dentro de la zona automática 90-110
    assert E.discover_verdict(m, {"rating": "buy"})["verdict"] == "ZONA DE COMPRA"
    assert E.discover_verdict(m, {"rating": "hold"})["verdict"] == "MOMENTUM ALCISTA"
    assert E.discover_verdict(market(rsi14=35), None)["verdict"] == "POSIBLE ENTRADA"
    hi = E.discover_score(m, {"verdict": "ZONA DE COMPRA", "confidence": "ALTA"})
    lo = E.discover_score(m, {"verdict": "POSIBLE ENTRADA", "confidence": "MEDIA"})
    assert hi > lo


def test_pullback_needs_price_near_sma200():
    near = market(price=85, rsi14=35)  # media de 50 sobre la de 200 (110 > 90); el precio, un 6 % por debajo
    assert E.discover_verdict(near, None)["verdict"] == "POSIBLE ENTRADA"
    far = market(price=79, rsi14=35)  # un 12 % por debajo: no es un retroceso en tendencia alcista
    rec = E.discover_verdict(far, None)
    assert rec["verdict"] not in ("POSIBLE ENTRADA", "MOMENTUM ALCISTA") and "12 % por debajo" in rec["detail"][0]
    assert E.discover_verdict(market(price=79, rsi14=35, asset="crypto"), None)["verdict"] == "NEUTRAL"
    assert E.etf_verdict(market(price=79, rsi14=35, asset="etf"), None)["verdict"] == "NEUTRAL"


def test_market_open_uses_yahoo_session_hours():
    meta = {"currentTradingPeriod": {"regular": {"start": 100, "end": 200}}}
    assert E.market_open(meta, 150) and not E.market_open(meta, 250) and not E.market_open({}, 150)


# ---------- Cartera ----------

def stocks(tmp_path, prices, **kw):
    return P.Stocks({"max_positions": 2, "commission": "1"}, str(tmp_path), {}, yahoo=FakeYahoo(prices, **kw))


def test_market_data_and_eur(tmp_path):
    st = stocks(tmp_path, {"AAA": rising()})
    m = asyncio.run(st.market("AAA"))
    assert m["price"] == round(rising()[-1], 2) and m["price_eur"] == round(rising()[-1] / 1.10, 2)
    assert m["trend"] == "alcista" and m["currency"] == "USD" and m["name"] == "AAA Inc."
    assert "error" in asyncio.run(st.market("NOPE"))


def test_watch_buy_sell_flow(tmp_path):
    st = stocks(tmp_path, {"AAA": rising(), "BBB": falling_then()})
    asyncio.run(st.set_cash(500))
    e = asyncio.run(st.add_watch("aaa", low=90, high=100))
    assert e["ticker"] == "AAA" and e["zone_source"] == "manual"
    assert e["entry_zone"] == [round(90 * 1.10, 2), round(100 * 1.10, 2)]  # escrita en €, guardada en USD
    auto = asyncio.run(st.add_watch("BBB"))
    assert auto["zone_source"].startswith("auto") and len(auto["entry_zone"]) == 2
    with pytest.raises(P.StocksError, match="ya está en seguimiento"):
        asyncio.run(st.add_watch("AAA"))
    with pytest.raises(P.StocksError, match="no parece un ticker"):
        asyncio.run(st.add_watch("NOPE"))
    with pytest.raises(P.StocksError, match="ticker no válido"):
        asyncio.run(st.add_watch("<script>"))

    h = asyncio.run(st.buy("AAA", 100))
    assert h["invested_eur"] == 100 and h["approx_shares"] == round(100 * 1.10 / rising()[-1], 4)
    hs = st.store.holdings()
    assert hs["cash_eur"] == 399.0  # 500 - 100 - 1 de comisión
    assert [w["ticker"] for w in st.store.watchlist()["watchlist"]] == ["BBB"]

    p = asyncio.run(st.portfolio())
    assert [x["ticker"] for x in p["holdings"]] == ["AAA"] and p["holdings"][0]["pl_eur"] == pytest.approx(0, abs=0.1)

    st.y.rate = 1.0  # el euro cae frente al dólar: misma cotización, más euros
    st.y._cache.clear()
    sale = asyncio.run(st.sell("AAA"))
    assert sale["realized_pl_pct"] == 0
    assert sale["realized_pl_eur"] == pytest.approx(10, abs=0.1)  # +10 % solo por el cambio (antes no se veía)
    hs = st.store.holdings()
    assert hs["holdings"] == [] and hs["sold"][0]["ticker"] == "AAA"
    assert hs["cash_eur"] == pytest.approx(399 + 110 - 1, abs=0.1)
    assert asyncio.run(st.portfolio())["realized_pl_eur"] == pytest.approx(10, abs=0.1)


def test_max_positions(tmp_path):
    st = stocks(tmp_path, {t: rising() for t in ("A", "B", "C")})
    for t in ("A", "B", "C"):
        asyncio.run(st.add_watch(t))
    asyncio.run(st.buy("A", 10))
    asyncio.run(st.buy("B", 10))
    with pytest.raises(P.StocksError, match="ya tienes 2 posiciones"):
        asyncio.run(st.buy("C", 10))
    assert asyncio.run(st.portfolio())["watchlist"][0]["recommendation"]["verdict"] == "CARTERA LLENA"


def test_reads_old_portfolio_files(tmp_path):
    # Los JSON del portfolio de antes, tal cual
    (tmp_path / "stocks").mkdir()
    (tmp_path / "stocks" / "holdings.json").write_text(json.dumps({"holdings": [
        {"ticker": "AAA", "invested_eur": 100, "approx_shares": 1, "approx_entry_price_usd": 110, "bought_at": "2026-01-01T00:00:00Z"}],
        "sold": [{"ticker": "OLD", "invested_eur": 100, "realized_pl_pct": 20}], "cash_eur": 5}))
    (tmp_path / "stocks" / "aaa_tracking.json").write_text(json.dumps({"target": 1}))
    p = asyncio.run(stocks(tmp_path, {"AAA": rising()}).portfolio())
    assert p["holdings"][0]["recommendation"]["verdict"] == "CONSIDERAR VENTA PARCIAL"  # objetivo del tracking
    assert p["realized_pl_eur"] == 20 and p["cash_eur"] == 5


def test_history_sums_positions_in_eur(tmp_path):
    st = stocks(tmp_path, {"AAA": [10.0] * 30, "BBB": [20.0] * 30}, rate=2.0)
    st.store.write("holdings.json", {"holdings": [{"ticker": "AAA", "approx_shares": 1, "invested_eur": 5},
                                                  {"ticker": "BBB", "approx_shares": 2, "invested_eur": 20}]})
    h = asyncio.run(st.history("mes"))
    assert set(h["values_eur"]) == {(10 + 40) / 2}
    assert h["labels"][0].endswith("Z")


# ---------- Avisos ----------

class FakeHTTP:
    def __init__(self):
        self.sent = []

    async def post(self, url, **kw):
        self.sent.append((url.rsplit("/", 1)[1], kw))

        class R:
            status_code = 200
            text = "{}"
        return R()


def test_alerts_only_on_change(tmp_path):
    http = FakeHTTP()
    st = P.Stocks({"max_positions": 3}, str(tmp_path), Telegram("T", "42", http), yahoo=FakeYahoo({"AAA": rising()}))
    asyncio.run(st.add_watch("AAA", low=1, high=2))
    assert asyncio.run(st.check_changes()) == []  # la primera vez solo se apunta
    assert asyncio.run(st.check_changes()) == []
    st.store.write("alerts.json", {"watch:AAA": "ZONA DE COMPRA"})
    notes = asyncio.run(st.check_changes())
    assert len(notes) == 1 and notes[0][0].startswith("AAA: ESPERAR")
    assert http.sent[0][0] == "sendPhoto" and http.sent[0][1]["data"]["chat_id"] == "42"
    assert http.sent[0][1]["files"]["photo"][1][:4] == b"\x89PNG"


def test_no_telegram_no_messages(tmp_path):
    http = FakeHTTP()
    for opts, bot in (({}, None), ({}, Telegram("T", "", http)), ({"telegram": False}, Telegram("T", "42", http))):
        st = P.Stocks(opts, str(tmp_path), bot, yahoo=FakeYahoo({"AAA": rising()}))
        if not st.store.watchlist()["watchlist"]:
            asyncio.run(st.add_watch("AAA"))
        assert asyncio.run(st.digest()) == 1 and http.sent == []


def test_png_chart():
    png = price_chart([1, 3, 2, 4], zone=[1.5, 2.5], entry=2, w=60, h=30)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and price_chart([1]) is None


# ---------- Cripto ----------

def tiny(n=370, start=3e-6, step=1e-9):
    """Una moneda de 0,000003 € en tendencia alcista (como SHIB): con dos decimales todo sería 0."""
    return [start + i * step for i in range(n)]


def test_crypto_helpers():
    assert E.symbol("BTC-EUR") == "BTC" and E.symbol("UNI7083-EUR") == "UNI" and E.symbol("AAPL") == "AAPL"
    assert E.looks_crypto("BTC-EUR") and E.looks_crypto("HYPE32196-USD")
    assert not E.looks_crypto("BRK-B") and not E.looks_crypto("SAN.MC") and not E.looks_crypto("EURUSD=X")
    assert E.is_stable("USDT-EUR") and E.is_stable("USDC-USD") and E.is_stable("USD1-USD") and not E.is_stable("BTC-EUR")
    assert not set(map(E.symbol, E.CRYPTO_POOL)) & E.STABLECOINS  # el top no lleva monedas estables
    assert all(E.TICKER_RE.match(t) and E.looks_crypto(t) for t in E.CRYPTO_POOL)
    # Antes de esto no había campo «asset»: lo guardado sin él es una acción, salvo que el ticker sea un par cripto
    assert not E.is_crypto({"ticker": "MU"}) and E.is_crypto({"ticker": "BTC-EUR"})
    assert E.is_crypto({"ticker": "X"}, {"asset": "crypto"}) and not E.is_crypto({"ticker": "BTC-EUR", "asset": "stock"})
    assert E.rp(151.8299) == 151.83 and E.rp(151.8299, True) == 151.83  # las acciones, a céntimos como siempre
    assert E.rp(3.0612345e-6, True) == 3.06123e-6 and E.rp(0.731549, True) == 0.731549
    assert E.rp(43836.6123, True) == 43836.61 and E.rp(123456.789, True) == 123456.79 and E.rp(1.23456, True) == 1.23
    assert E.rp(0.123456789, True) == 0.123457 and E.rp(-2.5, True) == -2.5
    # Solo se quita el número largo de Yahoo, no el de monedas que lo llevan en el nombre
    assert [E.symbol(t) for t in ("UNI7083-EUR", "HYPE32196-USD", "SUI20947-USD", "API3-EUR", "C98-USD", "BTC-EUR")] == \
        ["UNI", "HYPE", "SUI", "API3", "C98", "BTC"]
    assert E.eur(3.06e-6, 1) == "0,00000306 €" and E.eur(0.5, 1) == "0,50 €" and E.eur(0.7315, 1) == "0,7315 €"
    assert E.eur(43836.61, 1) == "43.836,61 €"


def test_crypto_market_data_is_24_7_and_keeps_tiny_prices(tmp_path):
    st = stocks(tmp_path, {"SHIB-EUR": tiny(), "AAA": rising()})
    m = asyncio.run(st.market("SHIB-EUR"))
    assert m["asset"] == "crypto" and m["symbol"] == "SHIB" and m["name"] == "SHIB" and m["currency"] == "EUR"
    assert m["rate"] == 1.0 and m["price"] == m["price_eur"] == pytest.approx(tiny()[-1], rel=1e-5) and m["price"] > 0
    assert 0 < m["sma200"] < m["sma50"] < m["price"] and m["trend"] == "alcista"
    assert m["week52_low"] == pytest.approx(tiny()[-365], rel=1e-5)  # un año de cripto son 365 velas, no 252
    assert m["change_5d_pct"] == pytest.approx((tiny()[-1] / tiny()[-8] - 1) * 100, abs=0.01)  # 7 días
    assert m["market_state"] == "open" and m["earnings"] is None and m["stable"] is False
    assert st.y.summaries == [] and st.y.s.calls == []  # ni resultados ni CNBC para una cripto
    s = asyncio.run(st.market("AAA"))
    assert s["asset"] == "stock" and s["symbol"] == "AAA" and "AAA" in st.y.summaries  # las acciones, igual que antes
    assert E.market_open({"instrumentType": "CRYPTOCURRENCY", "currentTradingPeriod": {"regular": {"start": 0, "end": 1}}}, 99)
    assert E.auto_zone(m) and E.auto_zone(m)[0] > 0  # la zona automática tampoco se queda en 0


def test_stablecoins_give_no_signals(tmp_path):
    st = stocks(tmp_path, {"USDT-EUR": [0.92] * 200 + [0.95] * 100 + [0.90] * 70})
    m = asyncio.run(st.market("USDT-EUR"))
    assert m["stable"] and E.auto_zone(m) is None
    h = {"approx_entry_price_usd": 1.2}  # -25 %: en una acción saltaría el stop
    assert E.recommend_holding(h, None, m)["verdict"] == "MANTENER"
    assert E.recommend_watchlist({"entry_zone": [0.5, 1]}, m, True)["verdict"] == "ESTABLE"
    assert E.discover_verdict(m, None)["verdict"] == "ESTABLE"


def test_coarse_history_gives_no_signals(tmp_path):
    # Así da Yahoo el histórico de SHIB: redondeado a 0,000001 (3e-6 durante semanas, luego 4e-6…), precio de ahora bien
    shib = [4e-6] * 200 + [3e-6] * 100 + [4e-6] * 30 + [3e-6] * 39 + [3.06e-6]
    st = stocks(tmp_path, {"SHIB-EUR": shib, "BTC-EUR": rising()})
    m = asyncio.run(st.market("SHIB-EUR"))
    assert m["coarse"] and not m["stable"] and m["change_pct"] is None and m["change_5d_pct"] is None
    assert m["price"] == 3.06e-6 and E.auto_zone(m) is None
    assert not asyncio.run(st.market("BTC-EUR"))["coarse"]
    assert E.discover_verdict(m, None)["verdict"] == "SIN SEÑAL"
    assert E.recommend_watchlist({"entry_zone": [1e-6, 5e-6]}, m, True)["verdict"] == "SIN SEÑAL"
    assert E.recommend_holding({"approx_entry_price_usd": 3e-6}, None, m)["verdict"] == "MANTENER"  # +2 %
    assert E.recommend_holding({"approx_entry_price_usd": 4e-6}, None, m)["verdict"] == "VENDER"  # -23,5 %: stop manual
    assert E.recommend_holding({"approx_entry_price_usd": 2e-6}, {"target": 3e-6}, m)["verdict"] == "CONSIDERAR VENTA PARCIAL"


def test_crypto_rules():
    c = dict(asset="crypto")
    h = {"approx_entry_price_usd": 100.0}
    # +18 % en una semana: en una acción ya es «recoger parte», en cripto es una semana normal
    assert E.recommend_holding(h, None, market(price=110, change_5d_pct=18, rsi14=72))["verdict"] == "CONSIDERAR VENTA PARCIAL"
    assert E.recommend_holding(h, None, market(price=110, change_5d_pct=18, rsi14=72, **c))["verdict"] == "MANTENER"
    assert E.recommend_holding(h, None, market(price=110, change_5d_pct=30, rsi14=72, **c))["verdict"] == "CONSIDERAR VENTA PARCIAL"
    assert E.recommend_holding(h, None, market(price=80, **c))["verdict"] == "VENDER"  # el stop sigue valiendo
    # Sin analistas: dentro de la zona técnica no pasa de «posible entrada», con o sin valoración
    rec = E.discover_verdict(market(**c), None)
    assert rec["verdict"] == "POSIBLE ENTRADA" and rec["candidate"] and "solo técnico" in " ".join(rec["detail"])
    assert E.discover_verdict(market(**c), {"rating": "buy"})["verdict"] == "POSIBLE ENTRADA"
    assert "fundamentales" in E.discover_verdict(market(price=120, rsi14=35, **c), None)["reason"]
    assert E.discover_verdict(market(price=120, rsi14=80, **c), None)["verdict"] == "SOBRECALENTADO"


def test_crypto_buy_with_quantity_and_own_limit(tmp_path):
    st = stocks(tmp_path, {"A": rising(), "B": rising(), "C": rising(), "BTC-EUR": rising(start=40000, step=10),
                           "ETH-EUR": rising(), "SOL-EUR": rising()})
    asyncio.run(st.set_cash(1000))
    for t in ("A", "B", "C", "BTC-EUR", "ETH-EUR", "SOL-EUR"):
        asyncio.run(st.add_watch(t))
    assert st.store.watchlist()["watchlist"][3]["asset"] == "crypto"
    assert "asset" not in st.store.watchlist()["watchlist"][0]  # las acciones se guardan como antes
    asyncio.run(st.buy("A", 10))
    asyncio.run(st.buy("B", 10))  # acciones llenas (máximo 2)…
    h = asyncio.run(st.buy("BTC-EUR", 50, "0,00117"))  # …pero la cripto va aparte; coma decimal, como en el móvil
    assert h["asset"] == "crypto" and h["approx_shares"] == 0.00117 and h["usd_eur_rate"] == 1.0
    assert h["approx_entry_price_eur"] == pytest.approx(50 / 0.00117, rel=1e-5)  # lo que pagaste de verdad
    p = asyncio.run(st.portfolio())
    assert (p["stock_positions"], p["crypto_positions"], p["max_crypto"]) == (2, 1, 2)
    assert not p["positions_free"] and p["crypto_free"]
    verdicts = {w["ticker"]: w["recommendation"]["verdict"] for w in p["watchlist"]}
    assert verdicts["C"] == "CARTERA LLENA" and verdicts["ETH-EUR"] != "CARTERA LLENA"
    btc = next(x for x in p["holdings"] if x["ticker"] == "BTC-EUR")
    assert btc["value_eur"] == pytest.approx(0.00117 * rising(start=40000, step=10)[-1], abs=0.01)
    # Sin cantidad: se estima con el precio de ahora, con 8 decimales (no 4: 0,0006 BTC sería un 4 % de error)
    e = asyncio.run(st.buy("ETH-EUR", 0.37))
    assert e["approx_shares"] == round(0.37 / rising()[-1], 8) and e["approx_shares"] != round(0.37 / rising()[-1], 4)
    with pytest.raises(P.StocksError, match="ya tienes 2 posiciones en cripto"):
        asyncio.run(st.buy("SOL-EUR", 10))
    with pytest.raises(P.StocksError, match="cantidad"):
        asyncio.run(st.buy("C", 10, "-1"))
    sale = asyncio.run(st.sell("BTC-EUR"))
    assert sale["asset"] == "crypto" and sale["realized_pl_eur"] == pytest.approx(0.00117 * rising(start=40000, step=10)[-1] - 50, abs=0.01)
    assert asyncio.run(st.portfolio())["crypto_free"]


def test_old_files_count_as_stocks(tmp_path):
    # Una cartera de antes (sin «asset») con las posiciones de acciones llenas: la cripto sigue teniendo sitio
    (tmp_path / "stocks").mkdir()
    (tmp_path / "stocks" / "holdings.json").write_text(json.dumps({"holdings": [
        {"ticker": t, "invested_eur": 100, "approx_shares": 1, "approx_entry_price_usd": 110} for t in ("A", "B")]}))
    (tmp_path / "stocks" / "watchlist.json").write_text(json.dumps({"watchlist": [{"ticker": "C"}, {"ticker": "BTC-EUR"}]}))
    p = asyncio.run(stocks(tmp_path, {t: rising() for t in ("A", "B", "C", "BTC-EUR")}).portfolio())
    assert (p["stock_positions"], p["crypto_positions"]) == (2, 0)
    assert [w["recommendation"]["verdict"] == "CARTERA LLENA" for w in p["watchlist"]] == [True, False]


def test_crypto_top_by_market_cap(tmp_path):
    prices = {t: rising() for t in E.CRYPTO_POOL}
    caps = {t: 1e9 for t in E.CRYPTO_POOL} | {"ETH-EUR": 5e11, "HYPE32196-USD": 6e11}  # Hyperliquid, en dólares
    st = stocks(tmp_path, prices, caps=caps, rate=2.0)
    asyncio.run(st.add_watch("BTC-EUR"))
    top = asyncio.run(st.crypto_top(3))
    assert top["by_cap"] and top["pool"] == len(E.CRYPTO_POOL)
    # BTC (la sigues) va marcada en su puesto para que la pantalla la esconda y la recupere si la dejas; el top 3
    # sigue teniendo 3 que no sigues
    assert [c["ticker"] for c in top["coins"]] == ["ETH-EUR", "HYPE32196-USD", "BTC-EUR", "XRP-EUR"]  # 6e11 $ = 3e11 €
    assert top["coins"][1]["market_cap_eur"] == 3e11 and [c["rank"] for c in top["coins"]] == [1, 2, 3, 4]
    assert [c["status"] for c in top["coins"]] == [None, None, "watched", None] and top["more"]
    assert all(c["recommendation"]["verdict"] for c in top["coins"])
    assert top["coins"][1]["market"]["price_eur"] == round(rising()[-1] / 2, 2)  # de dólares a euros, como las acciones
    assert len(asyncio.run(st.crypto_top(99))["coins"]) == 21
    # Sin capitalización (Yahoo no da el «crumb»): el orden fijo del pool, y solo se piden las velas que se enseñan
    # (BTC, la primera del pool, la sigues: van las dos siguientes además de ella)
    st2 = stocks(tmp_path, prices)
    top = asyncio.run(st2.crypto_top(2))
    assert not top["by_cap"] and [c["ticker"] for c in top["coins"]] == list(E.CRYPTO_POOL)[:3]
    assert set(k.split(":")[1] for k in st2.y._cache if k.startswith("market:")) == set(list(E.CRYPTO_POOL)[:3])


def test_crypto_day_chart_is_last_24h(tmp_path):
    # Velas de 15 min: la «sesión» de una cripto es todo el día, así que «Día» son las últimas 24 h, no desde las 00:00
    n = 4 * 24 * 3
    st = stocks(tmp_path, {"BTC-EUR": [100.0] * n, "AAA": [10.0] * n}, step=900)
    ts, cs, _ = asyncio.run(st.series("BTC-EUR", "dia"))
    assert len(ts) == 96 and ts[-1] - ts[0] == 86400 - 900
    st.store.write("holdings.json", {"holdings": [{"ticker": "AAA", "approx_shares": 1, "invested_eur": 9},
                                                  {"ticker": "BTC-EUR", "approx_shares": 0.5, "invested_eur": 50}]})
    h = asyncio.run(st.history("dia"))
    assert len(set(h["values_eur"])) == 1 and h["values_eur"][0] == pytest.approx(10 / 1.10 + 50, abs=0.01)
    assert 0 < len(h["values_eur"]) <= 96
    c = asyncio.run(stocks(tmp_path, {"SHIB-EUR": tiny()}).charts(["SHIB-EUR"], "anio"))
    assert min(c["SHIB-EUR"]["prices"]) > 0  # con 4 decimales serían todo ceros


def test_search_finds_crypto_by_symbol_and_name(tmp_path):
    # «BTC» en bolsa es un ETF de Grayscale: salen las dos, la cripto primero y cada una con su etiqueta
    st = stocks(tmp_path, {"BTC": rising(), "AAA": rising(), "BTC-EUR": rising(), "XYZ-EUR": rising()},
                kinds={"BTC": "ETF", "AAA": "EQUITY"})
    r = asyncio.run(st.search("btc"))
    assert [(o["ticker"], o["asset"], o["kind"]) for o in r["options"]] == [("BTC-EUR", "crypto", "Cripto"), ("BTC", "etf", "ETF")]
    assert r["ambiguous"] and r["options"][0]["name"] == "Bitcoin" and r["options"][1]["name"] == "BTC Inc."
    r = asyncio.run(st.search("Bitcoin"))  # por nombre: Bitcoin antes que Bitcoin Cash, y no es ambiguo (otro símbolo)
    assert [o["ticker"] for o in r["options"]] == ["BTC-EUR", "BCH-EUR"] and not r["ambiguous"]
    assert [o["ticker"] for o in asyncio.run(st.search("solána"))["options"]] == ["SOL-EUR"]  # sin tildes
    assert [o["ticker"] for o in asyncio.run(st.search(" ETH "))["options"]] == ["ETH-EUR"]  # el ETF ETH aquí no existe
    assert [(o["ticker"], o["kind"]) for o in asyncio.run(st.search("aaa"))["options"]] == [("AAA", "Acción")]
    assert [o["ticker"] for o in asyncio.run(st.search("btc-eur"))["options"]] == ["BTC-EUR"]
    assert [o["ticker"] for o in asyncio.run(st.search("xyz"))["options"]] == ["XYZ-EUR"]  # fuera del top: se prueba el par
    assert asyncio.run(st.search("nada"))["options"] == [] and asyncio.run(st.search(""))["options"] == []
    asyncio.run(st.add_watch("BTC"))
    assert [o["status"] for o in asyncio.run(st.search("BTC"))["options"]] == [None, "watched"]


def test_stock_with_a_crypto_symbol_is_flagged_not_converted(tmp_path):
    # Lo apuntado con el panel de antes como «BTC» (el ETF) sigue siendo eso: se avisa y se puede quitar sin venta
    st = stocks(tmp_path, {"BTC": rising(), "AAA": rising()}, kinds={"BTC": "ETF"})
    m = asyncio.run(st.market("BTC"))
    assert m["asset"] == "etf" and m["instrument"] == "ETF" and m["crypto_twin"] == "BTC-EUR"
    assert asyncio.run(st.market("AAA"))["crypto_twin"] is None
    assert E.crypto_twin("BTC-EUR") is None and E.crypto_twin("UNI") == "UNI7083-EUR"
    asyncio.run(st.set_cash(100))
    asyncio.run(st.add_watch("BTC"))
    asyncio.run(st.buy("BTC", 40))
    assert st.store.holdings()["cash_eur"] == 59  # 100 - 40 - 1 de comisión
    assert asyncio.run(st.portfolio())["holdings"][0]["market"]["crypto_twin"] == "BTC-EUR"
    assert asyncio.run(st.remove_holding("btc"))["cash_eur"] == 99  # lo invertido vuelve; la comisión no
    hs = st.store.holdings()
    assert hs["holdings"] == [] and hs["sold"] == [] and hs["removed"][0]["ticker"] == "BTC"
    assert asyncio.run(st.portfolio())["realized_pl_eur"] == 0
    with pytest.raises(P.StocksError, match="no está en cartera"):
        asyncio.run(st.remove_holding("BTC"))


# ---------- ETFs ----------

def etf_yahoo(**kw):
    """Un ETF del pool (VWCE.DE) que sube y cae a su zona, con dos empresas: una en zona de compra (A, a favor), otra
    sobrecalentada (B, en contra), y una que Yahoo no tiene (C)."""
    prices = {"VWCE.DE": falling_then(), "SXR8.DE": rising(), "A": falling_then(), "B": rising(), **kw.pop("prices", {})}
    kinds = {t: "ETF" for t in ("VWCE.DE", "SXR8.DE", "VUSA.AS")}
    holdings = {"VWCE.DE": [("A", "Alpha Corp", 0.20), ("B", "Beta Inc", 0.05), ("C", "Gamma Ltd", 0.03)], **kw.pop("holdings", {})}
    return FakeYahoo(prices, kinds=kinds, holdings=holdings, **kw)


def test_etf_market_data_and_pool():
    assert all(t.endswith((".DE", ".AS", ".PA")) for t in E.ETF_POOL) and len(E.ETF_POOL) >= 12
    assert all(E.TICKER_RE.match(t) and not E.looks_crypto(t) for t in E.ETF_POOL)
    y = etf_yahoo()
    m = asyncio.run(E.market_data(y, "VWCE.DE"))
    assert m["asset"] == "etf" and m["name"] == "Vanguard FTSE All-World" and m["earnings"] is None
    assert "VWCE.DE" not in y.summaries  # un ETF no presenta resultados: ni se pregunta


def test_etf_matches():
    assert E.etf_matches("vwce") == ["VWCE.DE"] and E.etf_matches("SXR8.DE") == ["SXR8.DE"]
    assert E.etf_matches("eunl") == ["IWDA.AS"] and E.etf_matches("cspx") == ["SXR8.DE"]  # por alias
    assert {"VWCE.DE", "IWDA.AS", "IUSQ.DE"} <= set(E.etf_matches("world"))
    assert E.etf_matches("s&p")[0] == "SXR8.DE" and "SXRV.DE" in E.etf_matches("nasdaq")
    assert E.etf_matches("Emergentes") == ["IS3N.DE"] and E.etf_matches("msci world") == ["IWDA.AS", "IUSQ.DE", "IUSN.DE"]
    assert E.etf_matches("apple") == [] and E.etf_matches("") == []


def test_etf_analysis_weights_its_companies():
    y = etf_yahoo()
    an = asyncio.run(E.etf_analysis(y, "VWCE.DE"))
    assert an["basis"] == "holdings" and an["covered"] == 28 and an["analyzed"] == 25 and (an["n"], an["n_data"]) == (3, 2)
    assert (an["fav"], an["unfav"], an["fav_share"], an["unfav_share"]) == (1, 1, 80, 20)
    assert [h["signal"] for h in an["holdings"]] == ["fav", "unfav", None]  # C: sin datos, no se inventa
    a = an["holdings"][0]
    assert (a["symbol"], a["name"], a["weight"], a["signal"]) == ("A", "Alpha Corp", 20.0, "fav") and a["verdict"] in E.FAVORABLE
    calls = len(y.summaries)
    assert asyncio.run(E.etf_analysis(y, "VWCE.DE")) == an and len(y.summaries) == calls  # caché de 6 h
    assert asyncio.run(E.etf_analysis(y, "SXR8.DE", cached_only=True)) is None  # en segundo plano no se calcula
    # Sin composición en Yahoo: solo técnico, y dicho
    none = asyncio.run(E.etf_analysis(y, "SXR8.DE"))
    assert none["basis"] == "technical" and "no da la composición" in none["note"]
    # Las 10 primeras cubren muy poco (small caps): solo técnico, y dicho
    y2 = etf_yahoo(holdings={"VWCE.DE": [("A", "Alpha", 0.01), ("B", "Beta", 0.005)]})
    low = asyncio.run(E.etf_analysis(y2, "VWCE.DE"))
    assert low["basis"] == "technical" and "solo suman el 2 %" in low["note"]
    assert "solo técnica" in E.etf_verdict(asyncio.run(E.market_data(y2, "VWCE.DE")), low)["reason"].lower()


def test_etf_transient_errors_are_not_cached():
    # La composición: un 429 no es «sin composición»; no se guarda y a la siguiente se mira de nuevo
    y = etf_yahoo()
    y.flaky = {"VWCE.DE"}
    with pytest.raises(YahooError):
        asyncio.run(E.etf_holdings(y, "VWCE.DE"))
    assert asyncio.run(E.etf_analysis(y, "VWCE.DE", cached_only=True)) is None
    y.flaky = set()
    assert asyncio.run(E.etf_analysis(y, "VWCE.DE"))["basis"] == "holdings"
    # Una empresa que falla de momento: el análisis sale (marcado a medias) pero no se guarda 6 h
    y = etf_yahoo()
    y.flaky = {"B"}
    an = asyncio.run(E.etf_analysis(y, "VWCE.DE"))
    assert an["partial"] and an["n_data"] == 1 and "fallo de Yahoo" in an["note"]
    assert asyncio.run(E.etf_analysis(y, "VWCE.DE", cached_only=True)) is None
    y.flaky = set()
    y._cache.pop("market-lite:B", None)
    y._cache.pop("market:B", None)  # los datos de mercado con error duran sus 5 min, como siempre
    an = asyncio.run(E.etf_analysis(y, "VWCE.DE"))
    assert not an.get("partial") and an["n_data"] == 2
    assert asyncio.run(E.etf_analysis(y, "VWCE.DE", cached_only=True)) == an  # ahora sí, 6 h
    # Una empresa que Yahoo no tiene (C): eso no es un fallo; el análisis se guarda igual
    assert "partial" not in an and an["holdings"][2]["verdict"] is None


def test_etf_verdict_combines_technique_and_companies():
    m = market(asset="etf")  # en su zona automática (90-110)
    fav = {"basis": "holdings", "n": 10, "n_data": 10, "fav": 7, "unfav": 1, "fav_share": 70, "unfav_share": 10,
           "covered": 30, "analyzed": 30, "holdings": [{"name": "Alpha Corp", "weight": 5.0}], "note": ""}
    rec = E.etf_verdict(m, fav)
    assert rec["verdict"] == "ZONA DE COMPRA" and "70 %" in rec["reason"]
    assert any(d.startswith("Principales posiciones: Alpha Corp 5,0 %") for d in rec["detail"])
    against = {**fav, "fav": 1, "unfav": 6, "fav_share": 10, "unfav_share": 60}
    rec = E.etf_verdict(m, against)
    assert rec["verdict"] == "POSIBLE ENTRADA" and rec["confidence"] == "BAJA" and "60 % desfavorable" in rec["reason"]
    rec = E.etf_verdict(m, None)  # sin análisis: nunca zona de compra
    assert rec["verdict"] == "POSIBLE ENTRADA" and "Solo técnica" in rec["reason"]
    assert E.etf_verdict(market(asset="etf", price=130, rsi14=80), fav)["verdict"] == "SOBRECALENTADO"
    assert E.etf_score(E.etf_verdict(m, fav), fav) > E.etf_score(E.etf_verdict(m, against), against)
    # En seguimiento: la zona manda, pero si sus empresas van en contra la confianza baja
    w = E.with_holdings(E.recommend_watchlist({"entry_zone": [90, 105]}, m, True), against)
    assert w["verdict"] == "ZONA DE COMPRA" and w["confidence"] == "BAJA" and w["detail"][0].startswith("Principales")


def test_etf_top_portfolio_and_limits(tmp_path):
    y = etf_yahoo(prices={t: rising() for t in E.ETF_POOL if t not in ("VWCE.DE", "SXR8.DE")})
    st = P.Stocks({"max_positions": 1}, str(tmp_path), {}, yahoo=y)
    top = asyncio.run(st.etf_top(3))
    assert top["pool"] == len(E.ETF_POOL) and len(top["etfs"]) == 3 and top["more"]
    assert top["etfs"][0]["ticker"] == "VWCE.DE"  # el único en zona: primero
    assert top["etfs"][0]["etf"]["fav"] == 1 and top["etfs"][0]["name"] == "Vanguard FTSE All-World"
    e = asyncio.run(st.add_watch("vwce.de"))
    assert e["asset"] == "etf"
    p = asyncio.run(st.portfolio())
    w = p["watchlist"][0]
    assert w["etf"]["n_data"] == 2 and w["recommendation"]["detail"][0].startswith("Principales posiciones")
    # Un ETF ocupa sitio en el máximo de las acciones (se compra igual, en el bróker); la cripto va aparte
    asyncio.run(st.buy("VWCE.DE", 100))
    assert asyncio.run(st.portfolio())["stock_positions"] == 1 and st.store.holdings()["holdings"][0]["asset"] == "etf"
    asyncio.run(st.add_watch("SXR8.DE"))
    with pytest.raises(P.StocksError, match="ya tienes 1 posiciones"):
        asyncio.run(st.buy("SXR8.DE", 10))


def test_background_alerts_do_not_analyse_etfs(tmp_path):
    y = etf_yahoo()
    st = P.Stocks({"max_positions": 3}, str(tmp_path), {}, yahoo=y)
    asyncio.run(st.add_watch("SXR8.DE"))
    y.summaries.clear()
    asyncio.run(st.check_changes())
    assert y.summaries == []  # ni la composición ni las empresas: solo lo que ya hubiera en caché


def test_search_finds_etfs(tmp_path):
    y = etf_yahoo(prices={"VUSA.AS": rising(), "BTC-EUR": rising(), "BTC": rising()})
    y.kinds["BTC"] = "ETF"
    st = P.Stocks({}, str(tmp_path), {}, yahoo=y)
    assert [(o["ticker"], o["asset"]) for o in asyncio.run(st.search("VWCE"))["options"]] == [("VWCE.DE", "etf")]
    assert [o["ticker"] for o in asyncio.run(st.search("s&p"))["options"]][0] == "SXR8.DE"
    assert "IWDA.AS" in [o["ticker"] for o in asyncio.run(st.search("world"))["options"]]
    assert [o["ticker"] for o in asyncio.run(st.search("vusa"))["options"]] == ["VUSA.AS"]  # fuera de la lista: Ámsterdam
    r = asyncio.run(st.search("BTC"))  # el ETF «BTC» sigue saliendo aparte de Bitcoin, y la cripto primero
    assert [(o["ticker"], o["kind"]) for o in r["options"]] == [("BTC-EUR", "Cripto"), ("BTC", "ETF")] and r["ambiguous"]


# ---------- Mejores entradas ahora ----------

def test_entry_score_order():
    m = market()  # en su zona (90-110), a mitad
    zc, pe = {"verdict": "ZONA DE COMPRA", "confidence": "MEDIA"}, {"verdict": "POSIBLE ENTRADA", "confidence": "MEDIA"}
    good_val = {"rating": "strong_buy", "analysts": 30, "target_mean": 140, "peg": 1.0}
    an_good = {"basis": "holdings", "n_data": 10, "fav_share": 80, "unfav_share": 0, "analyzed": 40}
    floor = market(price=91, rsi14=30, bb_pct=10)  # en el suelo de la zona y en sobreventa: el mejor momento
    # 1) Manda el nivel de señal: la mejor posible entrada no alcanza a la zona de compra más floja
    assert E.entry_score("stock", m, zc) > E.entry_score("etf", floor, {**pe, "confidence": "ALTA"}, an=an_good)
    # 2) Después, lo que la respalda aparte del gráfico, por delante del momento
    assert E.entry_score("stock", m, zc, good_val) > E.entry_score("stock", floor, {**zc, "confidence": "ALTA"})
    # 3) Después, el momento: a igual respaldo, mejor cerca del suelo de la zona
    assert E.entry_score("stock", floor, zc, good_val) > E.entry_score("stock", m, zc, good_val)
    # 4) A igualdad de todo, el riesgo desempata: ETF, acción, cripto…
    e, st_, c = (E.entry_score(k, m, pe) for k in ("etf", "stock", "crypto"))
    assert e > st_ > c and e - c == 2
    # …pero solo desempata: una acción claramente mejor gana a un ETF con la misma señal
    assert E.entry_score("stock", m, zc, good_val) > E.entry_score("etf", m, zc, an={**an_good, "fav_share": 50, "unfav_share": 20})
    # El respaldo: la cripto no tiene; un ETF cuyas empresas cubren poco, menos; solo técnico, nada
    assert E.backing("crypto", m) == 0 and E.backing("etf", m, an={"basis": "technical"}) == 0
    assert 0 < E.backing("etf", m, an={**an_good, "analyzed": 10}) < E.backing("etf", m, an=an_good) <= 50
    assert E.backing("stock", m, good_val) == 50 and E.backing("stock", m, None) == 0
    # La cripto sigue sin pasar de posible entrada, aunque se le pase una valoración
    assert E.discover_verdict(market(asset="crypto"), {"rating": "buy"})["verdict"] == "POSIBLE ENTRADA"
    assert E.entry_why("stock", m, zc, good_val) == "En su zona técnica · analistas: compra fuerte (30) · objetivo +40 %"
    assert "solo el gráfico" in E.entry_why("crypto", m, pe)
    assert "80 % del peso a favor" in E.entry_why("etf", m, zc, an=an_good)


def best_yahoo():
    """7 acciones de «Descubrir» en su zona (con analistas a favor: zona de compra), el resto sobrecalentadas; VWCE en
    zona con sus empresas a favor; dos criptos en zona (posible entrada) y las demás sobrecalentadas."""
    zone = list(E.DISCOVERY_POOL)[:7]
    prices = {t: (falling_then() if t in zone else rising()) for t in E.DISCOVERY_POOL}
    prices |= {t: rising() for t in E.CRYPTO_POOL} | {"BTC-EUR": falling_then(), "ETH-EUR": falling_then()}
    prices |= {t: rising() for t in E.ETF_POOL if t != "VWCE.DE"}
    return etf_yahoo(prices=prices), zone


def test_best_entries_mix_kinds_without_filler(tmp_path):
    y, zone = best_yahoo()
    st = P.Stocks({"max_positions": 3}, str(tmp_path), {}, yahoo=y)
    asyncio.run(st.add_watch(zone[0]))
    asyncio.run(st.add_watch("ETH-EUR"))
    r = asyncio.run(st.best())
    assert r["missing"] == [] and r["per_kind"] == 5 and r["scanned"]["etf"] == len(E.ETF_POOL)
    items = r["items"]
    assert all(c["recommendation"]["verdict"] in E.ENTRY for c in items)  # solo candidatas: nada de relleno
    kinds = [c["kind"] for c in items if not c["status"]]
    # 6 acciones sin seguir: 5 y una de reserva (por si sigues una desde la lista); 1 ETF; 1 cripto (ETH la sigues)
    assert kinds.count("stock") == 6 and kinds.count("etf") == 1 and kinds.count("crypto") == 1
    # Lo que sigues viene marcado (la pantalla lo esconde y lo recupera al dejarlo)
    assert {c["ticker"]: c["status"] for c in items if c["status"]} == {zone[0]: "watched", "ETH-EUR": "watched"}
    scores = [c["score"] for c in items]
    assert scores == sorted(scores, reverse=True)
    btc = next(c for c in items if c["ticker"] == "BTC-EUR")
    assert btc["recommendation"]["verdict"] == "POSIBLE ENTRADA" and items[-1]["kind"] == "crypto"
    assert all(c["why"] for c in items) and btc["why"].endswith("solo el gráfico: sin fundamentales")
    vw = next(c for c in items if c["ticker"] == "VWCE.DE")
    assert vw["recommendation"]["verdict"] == "ZONA DE COMPRA" and vw["etf"]["fav"] == 1


def test_best_entries_empty_and_failing_kinds(tmp_path, monkeypatch):
    prices = {t: rising() for t in [*E.DISCOVERY_POOL, *E.CRYPTO_POOL, *E.ETF_POOL]}
    st = P.Stocks({}, str(tmp_path), {}, yahoo=FakeYahoo(prices))
    r = asyncio.run(st.best())
    assert r["items"] == [] and r["missing"] == []  # ninguna: se dice, no se rellena
    # Un tipo que falla o tarda no se lleva a los demás, y se avisa de cuál falta
    y, _ = best_yahoo()
    st = P.Stocks({}, str(tmp_path), {}, yahoo=y)

    async def boom():
        raise RuntimeError("Yahoo caído")

    async def slow():
        await asyncio.sleep(60)
        return []

    monkeypatch.setattr(st, "_crypto_rows", boom)
    monkeypatch.setattr(st, "_etf_rows", slow)
    st.BEST_WAIT = 2  # vale también para las acciones, que se calculan de verdad: con menos fallaba a veces
    r = asyncio.run(st.best())
    assert {m["kind"]: m["error"] for m in r["missing"]} == {"crypto": "Yahoo caído", "etf": "tarda demasiado: prueba otra vez en un momento"}
    assert {c["kind"] for c in r["items"]} == {"stock"}
    assert [c["kind"] for c in asyncio.run(st.best(["stock"]))["items"]].count("stock") == 6  # un tipo solo


def test_discover_lists_hide_what_you_follow(tmp_path):
    y, zone = best_yahoo()
    st = P.Stocks({"max_positions": 3}, str(tmp_path), {}, yahoo=y)
    asyncio.run(st.add_watch(zone[1]))
    d = asyncio.run(st.discover(3))
    # Sigue enseñando 3 que no sigues; la que sigues va marcada en su puesto (para que vuelva al dejarla)
    assert [p["status"] for p in d["picks"]].count(None) == 3 and d["more"]
    assert any(p["ticker"] == zone[1] and p["status"] == "watched" for p in d["picks"])
    assert d["total_candidates"] == 6
    asyncio.run(st.remove_watch(zone[1]))
    assert [p["status"] for p in asyncio.run(st.discover(3))["picks"]] == [None] * 3
    assert P.Stocks._top([{"ticker": t} for t in "ABCDE"], {"A", "C"}, 2) == ([{"ticker": t} for t in "ABCD"], True)
    assert P.Stocks._top([{"ticker": t} for t in "AB"], {"A"}, 2) == ([{"ticker": "A"}, {"ticker": "B"}], False)


def test_eur_rate_handles_pence():
    y = FakeYahoo({}, rate=0.85)
    y.eur_rate = Yahoo.eur_rate.__get__(y)  # la de verdad, con el cambio de la falsa
    y.chart = lambda t, *a, **k: FakeYahoo.chart(y, t, *a, **k)
    assert asyncio.run(y.eur_rate("GBp")) == pytest.approx(85.0)  # 1 € = 0,85 £ = 85 peniques


def test_london_pence_history_and_old_positions(tmp_path):
    assert unit("GBp") == ("GBP", 100.0) and unit("ZAc") == ("ZAR", 100.0) and unit("USD") == ("USD", 1.0)
    st = stocks(tmp_path, {"VUSA.L": [9000.0] * 30}, currency={"VUSA.L": "GBp"}, rate=0.85)
    assert asyncio.run(st.market("VUSA.L"))["price_eur"] == pytest.approx(105.88, abs=0.01)  # 90 £ / 0,85
    st.store.write("holdings.json", {"holdings": [{"ticker": "VUSA.L", "approx_shares": 1.0, "currency": "GBp",
                                                   "usd_eur_rate": 85.0, "invested_eur": 105.88}], "cash_eur": 0})
    h = asyncio.run(st.history("anio"))
    assert h["values_eur"] and all(v == pytest.approx(105.88, abs=0.01) for v in h["values_eur"])  # no 10.588
    # Una posición de antes del arreglo: cambio de la libra guardado; se corrige al leerla, una sola vez
    old = {"ticker": "VUSA.L", "currency": "GBp", "usd_eur_rate": 0.85, "approx_shares": 0.0094,
           "approx_entry_price_eur": 10588.24, "approx_entry_price_usd": 9000.0, "invested_eur": 100.0}
    ok = {"ticker": "SHEL.L", "currency": "GBp", "usd_eur_rate": 85.0, "approx_shares": 2.0, "approx_entry_price_eur": 30.0,
          "invested_eur": 60.0}
    usd = {"ticker": "AAPL", "currency": "USD", "usd_eur_rate": 1.16, "approx_shares": 0.5, "approx_entry_price_eur": 250.0,
           "invested_eur": 125.0}
    sold = {"ticker": "VOD.L", "currency": "GBp", "usd_eur_rate": 0.85, "approx_shares": 0.01, "sale_price_eur": 90.0}
    st.store.write("holdings.json", {"holdings": [old, ok, usd], "sold": [sold], "cash_eur": 5})
    hs = st.store.holdings()
    fixed = hs["holdings"][0]
    assert (fixed["approx_shares"], fixed["approx_entry_price_eur"], fixed["usd_eur_rate"]) == (0.94, 105.88, 85.0)
    assert fixed["invested_eur"] == 100.0 and "GBp" in fixed["fixed"]
    assert hs["holdings"][1:] == [ok, usd] and hs["sold"] == [sold]  # lo bueno y lo cerrado, sin tocar
    assert json.loads((tmp_path / "stocks" / "holdings.json").read_text())["holdings"][0] == fixed  # guardado
    assert st.store.holdings() == hs  # idempotente: la segunda vez no cambia nada
    p = asyncio.run(st.portfolio())
    assert p["holdings"][0]["value_eur"] == pytest.approx(0.94 * 105.88, abs=0.05)


def test_yahoo_quotes_uses_crumb():
    class R:
        def __init__(self, status, body=None, text=""):
            self.status_code, self._body, self.text = status, body, text

        def json(self):
            return self._body

    class Session:
        def __init__(self):
            self.urls = []

        async def get(self, url, params=None, **kw):
            self.urls.append((url, params))
            if "getcrumb" in url:
                return R(200, text="abc")
            if "quote" in url:
                return R(200, {"quoteResponse": {"result": [{"symbol": "BTC-EUR", "marketCap": 9e11}], "error": None}})
            return R(200)

    y = Yahoo(session=Session())
    q = asyncio.run(y.quotes(["BTC-EUR", "ETH-EUR"], 60))
    assert q["BTC-EUR"]["marketCap"] == 9e11
    assert y.s.urls[-1][1] == {"symbols": "BTC-EUR,ETH-EUR", "crumb": "abc"}
    # quoteSummary: «no hay datos» es una respuesta (YahooNoData); dos veces sin permiso o un 429, un fallo pasajero
    async def summary_with(body, status=200):
        class S(Session):
            async def get(self, url, params=None, **kw):
                if "quoteSummary" in url:
                    return R(status, body)
                return await super().get(url, params, **kw)
        return await Yahoo(session=S()).summary("VWCE.DE", "topHoldings", 60)

    with pytest.raises(YahooNoData):
        asyncio.run(summary_with({"quoteSummary": {"result": None, "error": {"code": "Not Found"}}}))
    for body, status in (({"quoteSummary": {"result": None, "error": {"code": "Unauthorized"}}}, 200), ({}, 429)):
        with pytest.raises(YahooError) as e:
            asyncio.run(summary_with(body, status))
        assert not isinstance(e.value, YahooNoData)



def test_old_london_watch_zones_are_fixed_once(tmp_path):
    # Una zona manual de antes del arreglo: euros × cambio de la libra (≈0,85) con el precio ya en peniques
    st = stocks(tmp_path, {"VUSA.L": [9000.0] * 30}, currency={"VUSA.L": "GBp"}, rate=0.85)
    old = {"ticker": "VUSA.L", "current_price": 9000.0, "entry_zone": [68.0, 76.5], "zone_source": "manual"}
    ok = {"ticker": "SHEL.L", "current_price": 2500.0, "entry_zone": [2380.0, 2465.0], "zone_source": "manual"}
    auto = {"ticker": "VOD.L", "current_price": 70.0, "entry_zone": [0.6, 0.7], "zone_source": "auto (SMA200-SMA50)"}
    usd = {"ticker": "AAPL", "current_price": 200.0, "entry_zone": [5.0, 6.0], "zone_source": "manual"}
    st.store.write("watchlist.json", {"watchlist": [old, ok, auto, usd]})
    ws = st.store.watchlist()
    assert ws["watchlist"][0]["entry_zone"] == [6800.0, 7650.0] and "GBp" in ws["watchlist"][0]["fixed"]
    assert ws["watchlist"][1:] == [ok, auto, usd]  # lo bueno, lo automático y lo que no es de Londres, sin tocar
    assert json.loads((tmp_path / "stocks" / "watchlist.json").read_text())["watchlist"][0] == ws["watchlist"][0]
    assert st.store.watchlist() == ws  # idempotente


def test_yahoo_server_errors_are_not_no_data():
    class R:
        def __init__(self, status, body):
            self.status_code, self._body, self.text = status, body, "abc"

        def json(self):
            return self._body

    def yahoo_with(status, body):
        class S:
            async def get(self, url, params=None, **kw):
                if "getcrumb" in url or "fc.yahoo" in url:
                    return R(200, None)
                return R(status, body)
        return Yahoo(session=S())

    def raised(coro):
        with pytest.raises(YahooError) as e:
            asyncio.run(coro)
        return e.value

    err500 = {"quoteSummary": {"result": None, "error": {"code": "Internal Server Error"}}}
    assert not isinstance(raised(yahoo_with(500, err500).summary("VWCE.DE", "topHoldings", 60)), YahooNoData)
    assert not isinstance(raised(yahoo_with(200, {"quoteSummary": {"result": None, "error": {"code": ""}}})
                                 .summary("VWCE.DE", "topHoldings", 60)), YahooNoData)
    chart500 = {"chart": {"result": None, "error": {"description": "Internal error"}}}
    assert not isinstance(raised(yahoo_with(503, chart500).chart("AAA", "1y", "1d")), YahooNoData)
    assert not isinstance(raised(yahoo_with(200, chart500).chart("AAA", "1y", "1d")), YahooNoData)
    gone = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found, symbol may be delisted"}}}
    assert isinstance(raised(yahoo_with(200, gone).chart("AAA", "1y", "1d")), YahooNoData)


def test_etf_with_a_holding_without_closes_is_cached(tmp_path):
    y = FakeYahoo({"ETF1": rising(), "AAA": rising(), "EMPTY": []}, kinds={"ETF1": "ETF"},
                  holdings={"ETF1": [("AAA", "Aaa", 0.5), ("EMPTY", "Vacía", 0.1)]})
    an = asyncio.run(E.etf_analysis(y, "ETF1"))
    assert not an.get("partial")
    assert asyncio.run(E.etf_analysis(y, "ETF1", cached_only=True)) == an  # guardado: no se repite en cada carga


def test_search_prefers_the_stock_over_an_unknown_coin(tmp_path):
    st = stocks(tmp_path, {"META": rising(), "META-USD": rising(), "ZZZ-EUR": rising()})
    r = asyncio.run(st.search("meta"))
    assert [o["ticker"] for o in r["options"]] == ["META"] and not r["ambiguous"]
    assert [o["ticker"] for o in asyncio.run(st.search("zzz"))["options"]] == ["ZZZ-EUR"]  # sin acción: la moneda


def test_removing_or_selling_forgets_the_old_alert(tmp_path):
    st = stocks(tmp_path, {"AAA": rising(), "BBB": rising()})
    for t in ("AAA", "BBB"):
        asyncio.run(st.add_watch(t))
        asyncio.run(st.buy(t, 50))
    st.store.write("alerts.json", {"holding:AAA": "MANTENER", "holding:BBB": "MANTENER", "watch:CCC": "x"})
    asyncio.run(st.remove_holding("AAA"))
    asyncio.run(st.sell("BBB"))
    assert st.store.read("alerts.json") == {"watch:CCC": "x"}

# ---------- API ----------

@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "Yahoo", lambda: FakeYahoo({"AAA": rising(), "BTC-EUR": rising()}))
    p = tmp_path / "config.yml"
    p.write_text("modules: {stocks: {enabled: true}}")
    cfg = load_config(str(p), {"PANEL_PIN_HASH": auth.hash_pin("1234"), "PANEL_SECRET": "s",
                               "PANEL_DATA": str(tmp_path / "data")})
    c = TestClient(create_app(cfg, deps=ReadyDeps(cfg.data_dir)))
    assert c.post("/api/login", json={"pin": "1234"}).status_code == 200
    return c


def test_api(api):
    assert api.get("/api/stocks").json()["holdings"] == []
    assert api.post("/api/stocks/watchlist", json={"ticker": "AAA"}).status_code == 200
    assert api.post("/api/stocks/watchlist", json={"ticker": "AAA"}).status_code == 400
    assert api.post("/api/stocks/watchlist/AAA/buy", json={"invested_eur": "mucho"}).status_code == 400
    assert api.post("/api/stocks/watchlist/AAA/buy", json={"invested_eur": 50}).status_code == 200
    assert api.get("/api/stocks").json()["holdings"][0]["ticker"] == "AAA"
    assert api.get("/api/stocks/chart?tickers=AAA&range=mes").json()["AAA"]["prices"]
    assert api.get("/api/stocks/chart?tickers=AAA&range=siglo").status_code == 400
    assert api.get("/api/stocks/history?range=anio").json()["values_eur"]
    assert api.put("/api/stocks/cash", json={"cash_eur": 12.5}).json() == {"cash_eur": 12.5}
    assert api.post("/api/stocks/digest").status_code == 400  # sin Telegram
    assert api.post("/api/stocks/holdings/AAA/sell").status_code == 200
    assert api.get("/modules/stocks/index.js").status_code == 200


def test_api_crypto(api):
    top = api.get("/api/stocks/crypto?limit=2").json()
    assert [c["ticker"] for c in top["coins"]] == ["BTC-EUR", "ETH-EUR"]
    assert top["coins"][0]["market"]["asset"] == "crypto" and top["coins"][1]["recommendation"]["verdict"] == "SIN DATOS"
    assert api.post("/api/stocks/watchlist", json={"ticker": "btc-eur"}).status_code == 200
    assert api.post("/api/stocks/watchlist/BTC-EUR/buy", json={"invested_eur": 20, "quantity": "nada"}).status_code == 400
    h = api.post("/api/stocks/watchlist/BTC-EUR/buy", json={"invested_eur": 20, "quantity": 0.12345678}).json()
    assert h["approx_shares"] == 0.12345678 and h["asset"] == "crypto"
    p = api.get("/api/stocks").json()
    assert p["crypto_positions"] == 1 and p["stock_positions"] == 0
    assert api.get("/api/stocks/crypto?limit=1").json()["coins"][0]["status"] == "held"
    assert [o["ticker"] for o in api.get("/api/stocks/search?q=bitcoin").json()["options"]] == ["BTC-EUR", "BCH-EUR"]
    assert api.delete("/api/stocks/holdings/BTC-EUR").json()["ticker"] == "BTC-EUR"
    assert api.delete("/api/stocks/holdings/BTC-EUR").status_code == 400
    b = api.get("/api/stocks/best?kind=crypto").json()
    assert set(b) == {"items", "per_kind", "missing", "scanned"} and b["missing"] == []
    top = api.get("/api/stocks/etfs?limit=2").json()
    assert top["pool"] == len(E.ETF_POOL) and len(top["etfs"]) == 2


def test_api_needs_login(api):
    api.cookies.clear()
    assert api.get("/api/stocks").status_code == 401


# ---------- Dependencias (de verdad, sin descargar) ----------

class PendingDeps(ReadyDeps):
    def __init__(self, data_dir):
        super().__init__(data_dir)
        self.installed = []

    def ready(self, name):
        return name != "stocks" or "stocks" in self.installed

    async def install(self, name):
        self.installed.append(name)
        from app.jobs import Job
        job = self.jobs[name] = Job(name)
        job.status = "ok"
        return job


def test_module_waits_for_its_deps_then_restarts(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("modules: {stocks: {enabled: true}}")
    cfg = load_config(str(p), {"PANEL_PIN_HASH": auth.hash_pin("1234"), "PANEL_SECRET": "s",
                               "PANEL_DATA": str(tmp_path / "data")})
    restarts, deps = [], PendingDeps(cfg.data_dir)
    app = create_app(cfg, restart=lambda: restarts.append(1), deps=deps)
    with TestClient(app) as c:  # con `with` arranca el lifespan, que es quien descarga
        assert c.post("/api/login", json={"pin": "1234"}).status_code == 200
        me = c.get("/api/me").json()
        assert "stocks" not in me["modules"] and me["deps_pending"] == ["stocks"]
        assert c.get("/api/stocks").status_code != 200
        assert c.get("/modules/stocks/index.js").status_code == 404
        view = next(m for m in c.get("/api/modules").json()["modules"] if m["name"] == "stocks")
        assert view["deps"]["packages"] == ["curl_cffi==0.16.3"]
        for _ in range(50):
            if restarts:
                break
            asyncio.run(asyncio.sleep(0.02))
        assert deps.installed == ["stocks"] and restarts == [1]
        assert c.get("/api/deps/stocks").json()["status"] == "ok"


def test_httpx_does_not_log_the_telegram_token():
    # httpx apunta en INFO la URL de cada petición, y la de Telegram lleva el token del bot
    import logging

    import app.main  # noqa: F401
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
