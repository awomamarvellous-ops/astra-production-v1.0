"""Layer 4a: Bybit DEMO account client. The base URL is fixed to Bybit's demo server."""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEMO_URL = "https://api-demo.bybit.com"
INTERVALS = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "D"}


class ExchangeError(Exception):
    """Network problem or unexpected reply."""


class BybitAPIError(ExchangeError):
    """Bybit answered and explicitly refused (retCode != 0)."""

    def __init__(self, code, msg):
        super().__init__("Bybit error %s: %s" % (code, msg))
        self.code = code


def to_bybit_symbol(symbol):
    return symbol.replace("/", "").upper()


class DemoClient:
    """Signed requests to api-demo.bybit.com. Cannot reach the live exchange by construction."""

    def __init__(self, api_key, api_secret, timeout=12):
        if not api_key or not api_secret:
            raise ValueError("Demo API key and secret are required")
        self.api_key, self.api_secret, self.timeout = api_key, api_secret, timeout
        self.base = DEMO_URL

    # ----- low level -----
    def _request(self, method, path, params=None, body=None, signed=True):
        query = urllib.parse.urlencode(params) if params else ""
        payload = json.dumps(body, separators=(",", ":")) if body is not None else ""
        headers = {"Content-Type": "application/json"}
        if signed:
            ts, recv = str(int(time.time() * 1000)), "5000"
            to_sign = ts + self.api_key + recv + (payload if method == "POST" else query)
            sig = hmac.new(self.api_secret.encode(), to_sign.encode(), hashlib.sha256).hexdigest()
            headers.update({"X-BAPI-API-KEY": self.api_key, "X-BAPI-TIMESTAMP": ts,
                            "X-BAPI-RECV-WINDOW": recv, "X-BAPI-SIGN": sig})
        url = self.base + path + ("?" + query if query else "")
        req = urllib.request.Request(url, data=payload.encode() if method == "POST" else None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise ExchangeError("HTTP %s: %s" % (exc.code, exc.read().decode()[:150]))
        except Exception as exc:
            raise ExchangeError("Network error: %s" % str(getattr(exc, "reason", exc))[:100])
        if data.get("retCode") != 0:
            raise BybitAPIError(data.get("retCode"), data.get("retMsg"))
        return data.get("result", {})

    # ----- account -----
    def _wallet(self):
        res = self._request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        if not res.get("list"):
            raise ExchangeError("empty wallet reply")
        return res["list"][0]

    def total_equity(self):
        return float(self._wallet().get("totalEquity") or 0)

    def coin_balance(self, coin):
        for c in self._wallet().get("coin", []):
            if c.get("coin") == coin:
                return max(float(c.get("walletBalance") or 0) - float(c.get("locked") or 0), 0.0)
        return 0.0

    def api_key_info(self):
        return self._request("GET", "/v5/user/query-api")

    def wallet_balances(self):
        return {c["coin"]: float(c.get("walletBalance") or 0) for c in self._wallet().get("coin", [])}

    def _pages(self, path, params, max_pages=200):
        """Every page of a list, or an error. A partial list is never returned."""
        out, cursor, seen = [], "", set()
        for _ in range(max_pages):
            res = self._request("GET", path, dict(params, cursor=cursor) if cursor else dict(params))
            out += res.get("list", [])
            cursor = res.get("nextPageCursor") or ""
            if not cursor:
                return out
            if cursor in seen:
                raise ExchangeError("pagination repeated a page on %s" % path)
            seen.add(cursor)
        raise ExchangeError("too many pages on %s" % path)

    def open_orders(self, symbol):
        """All resting orders, including stop and target (conditional) orders."""
        out = {}
        for kind in ("Order", "StopOrder", "tpslOrder"):
            for o in self._pages("/v5/order/realtime", {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                                        "orderFilter": kind, "limit": 50}):
                out[o.get("orderId")] = {"orderId": o.get("orderId"), "link": o.get("orderLinkId", ""), "side": o.get("side"),
                                         "status": o.get("orderStatus")}
        return list(out.values())

    @staticmethod
    def _fill(e):
        return {"orderId": e.get("orderId"), "link": e.get("orderLinkId", ""), "side": e.get("side"),
                "qty": float(e.get("execQty") or 0), "time": int(e.get("execTime") or 0), "exec_id": e.get("execId") or "",
                "price": float(e.get("execPrice") or 0), "fee": float(e.get("execFee") or 0), "fee_coin": e.get("feeCurrency", "")}

    def execution_history(self, symbol, start_ms, end_ms):
        """Every fill in a period, walked in the 7-day windows Bybit allows. Duplicates across windows are removed."""
        out, window = {}, 7 * 86_400_000
        while start_ms < end_ms:
            stop = min(start_ms + window, end_ms)
            for n, e in enumerate(self._pages("/v5/execution/list", {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                                                    "startTime": start_ms, "endTime": stop, "limit": 100})):
                out[e.get("execId") or "noid-%d-%d" % (start_ms, n)] = self._fill(e)
            start_ms = stop
        return sorted(out.values(), key=lambda f: (f["time"], f["exec_id"]))

    def recent_executions(self, symbol, hours=24):
        now = int(time.time() * 1000)
        return self.execution_history(symbol, now - int(hours * 3_600_000), now + 60_000)

    def apply_funds(self, coin, amount):
        return self._request("POST", "/v5/account/demo-apply-money",
                             body={"adjustType": 0, "utaDemoApplyMoney": [{"coin": coin, "amountStr": str(amount)}]})

    # ----- market rules -----
    def instrument_rules(self, symbol):
        res = self._request("GET", "/v5/market/instruments-info",
                            {"category": "spot", "symbol": to_bybit_symbol(symbol)}, signed=False)
        if not res.get("list"):
            raise ExchangeError("unknown symbol %s" % symbol)
        lot = res["list"][0].get("lotSizeFilter", {})
        return {"step": lot.get("basePrecision", "0.000001"),
                "min_qty": float(lot.get("minOrderQty") or 0),
                "min_amt": float(lot.get("minOrderAmt") or 0),
                "tick": res["list"][0].get("priceFilter", {}).get("tickSize") or "0.00000001"}

    # ----- orders -----
    def market_order(self, symbol, side, qty_str, link_id):
        res = self._request("POST", "/v5/order/create", body={
            "category": "spot", "symbol": to_bybit_symbol(symbol), "side": side,
            "orderType": "Market", "qty": qty_str, "marketUnit": "baseCoin", "orderLinkId": link_id})
        return res["orderId"]

    # ----- resting stop-loss / take-profit (spot conditional orders: coins are not locked until triggered) -----
    def trigger_order(self, symbol, qty_str, trigger_str, link_id):
        res = self._request("POST", "/v5/order/create", body={
            "category": "spot", "symbol": to_bybit_symbol(symbol), "side": "Sell", "orderType": "Market", "qty": qty_str,
            "marketUnit": "baseCoin", "triggerPrice": trigger_str, "orderFilter": "StopOrder", "orderLinkId": link_id})
        return res["orderId"]

    def order_by_link(self, symbol, link_id):
        """Current state of one order, whether it is still waiting, has triggered, or is history."""
        base = {"category": "spot", "symbol": to_bybit_symbol(symbol), "orderLinkId": link_id, "limit": 5}
        for path, extra in (("/v5/order/realtime", {"orderFilter": "StopOrder"}), ("/v5/order/history", {}),
                            ("/v5/order/realtime", {})):
            rows = self._request("GET", path, dict(base, **extra)).get("list", [])
            if rows:
                o = rows[0]
                return {"orderId": o.get("orderId"), "status": o.get("orderStatus"), "qty": float(o.get("cumExecQty") or 0),
                        "side": o.get("side"), "order_qty": float(o.get("qty") or 0), "trigger": float(o.get("triggerPrice") or 0)}
        return None

    def cancel_trigger(self, symbol, link_id):
        self._request("POST", "/v5/order/cancel", body={"category": "spot", "symbol": to_bybit_symbol(symbol),
                                                        "orderLinkId": link_id, "orderFilter": "StopOrder"})

    def open_triggers(self, symbol):
        res = self._request("GET", "/v5/order/realtime", {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                                          "orderFilter": "StopOrder", "limit": 50})
        return [{"orderId": o.get("orderId"), "link": o.get("orderLinkId", "")} for o in res.get("list", [])]

    def find_order(self, symbol, link_id):
        """A market order fills at once, so it is no longer 'open': look in the open orders AND the order history."""
        for path in ("/v5/order/realtime", "/v5/order/history"):
            res = self._request("GET", path, {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                              "orderLinkId": link_id, "limit": 5})
            rows = res.get("list", [])
            if rows:
                return rows[0]["orderId"]
        return None

    def order_summary(self, symbol, order_id):
        """Bybit's own summary of one finished order: used when the fill list is slow to show it."""
        res = self._request("GET", "/v5/order/history", {"category": "spot", "symbol": to_bybit_symbol(symbol),
                                                         "orderId": order_id, "limit": 1})
        rows = res.get("list", [])
        if not rows:
            return None
        o = rows[0]
        return {"status": o.get("orderStatus"), "qty": float(o.get("cumExecQty") or 0), "avg": float(o.get("avgPrice") or 0),
                "fee": float(o.get("cumExecFee") or 0), "side": o.get("side")}

    def executions(self, symbol, order_id):
        out = {}
        for e in self._pages("/v5/execution/list", {"category": "spot", "symbol": to_bybit_symbol(symbol), "orderId": order_id,
                                                    "limit": 100}):
            f = self._fill(e)
            out[f["exec_id"]] = f
        return [{k: f[k] for k in ("qty", "price", "fee", "fee_coin", "exec_id", "time")} for f in out.values()]


def new_link_id():
    return "astra-" + uuid.uuid4().hex[:20]
