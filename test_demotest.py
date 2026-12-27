"""Phase A step 2: the confirmed demo test runner. SIMULATED exchange. Run: python -m unittest -v test_demotest"""
import time
import unittest

from astra_bot import Bot
from astra_db import connect
from astra_exchange import ExchangeError
from test_astra import make_bot
from test_bybit_stops import SIG, Venue
from test_commands import button, msg, tap


class Spot(Venue):
    """Venue that also moves wallet balances and reports order details the way Bybit does."""
    slow = lose_buy_reply = reject_buy = False

    def instrument_rules(self, symbol):
        return {"step": "0.001", "min_qty": 0.001, "min_amt": 1.0, "tick": "0.01"}

    def market_order(self, symbol, side, qty, link):
        oid = super().market_order(symbol, side, qty, link)
        self.executions(symbol, oid)                        # fills at once, as Bybit would
        for e in self.history:
            if e["orderId"] == oid:
                e.update(price=self.price, fee=e["qty"] * 0.001 if side == "Buy" else 0.0,
                         fee_coin=symbol.split("/")[0] if side == "Buy" else "USDT")
        self.fills[oid] = [dict(e) for e in self.history if e["orderId"] == oid]
        if side == "Sell":
            coin = symbol.split("/")[0]
            self.by_link[link] = {"orderId": oid, "status": "Filled", "qty": float(qty)}
        if self.lose_buy_reply and side == "Buy":
            raise ExchangeError("timeout")
        return oid

    def find_order(self, symbol, link):
        return next(("ord%d" % (i + 1) for i, o in enumerate(self.orders) if o[3] == link), None)

    def order_by_link(self, symbol, link):
        if link in self.by_link:
            return self.by_link[link]
        t = self.triggers.get(link)
        return t and {"orderId": t["orderId"], "status": t["status"], "qty": t.get("done", 0.0), "side": "Sell",
                      "order_qty": t["qty"], "trigger": t["trigger"]}

    def fire_one(self, part=1.0):
        link, t = next((k, t) for k, t in self.triggers.items() if t["status"] == "Untriggered")
        self.fire(t["trigger"], part)
        coin = t["symbol"].split("/")[0]
        self.holdings[coin] -= t["done"]
        return link


def setup(env="demo"):
    v = Spot()
    v.by_link = {}
    v.holdings["ETH"] = 2.0                                 # coins that were there before and must not be touched
    bot, api, conn, br, _ = make_bot(env, client=v)
    bot.s = __import__("dataclasses").replace(bot.s, strategy_entries=False)
    br.allow_strategy_entries = False
    bot.init_accounting()
    bot.started = time.time() - 3600
    bot.market.get_price = lambda s: 100.0
    return bot, api, conn, br, v


def start(kind="stop"):
    bot, api, conn, br, v = setup()
    msg(bot, "/demotest %s ETH" % kind)
    tap(bot, button(api), cq="buy")
    return bot, api, conn, br, v


def session(conn):
    return dict(conn.execute("SELECT * FROM demotest ORDER BY id DESC LIMIT 1").fetchone())


def buys(v):
    return [o for o in v.orders if o[0] == "Buy"]


class Confirmation(unittest.TestCase):
    def test_asking_sends_nothing(self):
        bot, api, conn, br, v = setup()
        msg(bot, "/demotest stop ETH")
        bot.demotest.tick()
        self.assertEqual((v.orders, v.triggers), ([], {}))

    def test_tap_once_buys_once_under_the_cap_with_one_resting_order(self):
        for kind, level in (("stop", 99.8), ("target", 100.2)):
            bot, api, conn, br, v = start(kind)
            tap(bot, "yes:demobuy:anything", cq="again")
            bot.demotest.tick()
            self.assertEqual(len(buys(v)), 1)
            self.assertLessEqual(float(buys(v)[0][1]) * 100, 20.0)
            self.assertEqual([(t["status"], round(t["trigger"], 2)) for t in v.triggers.values()], [("Untriggered", level)])
            self.assertEqual(session(conn)["status"], "resting")

    def test_stale_expired_restarted_or_stopped_never_buys(self):
        bot, api, conn, br, v = setup()
        msg(bot, "/demotest stop ETH", age=61)
        msg(bot, "/demotest stop ETH")
        yes = button(api)
        tap(bot, yes, age=61)
        Bot(bot.s, conn, api, bot.market, br, bot.backup, bot.guard)
        tap(bot, yes, cq="after")
        msg(bot, "/demotest stop ETH")
        yes = button(api)
        msg(bot, "/stop")
        tap(bot, yes, cq="stopped")
        self.assertEqual(v.orders, [])

    def test_refusals(self):
        bot, api, conn, br, v = setup()
        msg(bot, "/demotest stop SOL")
        self.assertIn("Only BTC or ETH", api.sent[-1])
        br.allow_strategy_entries = True
        br.open_position(SIG, 1.0)
        msg(bot, "/demotest stop BTC")
        self.assertIn("open position", api.sent[-1])
        bot, api, conn, br, v = setup("sim")
        msg(bot, "/demotest stop ETH")
        self.assertNotIn("Demo Spot test #", api.sent[-1])


class Isolation(unittest.TestCase):
    def test_ordinary_protection_and_exits_leave_the_test_alone(self):
        bot, api, conn, br, v = start()
        bot.protect()
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(len(v.triggers), 1)
        self.assertEqual(br.open_trades(), [])

    def test_full_fill_passes_and_earlier_coins_are_untouched(self):
        for kind in ("stop", "target"):
            bot, api, conn, br, v = start(kind)
            v.fire_one()
            bot.demotest.tick()
            bot.demotest.tick()
            self.assertEqual(session(conn)["status"], "passed", api.sent[-1])
            self.assertGreaterEqual(v.holdings["ETH"], 2.0)
            self.assertLess(v.holdings["ETH"], 2.001)
            self.assertEqual([o for o in v.orders if o[0] == "Sell"], [])
            self.assertIn("PASSED (observed on Bybit)", api.sent[-1])

    def test_partial_fill_is_reprotected_once(self):
        bot, api, conn, br, v = start()
        v.fire_one(0.5)
        bot.demotest.tick()
        bot.demotest.tick()
        self.assertEqual(len([t for t in v.triggers.values() if t["status"] == "Untriggered"]), 1)
        self.assertEqual(session(conn)["status"], "resting")
        v.fire_one()
        bot.demotest.tick()
        self.assertEqual(session(conn)["status"], "passed", api.sent[-1])


class Reconciliation(unittest.TestCase):
    def test_reconcile_during_and_after_a_test_does_not_halt(self):
        bot, api, conn, br, v = start()
        msg(bot, "/reconcile")
        self.assertFalse(bot.halted(), api.sent[-1])
        v.fire_one()
        bot.demotest.tick()
        msg(bot, "/reconcile")
        self.assertFalse(bot.halted(), api.sent[-1])
        self.assertNotIn("not in the database", api.sent[-1])


class Failures(unittest.TestCase):
    def test_lost_buy_reply_is_looked_up_never_resent(self):
        bot, api, conn, br, v = setup()
        v.lose_buy_reply = True
        msg(bot, "/demotest stop ETH")
        tap(bot, button(api))
        bot.demotest.tick()
        self.assertEqual((len(buys(v)), session(conn)["status"]), (1, "resting"))

    def test_rejected_order_is_not_called_protected(self):
        bot, api, conn, br, v = setup()
        v.refuse = True
        msg(bot, "/demotest stop ETH")
        tap(bot, button(api))
        self.assertEqual(session(conn)["status"], "attention")
        self.assertTrue(any("UNPROTECTED" in m for m in api.sent))

    def test_cleanup_needs_its_own_tap_and_waits_for_confirmed_cancel(self):
        bot, api, conn, br, v = start()
        msg(bot, "/demotest cleanup")
        self.assertEqual([o for o in v.orders if o[0] == "Sell"], [])
        v.slow_cancel = True
        tap(bot, button(api), cq="clean")
        bot.demotest.tick()
        self.assertEqual([o for o in v.orders if o[0] == "Sell"], [])      # not confirmed: nothing sold
        v.settle()
        bot.demotest.tick()
        self.assertEqual(len([o for o in v.orders if o[0] == "Sell"]), 1)
        self.assertEqual(session(conn)["status"], "failed")                # cleanup is never a level PASS
        self.assertGreaterEqual(v.holdings["ETH"], 2.0)

    def test_fill_while_the_bot_was_down_is_recorded_once(self):
        bot, api, conn, br, v = start()
        v.fire_one()
        again = Bot(bot.s, conn, api, bot.market, br, bot.backup, bot.guard)
        again.demotest.tick()
        again.demotest.tick()
        self.assertEqual(session(conn)["status"], "passed", api.sent[-1])
        self.assertIn("restarted", api.sent[-1])

    def test_lost_database_is_noticed_and_nothing_is_sold_or_bought(self):
        bot, api, conn, br, v = start()
        conn.execute("DELETE FROM demotest")
        conn.execute("DELETE FROM trades")
        msg(bot, "/demotest stop ETH")
        self.assertIn("had lost", api.sent[-1])
        self.assertEqual((len(buys(v)), len([o for o in v.orders if o[0] == "Sell"])), (1, 0))

    def test_daily_and_single_session_limits(self):
        bot, api, conn, br, v = start()
        msg(bot, "/demotest target ETH")
        self.assertIn("still open", api.sent[-1])
        conn.execute("UPDATE demotest SET status='passed'")
        for _ in range(3):
            conn.execute("INSERT INTO demotest(symbol,kind,status,created,data) VALUES('ETH/USDT','stop','passed',?, '{}')", (time.time(),))
        msg(bot, "/demotest stop ETH")
        self.assertIn("Daily limit", api.sent[-1])


if __name__ == "__main__":
    unittest.main()
