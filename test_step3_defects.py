"""Step 3 reproductions. On v1.20.0 a failure showed the defect; on v1.21.0 all must pass.
SIMULATED: the stand-in pages like Bybit's documented execution list (default 50, max 100, cursor, 7-day window)."""
import time
import unittest
from unittest import mock

import astra_accounting
from astra_exchange import DemoClient, ExchangeError
from test_astra import make_bot
from test_bybit_stops import SIG, Venue, trade

DAY = 86_400_000
NOW = lambda: int(time.time() * 1000)


class PagedBybit(DemoClient):
    """The real client code, talking to a paging stand-in."""
    def __init__(self, fills=(), orders=()):
        self.fills, self.orders = list(fills), list(orders)

    def _request(self, method, path, params=None, body=None, signed=True):
        p = params or {}
        if path == "/v5/execution/list":
            rows = [f for f in self.fills if not p.get("orderId") or f["orderId"] == p["orderId"]]
            if not p.get("orderId"):
                start = p.get("startTime", NOW() - 7 * DAY)
                rows = [f for f in rows if start <= int(f["execTime"]) <= min(start + 7 * DAY, p.get("endTime", NOW()))]
            limit = min(int(p.get("limit", 50)), 100)
        else:
            rows, limit = self.orders, min(int(p.get("limit", 20)), 50)
        first = int(p.get("cursor") or 0)
        more = str(first + limit) if first + limit < len(rows) else ""
        return {"list": rows[first:first + limit], "nextPageCursor": more}


def fills(n, order="o1", age_ms=60_000, spread_ms=1):
    return [{"execId": "%s-e%d" % (order, i), "orderId": order, "orderLinkId": "astra-x", "side": "Sell", "execQty": "0.001",
             "execPrice": "100", "execFee": "0", "feeCurrency": "USDT", "execTime": str(NOW() - age_ms + i * spread_ms)}
            for i in range(n)]


class History(unittest.TestCase):
    def test_D1_one_order_with_120_fills_is_read_completely(self):
        self.assertEqual(len(PagedBybit(fills(120)).executions("BTC/USDT", "o1")), 120)

    def test_D2_250_fills_across_a_three_day_outage_are_all_seen(self):
        client = PagedBybit(fills(250, age_ms=3 * DAY, spread_ms=1_000_000))
        self.assertEqual(len(client.execution_history("BTC/USDT", NOW() - 4 * DAY, NOW())), 250)

    def test_D3_sixty_open_orders_are_all_listed(self):
        orders = [{"orderId": str(i), "orderLinkId": "l%d" % i} for i in range(60)]
        self.assertEqual(len(PagedBybit(orders=orders).open_orders("BTC/USDT")), 60)


def crash_once(obj, name, when=lambda *a: True):
    real, state = getattr(obj, name), {"done": False}

    def wrapper(*a, **k):
        if not state["done"] and when(*a):
            state["done"] = True
            raise KeyboardInterrupt("simulated crash")
        return real(*a, **k)
    return mock.patch.object(obj, name, wrapper)


class Repeatable(Venue):
    """Like Bybit, returns the same fills every time an order is asked about."""
    def executions(self, symbol, order_id):
        cache = self.__dict__.setdefault("cache", {})
        if order_id not in cache or not cache[order_id]:
            cache[order_id] = super().executions(symbol, order_id)
        return cache[order_id]


def bought():
    v = Repeatable()
    bot, api, conn, br, _ = make_bot("demo", client=v)
    bot.init_accounting()
    bot.market.get_price = lambda s: 100.0
    return bot, api, conn, br, v


def fill_rows(conn, side):
    return conn.execute("SELECT COUNT(*) FROM exchange_fills WHERE side=?", (side,)).fetchone()[0]


class Crashes(unittest.TestCase):
    def test_D4_partial_exchange_sale_is_not_booked_twice_after_a_crash(self):
        bot, api, conn, br, v = bought()
        tid = br.open_position(SIG, 1.0)
        bot.protect()
        qty = trade(conn, tid)["qty"]
        v.fire(95.0, part=0.5)
        with crash_once(br.protector, "_mark", lambda rid, status, *a: status == "filled"):
            with self.assertRaises(KeyboardInterrupt):
                br.protector.sync()
        br.protector.sync()                                    # the restart
        self.assertAlmostEqual(trade(conn, tid)["qty"], qty / 2, places=6)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades WHERE parent_id=?", (tid,)).fetchone()[0], 1)

    def test_D5_buy_fills_are_stored_after_a_crash_behind_the_trade_row(self):
        bot, api, conn, br, v = bought()
        with crash_once(astra_accounting, "record_fills"):
            with self.assertRaises(KeyboardInterrupt):
                br.open_position(SIG, 1.0)
        bot.recover_pending()
        self.assertGreater(fill_rows(conn, "Buy"), 0)

    def test_D6_sell_fills_are_stored_after_a_crash_behind_the_trade_row(self):
        bot, api, conn, br, v = bought()
        tid = br.open_position(SIG, 1.0)
        with crash_once(astra_accounting, "record_fills"):
            with self.assertRaises(KeyboardInterrupt):
                br.close_trade(tid, 100.0, "manual")
        bot.recover_pending()
        self.assertGreater(fill_rows(conn, "Sell"), 0)


class SummaryFallback(unittest.TestCase):
    def test_D7_stored_fill_ids_are_exchange_ids(self):
        bot, api, conn, br, v = bought()
        v.executions = lambda s, o: []                          # fill list lags; only the order summary answers
        v.order_summary = lambda s, o: {"status": "Filled", "qty": 1.0, "avg": 100.0, "fee": 0.001, "side": "Buy"}
        br.open_position(SIG, 1.0)
        ids = [r[0] for r in conn.execute("SELECT exec_id FROM exchange_fills")]
        self.assertFalse([i for i in ids if i.endswith("-summary")], ids)


class AlreadyWorks(unittest.TestCase):
    def test_W1_duplicate_and_out_of_order_fills_are_stored_once(self):
        bot, api, conn, br, v = bought()
        a = {"exec_id": "a", "qty": 1, "price": 100, "time": 2}
        b = {"exec_id": "b", "qty": 1, "price": 101, "time": 1}
        for batch in ([a, b], [b, a], [a]):
            astra_accounting.record_fills(conn, "exchange_demo", "BTC/USDT", "Buy", "o9", "", batch)
        self.assertEqual(fill_rows(conn, "Buy"), 2)

    def test_W2_lost_reply_is_looked_up_not_resent(self):
        bot, api, conn, br, v = bought()
        real = v.market_order

        def lost(*a):
            real(*a)
            raise ExchangeError("timeout")
        v.market_order = lost
        v.find_order = lambda s, l: "ord1"
        br.open_position(SIG, 1.0)
        bot.recover_pending()
        self.assertEqual((len(v.orders), len(br.open_trades())), (1, 1))


if __name__ == "__main__":
    unittest.main()
