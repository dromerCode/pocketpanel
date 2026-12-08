// Bolsa: cartera, seguimiento, «Descubrir» y ventas. El servidor ya lo da todo en euros.
import { api, el, toast } from "/js/api.js";

const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
let range = "anio";
let data = null;
let timer = null;
let shown = false;  // si se sale de la pestaña con una carga a medias, esa carga no debe volver a programarse
let discover = null;  // lo último que encontró «Descubrir» (se reaprovecha al volver a la pestaña)
let discLimit = 10;
let cryptoTop = null;  // lo último del «Top cripto»
let cryLimit = 10;
let filter = "all";  // Todo / Acciones / Cripto (se recuerda)

try { range = localStorage.getItem("stocks-range") || range; } catch { /* sin almacenamiento */ }
try { filter = localStorage.getItem("stocks-filter") || filter; } catch { /* sin almacenamiento */ }
if (!["all", "stock", "crypto"].includes(filter)) filter = "all";

const money = (v) => (v == null ? "—" : v.toLocaleString("es-ES", { style: "currency", currency: "EUR" }));
// Un precio: con céntimos desde 1 €; por debajo, con 4 cifras significativas (0,7315 €, 0,00000306 €)
const price = (v) => (v == null || Math.abs(v) >= 1 || v === 0 ? money(v)
  : v.toLocaleString("es-ES", { style: "currency", currency: "EUR", minimumFractionDigits: 2,
    maximumFractionDigits: Math.min(20, 3 - Math.floor(Math.log10(Math.abs(v)))) }));
// Lo apuntado al guardarlo, lo que dice Yahoo o, en lo guardado antes de que hubiera cripto, la forma del ticker
const PAIR = /^[A-Z0-9]+-(EUR|USD|USDT|GBP|BTC|ETH)$/;
const isCrypto = (x) => (x.asset || x.market?.asset || (PAIR.test(x.ticker || "") ? "crypto" : "stock")) === "crypto";
const sym = (x) => (isCrypto(x) ? (x.market?.symbol || x.ticker.split("-")[0].replace(/([A-Z])\d+$/, "$1")) : x.ticker);
const shows = (x) => filter === "all" || (filter === "crypto") === isCrypto(x);

// El logotipo de cada moneda va con el panel (coins/, ver LICENSE.txt); la que no esté sale con su inicial
const ICONS = new Set(("BTC ETH XRP BNB SOL TRX DOGE HYPE ADA XMR LINK XLM BCH LTC AVAX UNI SUI HBAR SHIB AAVE DOT ICP ETC " +
  "ATOM NEAR PEPE ALGO POL FIL APT ARB OP USDT USDC").split(" "));
function coin(s) {
  if (ICONS.has(s)) return el("img", { class: "stk-coin", src: `/modules/stocks/coins/${s}.svg`, alt: "" });
  let h = 0;
  for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return el("span", { class: "stk-coin", style: `--coin-h:${h}`, "aria-hidden": "true" }, s.slice(0, 1));
}
const KIND = { ETF: "ETF", MUTUALFUND: "Fondo", INDEX: "Índice" };
// Solo se etiqueta lo que no es una acción ni una cripto (ETF, fondo…): esas ya se distinguen por la tarjeta
const tag = (x) => (!isCrypto(x) && KIND[x.market?.instrument] ? el("span", { class: "stk-tag" }, KIND[x.market.instrument]) : null);
// Cantidades: hasta 8 decimales (satoshis), sin ceros de relleno
const qty = (v) => (v == null ? "—" : v.toLocaleString("es-ES", { maximumFractionDigits: 8 }));
// Capitalización: siempre en millones o en miles de millones, para poder comparar de un vistazo
const bigMoney = (v) => (v == null ? "—" : v >= 1e9
  ? `${(v / 1e9).toLocaleString("es-ES", { maximumFractionDigits: 1 })} mil M €`
  : `${Math.round(v / 1e6).toLocaleString("es-ES")} M €`);
const pct = (v, d = 2) => (v == null ? "" : `${v >= 0 ? "+" : ""}${v.toFixed(d)} %`);
const conf = (c) => ({ ALTA: "ok", MEDIA: "warn", BAJA: "bad" }[c] || "");

function svg(tag, attrs = {}) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
}

function nearest(labels, iso) {
  if (!labels?.length || !iso) return -1;
  const t = Date.parse(iso), a = Date.parse(labels[0]), b = Date.parse(labels[labels.length - 1]);
  const pad = (b - a) * 0.02;
  if (t < a - pad || t > b + pad) return -1;  // la compra cae fuera del rango
  let best = 0;
  labels.forEach((l, i) => { if (Math.abs(Date.parse(l) - t) < Math.abs(Date.parse(labels[best]) - t)) best = i; });
  return best;
}

// Gráfica de línea con zona sombreada y marcas de compra; al pasar el dedo enseña el valor de ese momento
function chart(box, prices, { labels, zone, marks = [], onHover, area = false, h = 56 } = {}) {
  box.replaceChildren();
  const vals = (prices || []).filter((v) => v != null);
  if (vals.length < 2) { box.append(el("p", { class: "muted small" }, "Sin datos para este rango.")); return; }
  const w = 300, pad = 3;
  const lo = Math.min(...vals, ...(zone || [])), hi = Math.max(...vals, ...(zone || [])), span = hi - lo || 1;
  const x = (i) => pad + (i / (prices.length - 1)) * (w - 2 * pad);
  const y = (v) => h - pad - ((v - lo) / span) * (h - 2 * pad);
  const up = vals[vals.length - 1] >= vals[0];
  const color = up ? "var(--accent)" : "var(--danger)";
  const s = svg("svg", { viewBox: `0 0 ${w} ${h}`, preserveAspectRatio: "none", class: up ? "up" : "down" });
  if (zone?.length === 2) {
    s.append(svg("rect", { x: 0, y: y(zone[1]), width: w, height: Math.max(1, y(zone[0]) - y(zone[1])), class: "stk-zone" }));
  }
  for (const iso of marks) {
    const i = nearest(labels, iso);
    if (i >= 0) s.append(svg("line", { x1: x(i), x2: x(i), y1: 0, y2: h, class: "stk-mark" }));
  }
  const pts = prices.map((v, i) => (v == null ? null : `${x(i).toFixed(1)},${y(v).toFixed(1)}`)).filter(Boolean);
  if (area) s.append(svg("path", { d: `M${pts.join(" L")} L${x(prices.length - 1)},${h} L${x(0)},${h} Z`, fill: color, opacity: 0.1 }));
  s.append(svg("path", { d: `M${pts.join(" L")}`, fill: "none", stroke: color, "stroke-width": area ? 2 : 1.6,
    "vector-effect": "non-scaling-stroke" }));
  const cursor = svg("line", { y1: 0, y2: h, class: "stk-cursor", opacity: 0 });
  s.append(cursor);
  box.append(s);
  if (!onHover) return;
  const move = (e) => {
    const r = s.getBoundingClientRect();
    const i = Math.max(0, Math.min(prices.length - 1, Math.round(((e.clientX - r.left) / r.width * w - pad) / (w - 2 * pad) * (prices.length - 1))));
    if (prices[i] == null) return;
    cursor.setAttribute("x1", x(i)); cursor.setAttribute("x2", x(i)); cursor.setAttribute("opacity", 1);
    onHover(i);
  };
  const leave = () => { cursor.setAttribute("opacity", 0); onHover(null); };
  s.addEventListener("pointermove", move);
  s.addEventListener("pointerdown", move);
  s.addEventListener("pointerleave", leave);
  s.addEventListener("pointerup", (e) => { if (e.pointerType !== "mouse") leave(); });
}

function when(iso, withTime) {
  const d = new Date(iso);
  return d.toLocaleDateString("es-ES", { day: "numeric", month: "short", year: withTime ? undefined : "numeric" })
    + (withTime ? ` · ${d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" })}` : "");
}

async function act(fn, ok) {
  try {
    await fn();
    if (ok) toast(ok);
    await load();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------- Tarjetas ---------- */

function reasons(rec) {
  if (!rec.detail?.length) return el("p", { class: "muted small" }, rec.reason);
  return el("details", { class: "stk-why" }, el("summary", {}, rec.reason),
    el("ul", {}, rec.detail.map((d) => el("li", {}, d))));
}

function card(item, { rank, extra, actions, zone } = {}) {
  const m = item.market || {}, rec = item.recommendation || {};
  const priceEl = el("span", { class: "stk-price mono" }, price(m.price_eur));
  const change = el("span", { class: `stk-chg ${(m.change_pct || 0) >= 0 ? "up" : "down"}` }, m.change_pct != null ? pct(m.change_pct) : "");
  const slot = el("div", { class: "stk-chart", "data-ticker": item.ticker });
  slot._opts = { zone, price: priceEl, change, buy: item.bought_at };
  const cry = isCrypto(item);
  return el("article", { class: `stk-card${cry ? " is-crypto" : ""}` },
    el("div", { class: "stk-head" },
      cry ? coin(sym(item)) : null,
      el("div", { class: "stk-name" },
        el("b", {}, rank ? el("span", { class: "muted" }, `#${rank} `) : null, sym(item), rank ? null : [" ", tag(item) || ""]),
        el("span", { class: "muted small ellipsis" }, item.name || m.name || "")),
      el("span", { class: `badge ${conf(rec.confidence)}` }, rec.verdict || "—",
        rec.confidence && rec.confidence !== "N/A" ? ` · ${rec.confidence}` : "")),
    el("div", { class: "stk-price-row" }, priceEl, change),
    twin(item), slot, extra, reasons(rec), actions);
}

// «BTC» de bolsa es un ETF, no Bitcoin. Lo guardado así no se cambia solo: se avisa y se ofrece seguir la cripto
function twin(item) {
  const t = item.market?.crypto_twin;
  if (!t || isCrypto(item)) return null;
  const s = t.split("-")[0].replace(/([A-Z])\d+$/, "$1");
  const known = data && [...data.holdings, ...data.watchlist].some((x) => x.ticker === t);
  return el("p", { class: "stk-twin small" }, `Esto es «${item.ticker}» de bolsa (${KIND[item.market?.instrument] || "acción"}), no la criptomoneda ${s}. `,
    known ? el("span", { class: "muted" }, `${s} cripto ya está en tu lista.`)
      : el("button", { class: "linklike", onclick: () => act(() => api("/api/stocks/watchlist", { method: "POST", body: { ticker: t } }), `${s} (cripto) en seguimiento`) },
        `Seguir ${s} cripto`));
}

function holdingCard(h) {
  const extra = el("div", { class: "stk-kv small" },
    el("span", {}, "Invertido ", el("b", {}, money(h.invested_eur))),
    el("span", {}, "Vale ", el("b", {}, money(h.value_eur))),
    el("span", { class: (h.pl_eur || 0) >= 0 ? "up" : "down" }, el("b", {}, `${h.pl_eur >= 0 ? "+" : ""}${money(h.pl_eur)} (${pct(h.pl_pct, 1)})`)),
    isCrypto(h) ? el("span", {}, "Tienes ", el("b", { class: "mono" }, `${qty(h.approx_shares)} ${sym(h)}`)) : null);
  const s = sym(h);
  const sell = el("button", { class: "btn btn-sm btn-danger", onclick: () => {
    if (!confirm(`¿Has vendido ${s}?\n\nSe quita de la cartera y se apunta la venta al precio de ahora. No se ejecuta ninguna orden: hazla en tu bróker.`)) return;
    act(() => api(`/api/stocks/holdings/${h.ticker}/sell`, { method: "POST" }), `${s} vendida`);
  } }, "Vender");
  // Para un apunte equivocado (p. ej. el ETF «BTC» en vez de Bitcoin): fuera sin venta, lo invertido vuelve al efectivo
  const drop = el("button", { class: "btn btn-sm stk-drop", title: "Quitar sin apuntar venta", "aria-label": `Quitar ${s} sin apuntar venta`, onclick: () => {
    if (!confirm(`¿Quitar ${s} de la cartera sin apuntar ninguna venta?\n\nPara compras apuntadas por error: los ${money(h.invested_eur)} invertidos vuelven al efectivo y no cuenta como ganancia ni pérdida.`)) return;
    act(() => api(`/api/stocks/holdings/${h.ticker}`, { method: "DELETE" }), `${s} quitada`);
  } }, "Quitar");
  return card(h, { extra, actions: el("div", { class: "btn-row" }, sell, drop) });
}

function watchCard(w) {
  const m = w.market || {}, s = sym(w), cry = isCrypto(w);
  const zone = w.entry_zone && m.rate ? w.entry_zone.map((v) => v / m.rate) : null;
  const extra = el("div", { class: "stk-kv small" },
    el("span", {}, "Zona ", el("b", {}, zone ? `${price(zone[0])} – ${price(zone[1])}` : "—")),
    el("span", {}, "RSI ", el("b", {}, m.coarse ? "—" : m.rsi14 ?? "—")));
  const amount = el("input", { type: "number", step: "any", inputmode: "decimal", placeholder: "€ a invertir" });
  // En cripto el exchange dice exactamente cuánto recibes (con la comisión y el diferencial ya descontados)
  const units = cry ? el("input", { type: "text", inputmode: "decimal", placeholder: `${s} recibidos`, autocomplete: "off",
    title: "Opcional: la cantidad exacta que te dio el exchange. Sin ella se calcula con el precio de ahora." }) : null;
  const buy = el("button", { class: "btn btn-sm btn-primary", onclick: () => {
    const v = parseFloat(amount.value);
    if (!(v > 0)) { amount.focus(); toast("Escribe cuántos € has invertido", true); return; }
    const q = units?.value.trim() ? Number(units.value.trim().replace(",", ".")) : null;
    if (q != null && !(q > 0)) { units.focus(); toast(`La cantidad de ${s} tiene que ser un número mayor que 0`, true); return; }
    if (!confirm(`¿Apunto la compra de ${q ? `${qty(q)} ${s}` : s} por ${money(v)}?\n\nNo se ejecuta ninguna orden: hazla en tu bróker.`)) return;
    act(() => api(`/api/stocks/watchlist/${w.ticker}/buy`, { method: "POST", body: { invested_eur: v, ...(q ? { quantity: q } : {}) } }), `${s} a cartera`);
  } }, "Comprar");
  const drop = el("button", { class: "btn btn-sm", "aria-label": `Dejar de seguir ${s}`, onclick: () => {
    if (confirm(`¿Dejar de seguir ${s}?`)) act(() => api(`/api/stocks/watchlist/${w.ticker}`, { method: "DELETE" }));
  } }, "✕");
  return card(w, { zone, extra, actions: el("div", { class: `stk-buy${cry ? " stk-buy-wrap" : ""}` }, amount, units, buy, drop) });
}

function discoverCard(p, i) {
  const add = el("button", { class: "btn btn-sm", onclick: async () => {
    add.disabled = true;
    add.textContent = "Añadiendo…";
    try {
      await api("/api/stocks/watchlist", { method: "POST", body: { ticker: p.ticker } });
      add.textContent = "✓ En seguimiento";
      discover.picks = discover.picks.filter((x) => x.ticker !== p.ticker);
      load();
    } catch (e) {
      add.disabled = false;
      add.textContent = "+ Seguir";
      toast(e.message, true);
    }
  } }, "+ Seguir");
  return card(p, { rank: i + 1, actions: el("div", { class: "btn-row" }, add) });
}

function cryptoCard(c) {
  const m = c.market || {};
  const extra = el("div", { class: "stk-kv small" },
    c.market_cap_eur ? el("span", {}, "Capitalización ", el("b", {}, bigMoney(c.market_cap_eur))) : null,
    el("span", {}, "RSI ", el("b", {}, m.coarse ? "—" : m.rsi14 ?? "—")),
    m.change_5d_pct != null ? el("span", { class: m.change_5d_pct >= 0 ? "up" : "down" }, "7 días ", el("b", {}, pct(m.change_5d_pct, 1))) : null);
  const add = el("button", { class: "btn btn-sm", disabled: !!c.status, onclick: async () => {
    add.disabled = true;
    add.textContent = "Añadiendo…";
    try {
      await api("/api/stocks/watchlist", { method: "POST", body: { ticker: c.ticker } });
      c.status = "watched";
      add.textContent = "✓ En seguimiento";
      load();
    } catch (e) {
      add.disabled = false;
      add.textContent = "+ Seguir";
      toast(e.message, true);
    }
  } }, { held: "✓ En cartera", watched: "✓ En seguimiento" }[c.status] || "+ Seguir");
  return card(c, { rank: c.rank, extra, actions: el("div", { class: "btn-row" }, add) });
}

/* ---------- Pintar ---------- */

function render() {
  const d = data;
  const total = d.value_eur + Math.max(d.cash_eur, 0);
  const cash = el("button", { class: "linklike", title: "Cambiar", onclick: () => {
    const v = prompt("Efectivo disponible (€):", String(d.cash_eur).replace(".", ","));
    if (v == null) return;
    act(() => api("/api/stocks/cash", { method: "PUT", body: { cash_eur: Number(v.replace(",", ".")) } }), "Efectivo cambiado");
  } }, money(d.cash_eur), " ✎");
  const pl = d.value_eur - d.invested_eur;
  $("stk-totals").replaceChildren(
    el("span", {}, "Total ", el("b", {}, money(total))),
    el("span", {}, "Efectivo ", cash),
    el("span", {}, "Invertido ", el("b", {}, money(d.invested_eur))),
    d.invested_eur ? el("span", { class: pl >= 0 ? "up" : "down" }, "Abierto ", el("b", {}, `${pl >= 0 ? "+" : ""}${money(pl)}`)) : null,
    el("span", { class: d.realized_pl_eur >= 0 ? "up" : "down" }, "Cerrado ", el("b", {}, `${d.realized_pl_eur >= 0 ? "+" : ""}${money(d.realized_pl_eur)}`)));
  // Acciones y cripto tienen cada una su máximo; lo de cripto solo sale si tienes o sigues alguna (o si filtras por ella)
  const anyCrypto = d.crypto_positions || d.watchlist.some(isCrypto);
  const stockCount = `${d.stock_positions ?? d.holdings.length}/${d.max_positions}`;
  const cryCount = `cripto ${d.crypto_positions ?? 0}/${d.max_crypto ?? 0}`;
  $("stk-pos-count").textContent = filter === "stock" ? stockCount : filter === "crypto" ? cryCount
    : stockCount + (anyCrypto ? ` · ${cryCount}` : "");
  const what = { all: "", stock: " de acciones", crypto: " de cripto" }[filter];
  const holdings = d.holdings.filter(shows), watch = d.watchlist.filter(shows), sold = d.sold.filter(shows);
  $("stk-holdings").replaceChildren(...(holdings.length ? holdings.map(holdingCard)
    : [el("p", { class: "muted small" }, `Sin posiciones${what}.`)]));
  $("stk-watch").replaceChildren(...(watch.length ? watch.map(watchCard)
    : [el("p", { class: "muted small" }, filter === "all" ? "No sigues ningún valor." : `No sigues nada${what}.`)]));
  $("stk-sold").replaceChildren(...sold.slice(0, 12).map((s) => {
    const r = s.realized_pl_eur;  // en euros, con el cambio de cada momento
    return el("li", {}, el("span", {}, el("b", {}, sym(s)), " ", tag(s) || "", el("span", { class: "muted small" }, ` ${when(s.sold_at)}`)),
      el("span", { class: `mono ${r >= 0 ? "up" : "down"}` }, `${r >= 0 ? "+" : ""}${money(r)}${s.invested_eur ? ` (${pct(r / s.invested_eur * 100, 1)})` : ""}`));
  }));
  if (!sold.length) $("stk-sold").append(el("li", { class: "muted small" }, "Nada todavía."));
  renderDiscover();
  renderCrypto();
}

// El filtro Todo / Acciones / Cripto: qué tarjetas y qué secciones se ven. Lo oculto ni se pide al servidor
function applyFilter() {
  for (const b of document.querySelectorAll("#stk-filter .seg-btn")) b.classList.toggle("active", b.dataset.filter === filter);
  $("stk-sec-disc").hidden = filter === "crypto";
  $("stk-sec-cry").hidden = filter === "stock";
  $("view-stocks").dataset.filter = filter;
}

function renderCrypto() {
  if (!cryptoTop || filter === "stock") return;
  if (data) {  // lo que acabas de seguir, comprar o vender, sin volver a preguntar a Yahoo
    const held = new Set(data.holdings.map((h) => h.ticker)), watched = new Set(data.watchlist.map((w) => w.ticker));
    for (const c of cryptoTop.coins) c.status = held.has(c.ticker) ? "held" : watched.has(c.ticker) ? "watched" : null;
  }
  $("stk-crypto").replaceChildren(...(cryptoTop.coins.length ? cryptoTop.coins.map(cryptoCard)
    : [el("p", { class: "muted small" }, "Sin datos de cripto ahora mismo.")]));
  const more = $("stk-cry-more");
  more.hidden = cryptoTop.pool <= 10;
  more.textContent = cryLimit >= 20 ? "Top 10" : "Top 20";
  charts(cryptoTop.coins.map((c) => c.ticker));
}

function renderDiscover() {
  const box = $("stk-discover");
  if (!discover || filter === "crypto") return;
  box.replaceChildren(...(discover.picks.length ? discover.picks.map(discoverCard)
    : [el("p", { class: "muted small" }, `Nada en zona de compra ni de entrada ahora mismo (${discover.scanned} revisadas).`)]));
  const more = $("stk-disc-more");
  more.hidden = discover.total_candidates <= 10;
  more.textContent = discLimit >= 20 ? "Top 10" : `Top 20 (${discover.total_candidates})`;
  charts(discover.picks.map((p) => p.ticker));
}

async function charts(tickers) {
  if (!tickers.length) return;
  let c;
  try {
    c = await api(`/api/stocks/chart?tickers=${tickers.join(",")}&range=${range}`);
  } catch { return; }
  const zoneOn = range === "anio" || range === "mes";
  for (const slot of document.querySelectorAll("#view-stocks .stk-chart[data-ticker]")) {
    const s = c[slot.dataset.ticker];
    if (!s) continue;
    const o = slot._opts || {};
    const live = o.price?.textContent;
    chart(slot, s.prices, { labels: s.labels, zone: zoneOn ? o.zone : null, marks: o.buy ? [o.buy] : [],
      onHover: (i) => { if (o.price) o.price.textContent = i == null ? live : price(s.prices[i]); } });
    if (o.change && s.prices.length > 1) {  // la variación del rango elegido
      const a = s.prices.find((v) => v != null), b = s.prices[s.prices.length - 1];
      o.change.textContent = pct((b - a) / a * 100);
      o.change.className = `stk-chg ${b >= a ? "up" : "down"}`;
    }
  }
}

async function hero() {
  let hst;
  try {
    hst = await api(`/api/stocks/history?range=${range}`);
  } catch { return; }
  const v = hst.values_eur;
  if (!v.length) {
    $("stk-value").textContent = money(data?.value_eur);
    $("stk-sub").textContent = data?.holdings.length ? "Sin datos para este rango" : "Sin posiciones abiertas";
    $("stk-hero-chart").replaceChildren();
    return;
  }
  const last = v[v.length - 1], change = (last - v[0]) / v[0] * 100;
  const sub = () => { $("stk-sub").replaceChildren(el("span", { class: change >= 0 ? "up" : "down" }, pct(change, 1)), " en el rango"); };
  $("stk-value").textContent = money(last);
  sub();
  chart($("stk-hero-chart"), v, { labels: hst.labels, marks: hst.buy_dates, area: true, h: 110, onHover: (i) => {
    if (i == null) { $("stk-value").textContent = money(last); sub(); return; }
    $("stk-value").textContent = money(v[i]);
    $("stk-sub").textContent = when(hst.labels[i], range === "dia" || range === "semana");
  } });
}

async function load() {
  try {
    data = await api("/api/stocks");
  } catch (e) {
    if (e.message !== "no autenticado") $("stk-sub").textContent = e.message;
    return;
  }
  render();
  await Promise.all([hero(), charts([...data.holdings, ...data.watchlist].filter(shows).map((x) => x.ticker))]);
  clearTimeout(timer);
  if (shown) timer = setTimeout(load, data.market_open ? 60_000 : 300_000);
}

async function scan(limit) {
  discLimit = limit;
  const btn = $("stk-disc-btn");
  btn.disabled = true;
  $("stk-discover").replaceChildren(el("p", { class: "muted small" }, "Revisando la lista… (la primera vez tarda unos 20 s)"));
  try {
    discover = await api(`/api/stocks/discover?limit=${limit}`);
    renderDiscover();
  } catch (e) {
    $("stk-discover").replaceChildren(el("p", { class: "form-error" }, e.message));
  } finally {
    btn.disabled = false;
    btn.textContent = "Refrescar";
  }
}

async function scanCrypto(limit) {
  cryLimit = limit;
  const btn = $("stk-cry-btn");
  btn.disabled = true;
  $("stk-crypto").replaceChildren(el("p", { class: "muted small" }, "Mirando las monedas…"));
  try {
    cryptoTop = await api(`/api/stocks/crypto?limit=${limit}`);
    renderCrypto();
  } catch (e) {
    $("stk-crypto").replaceChildren(el("p", { class: "form-error" }, e.message));
  } finally {
    btn.disabled = false;
    btn.textContent = "Refrescar";
  }
}

/* ---------- Seguir: buscar por ticker, símbolo o nombre ---------- */

let searchTimer = null;

async function lookup(q) {
  try {
    return await api(`/api/stocks/search?q=${encodeURIComponent(q)}`);
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

function follow(ticker) {
  const f = $("stk-add");
  act(async () => {
    await api("/api/stocks/watchlist", { method: "POST", body: { ticker, entry_low: f.low.value, entry_high: f.high.value } });
    f.reset();
    $("stk-options").replaceChildren();
  }, "Añadido a seguimiento");
}

// Lo que puede ser lo escrito, la cripto primero y cada una con su etiqueta: tocar una la sigue
function options(res, q) {
  const box = $("stk-options");
  if (!res.options.length) {
    box.replaceChildren(el("p", { class: "muted small" }, `Nada con «${q}». Prueba con el ticker (AAPL, SAN.MC) o el nombre de la moneda.`));
    return;
  }
  const head = res.ambiguous ? `«${q.toUpperCase()}» puede ser más de una cosa:`
    : res.options.length > 1 ? "¿Cuál?" : null;
  box.replaceChildren(head ? el("p", { class: "muted small" }, head) : null, ...res.options.map((o) => {
    const status = { held: "En cartera", watched: "Ya la sigues" }[o.status];
    return el("button", { type: "button", class: `stk-option${o.asset === "crypto" ? " is-crypto" : ""}`, disabled: !!status,
      onclick: () => follow(o.ticker) },
      o.asset === "crypto" ? coin(o.symbol) : null,
      el("span", { class: "stk-option-main" },
        el("b", {}, o.symbol, " ", el("span", { class: `stk-tag${o.asset === "crypto" ? " stk-tag-crypto" : ""}` }, o.kind)),
        el("span", { class: "muted small ellipsis" }, o.name + (o.exchange ? ` · ${o.exchange}` : "") + (o.ticker !== o.symbol ? ` · ${o.ticker}` : ""))),
      el("span", { class: "small muted" }, status || "+ Seguir"));
  }));
}

/* ---------- Ciclo de vida ---------- */

export function init() {
  for (const b of document.querySelectorAll("#stk-range .seg-btn")) {
    b.classList.toggle("active", b.dataset.range === range);
    b.onclick = () => {
      range = b.dataset.range;
      try { localStorage.setItem("stocks-range", range); } catch { /* sin almacenamiento */ }
      for (const o of document.querySelectorAll("#stk-range .seg-btn")) o.classList.toggle("active", o === b);
      hero();
      charts([...document.querySelectorAll("#view-stocks .stk-chart[data-ticker]")].map((s) => s.dataset.ticker));
    };
  }
  $("stk-disc-btn").onclick = () => scan(discLimit);
  $("stk-disc-more").onclick = () => scan(discLimit >= 20 ? 10 : 20);
  $("stk-cry-btn").onclick = () => scanCrypto(cryLimit);
  $("stk-cry-more").onclick = () => scanCrypto(cryLimit >= 20 ? 10 : 20);
  for (const b of document.querySelectorAll("#stk-filter .seg-btn")) {
    b.onclick = () => {
      filter = b.dataset.filter;
      try { localStorage.setItem("stocks-filter", filter); } catch { /* sin almacenamiento */ }
      applyFilter();
      if (!data) return;
      render();
      charts([...data.holdings, ...data.watchlist].filter(shows).map((x) => x.ticker));
      scanVisible();
    };
  }
  applyFilter();
  const f = $("stk-add");
  f.ticker.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = f.ticker.value.trim();
    if (q.length < 2) { $("stk-options").replaceChildren(); return; }
    searchTimer = setTimeout(async () => {
      const res = await lookup(q);
      if (res && f.ticker.value.trim() === q) options(res, q);
    }, 350);
  });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = f.ticker.value.trim();
    if (!q) return;
    clearTimeout(searchTimer);
    const res = await lookup(q);
    const opts = (res?.options || []).filter((o) => !o.status);
    // Una sola posibilidad (AAPL, BTC-EUR): directo. Varias (BTC: cripto y ETF; bitcoin: Bitcoin y Bitcoin Cash): elige
    if (res && res.options.length > 1) {
      options(res, q);
      toast("Elige cuál de las opciones quieres seguir");
      return;
    }
    follow(opts[0]?.ticker || q);
  });
  $("stk-digest").onclick = () => act(async () => {
    const r = await api("/api/stocks/digest", { method: "POST" });
    toast(`Enviado: ${r.sent} valores`);
  });
}

// «Descubrir» y el top cripto se piden la primera vez que se ven (con el filtro, solo el que toca)
function scanVisible() {
  if (!discover && filter !== "crypto") scan(discLimit);
  if (!cryptoTop && filter !== "stock") scanCrypto(cryLimit);
}

export function show() {
  shown = true;
  load();
  scanVisible();
}

export function hide() {
  shown = false;
  clearTimeout(timer);
}

export async function loadCard() {
  // La gráfica, con el mismo rango que la pestaña Bolsa; las series las cachea el servidor 5 min
  api(`/api/stocks/history?range=${range}`)
    .then((h) => chart($("stk-card-chart"), h.values_eur, { labels: h.labels, marks: h.buy_dates, area: true, h: 64 }))
    .catch(() => $("stk-card-chart").replaceChildren());
  try {
    const d = await api("/api/stocks");
    const pl = d.value_eur - d.invested_eur;
    const today = d.holdings.reduce((s, h) => s + (h.value_eur || 0) * (h.market?.change_pct || 0) / (100 + (h.market?.change_pct || 0)), 0);
    $("stk-card-value").textContent = money(d.value_eur + Math.max(d.cash_eur, 0));
    $("stk-card-sub").textContent = d.holdings.length
      ? `${d.holdings.length} posiciones · hoy ${today >= 0 ? "+" : ""}${money(today)} · abierto ${pl >= 0 ? "+" : ""}${money(pl)}`
      : "Sin posiciones abiertas";
  } catch (e) {
    if (e.message !== "no autenticado") $("stk-card-sub").textContent = e.message;
  }
}
