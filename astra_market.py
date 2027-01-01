"""Layer 4b: live market data with automatic fallback between sources."""
import json
import logging
import time
import urllib.parse
import urllib.request

from astra_exchange import INTERVALS, ExchangeError, to_bybit_symbol

log = logging.getLogger("astra")

SOURCES = [
    ("bybit", "https://api.bybit.com"),
    ("bybit-alt", "https://api.bytick.com"),
    ("binance", "https://data-api.binance.vision"),
]
BYBIT_SOURCES = ("bybit", "bybit-alt")   # two hosts of the same exchange


def _get(url, params, timeout=8):
    full = url + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(urllib.request.Request(full), timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except Exception as exc:
        raise ExchangeError(str(getattr(exc, "reason", exc))[:80])


class MultiSourceClient:
    """Tries Bybit first, then backups, so one blocked host does not stop Astra."""

    RETRY_PRIMARY = 300     # seconds before trying Bybit again after falling back

    def __init__(self):
        self.good = 0
        self.fell_back_at = 0.0

    @property
    def source(self):
        return SOURCES[self.good][0]

    def _try(self, kind, *args):
        errors = []
        if self.good and time.time() - self.fell_back_at >= self.RETRY_PRIMARY:
            self.good = 0
            self.fell_back_at = time.time()
        order = list(range(self.good, len(SOURCES))) + list(range(0, self.good))
        for i in order:
            name, host = SOURCES[i]
            try:
                fn = getattr(self, "_%s_%s" % (kind, "binance" if name == "binance" else "bybit"))
                result = fn(host, *args)
                if i != self.good:
                    self.good = i
                    self.fell_back_at = time.time()
                    log.info("Market data now coming from: %s", name)
                return result
            except ExchangeError as exc:
                errors.append("%s: %s" % (name, exc))
        raise ExchangeError("no market data source reachable (" + " | ".join(errors) + ")")

    def get_price(self, symbol):
        return self._try("price", symbol)

    def get_candles(self, symbol, timeframe="1h", limit=200):
        return self._try("candles", symbol, timeframe, limit)

    def _price_bybit(self, host, symbol):
        d = _get(host + "/v5/market/tickers", {"category": "spot", "symbol": to_bybit_symbol(symbol)})
        if d.get("retCode") != 0 or not d["result"]["list"]:
            raise ExchangeError("bad reply")
        return float(d["result"]["list"][0]["lastPrice"])

    def _candles_bybit(self, host, symbol, timeframe, limit):
        d = _get(host + "/v5/market/kline", {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                             "interval": INTERVALS[timeframe], "limit": limit})
        if d.get("retCode") != 0:
            raise ExchangeError("bad reply")
        return [{"time": int(r[0]), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                 "close": float(r[4]), "volume": float(r[5])} for r in reversed(d["result"]["list"])]

    def _price_binance(self, host, symbol):
        d = _get(host + "/api/v3/ticker/price", {"symbol": to_bybit_symbol(symbol)})
        if "price" not in d:
            raise ExchangeError("bad reply")
        return float(d["price"])

    def _candles_binance(self, host, symbol, timeframe, limit):
        d = _get(host + "/api/v3/klines", {"symbol": to_bybit_symbol(symbol), "interval": timeframe, "limit": limit})
        if not isinstance(d, list):
            raise ExchangeError("bad reply")
        return [{"time": int(r[0]), "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                 "close": float(r[4]), "volume": float(r[5])} for r in d]
