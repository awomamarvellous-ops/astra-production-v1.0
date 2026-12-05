"""Layer 12: which coins are worth watching, judged from Bybit's OWN public data (never from another exchange)."""
import re

from astra_exchange import ExchangeError
from astra_market import _get

HOSTS = ["https://api.bybit.com", "https://api.bytick.com"]
STABLE_BASES = {"USDC", "USDE", "FDUSD", "TUSD", "DAI", "USDD", "PYUSD", "EUR", "AEUR", "USD1", "RLUSD", "USDP"}
LEVERAGED = re.compile(r"(\d+[LS]|UP|DOWN)$")


def bybit_public(path, params):
    """Public Bybit data only. Tries Bybit's two hosts; raises if neither answers."""
    last = None
    for host in HOSTS:
        try:
            d = _get(host + path, params)
        except ExchangeError as exc:
            last = exc
            continue
        if d.get("retCode") != 0:
            last = ExchangeError("Bybit error %s: %s" % (d.get("retCode"), d.get("retMsg")))
            continue
        return d["result"]
    raise last or ExchangeError("Bybit public data unreachable")


def instrument_ok(symbol):
    """(True, '') when Bybit lists the pair as a tradable USDT spot market."""
    res = bybit_public("/v5/market/instruments-info", {"category": "spot", "symbol": symbol.replace("/", "")})
    rows = res.get("list", [])
    if not rows:
        return False, "Bybit has no spot market called %s" % symbol
    r = rows[0]
    if r.get("status") != "Trading":
        return False, "%s is not trading right now (status %s)" % (symbol, r.get("status"))
    if r.get("quoteCoin") != "USDT":
        return False, "only USDT pairs are supported"
    return True, ""


def screen(min_turnover=5e6, max_spread_pct=0.10, top=15):
    """Rank Bybit spot USDT markets by 24h turnover (in USDT), keeping tight spreads. Returns (rows, total_seen)."""
    tickers = bybit_public("/v5/market/tickers", {"category": "spot"}).get("list", [])
    tradable, cursor = set(), None
    for _ in range(6):
        params = {"category": "spot", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        page = bybit_public("/v5/market/instruments-info", params)
        for r in page.get("list", []):
            if r.get("status") == "Trading" and r.get("quoteCoin") == "USDT" and r.get("baseCoin") not in STABLE_BASES \
                    and not LEVERAGED.search(r.get("baseCoin", "")):
                tradable.add(r["symbol"])
        cursor = page.get("nextPageCursor")
        if not cursor:
            break
    rows = []
    for t in tickers:
        if t.get("symbol") not in tradable:
            continue
        try:
            bid, ask, turnover = float(t["bid1Price"]), float(t["ask1Price"]), float(t["turnover24h"])
        except (KeyError, ValueError):
            continue
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        spread = (ask - bid) / ((ask + bid) / 2) * 100
        if turnover >= min_turnover and spread <= max_spread_pct:
            rows.append({"symbol": t["symbol"][:-4] + "/USDT", "turnover": turnover, "spread_pct": spread})
    rows.sort(key=lambda r: -r["turnover"])
    return rows[:top], len(tradable)


def simulate_buy(asks, usd):
    """Walk the ask side of an order book. asks: [(price, size)] best first. Returns (avg_price, slippage_pct, filled_usd)."""
    left, qty, spent = usd, 0.0, 0.0
    for price, size in asks:
        take = min(left, price * size)
        qty += take / price
        spent += take
        left -= take
        if left <= 1e-9:
            break
    if qty <= 0:
        return 0.0, 0.0, 0.0
    avg = spent / qty
    return avg, (avg - asks[0][0]) / asks[0][0] * 100, spent


def book_slippage(symbol, usd):
    res = bybit_public("/v5/market/orderbook", {"category": "spot", "symbol": symbol.replace("/", ""), "limit": 50})
    asks = [(float(p), float(s)) for p, s in res.get("a", [])]
    bids = [(float(p), float(s)) for p, s in res.get("b", [])]
    if not asks or not bids:
        raise ExchangeError("empty order book")
    avg, slip, filled = simulate_buy(asks, usd)
    within = sum(p * s for p, s in asks if p <= asks[0][0] * 1.01)
    return {"best_ask": asks[0][0], "best_bid": bids[0][0], "spread_pct": (asks[0][0] - bids[0][0]) / ((asks[0][0] + bids[0][0]) / 2) * 100,
            "avg_price": avg, "slippage_pct": slip, "filled_usd": filled, "depth_1pct_usd": within, "complete": filled >= usd * 0.999}
