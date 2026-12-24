"""Stage 1: position protection. Run: python -m unittest test_protection"""
import unittest

import astra_market
from astra_stats import strategy_stats
from astra_strategies import Signal
from test_astra import ExchangeError, FakeAPI, FakeDemoClient, make_bot, send
from astra_backup import BackupManager
from astra_db import connect, get_state


def sig(sym):
    return Signal(sym, "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout")


def demo(client=None):
    client = client or FakeDemoClient()
    bot, api, conn, broker, backup = make_bot("demo", client=client)
    bot.guard.verify()
    return bot, api, conn, broker, backup, client


class Summary(FakeDemoClient):
    """Returns only part of a fill; the order summary says what really happened."""
    part, status, total = None, "New", 0.0

    def executions(self, symbol, order_id):
        if self.part is None:
            return super().executions(symbol, order_id)
        return [{"qty": self.part, "price": 100.0, "fee": 0.0, "fee_coin": "USDT", "exec_id": order_id + "-p", "time": 1}]

    def market_order(self, *a):
        return super().market_order(*a)

    def order_summary(self, symbol, order_id):
        return {"status": self.status, "qty": self.total, "avg": 100.0, "fee": 0.1, "side": "Sell"}


class PartialSells(unittest.TestCase):
    def setUp(self):
        self.bot, self.api, self.conn, self.br, _, self.c = demo(Summary())
        self.tid = self.br.open_position(sig("BTC/USDT"), 2.0)
        self.qty = self.row()["qty"]

    def row(self):
        return self.conn.execute("SELECT * FROM trades WHERE id=?", (self.tid,)).fetchone()

    def test_remainder_stays_open(self):
        self.c.part, self.c.status, self.c.total = 0.5, "PartiallyFilledCanceled", 0.5
        self.br.close_trade(self.tid, 100.0, "manual")
        self.assertEqual(self.row()["status"], "open")
        self.assertAlmostEqual(self.row()["qty"], self.qty - 0.5)
        self.assertEqual(strategy_stats(self.conn, self.br.environment)["n"], 0)

    def test_two_sells_count_as_one_trade_and_money_adds_up(self):
        entry_fees = self.row()["fees"]
        self.c.part, self.c.status, self.c.total = 0.5, "PartiallyFilledCanceled", 0.5
        self.br.close_trade(self.tid, 100.0, "manual")
        self.c.part, self.c.status, self.c.total = None, "New", 0.0
        self.br.close_trade(self.tid, 100.0, "manual")
        s = strategy_stats(self.conn, self.br.environment)
        self.assertEqual(s["n"], 1)
        total = self.conn.execute("SELECT SUM(pnl), SUM(fees) FROM trades").fetchone()
        self.assertAlmostEqual(s["net"], total[0])
        self.assertGreater(total[1], entry_fees)

    def test_unfinished_partial_fill_is_not_booked(self):
        self.c.part, self.c.status = 0.5, "PartiallyFilled"
        with self.assertRaises(ExchangeError):
            self.br.close_trade(self.tid, 100.0, "manual")
        self.assertEqual((self.row()["status"], self.row()["qty"]), ("open", self.qty))

    def test_lagging_fill_list_uses_the_finished_order_total(self):
        self.c.part, self.c.status, self.c.total = 0.5, "Filled", float("%.3f" % self.qty)
        self.br.close_trade(self.tid, 100.0, "manual")
        self.assertEqual(self.row()["status"], "closed")

    def test_late_confirmation_is_booked_once(self):
        self.c.part, self.c.status, self.c.total = 0.5, "PartiallyFilledCanceled", 0.5
        self.br.close_trade(self.tid, 100.0, "manual")
        order = self.conn.execute("SELECT exit_order_id FROM trades WHERE parent_id=?", (self.tid,)).fetchone()[0]
        self.assertIsNone(self.br.confirm_sell(self.tid, order, "manual"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 2)


class Protection(unittest.TestCase):
    def status(self, conn, tid):
        return conn.execute("SELECT status FROM trades WHERE id=?", (tid,)).fetchone()[0]

    def test_one_failing_exit_does_not_block_another(self):
        bot, api, conn, br, _, c = demo()
        a, b = br.open_position(sig("BTC/USDT"), 1.0), br.open_position(sig("ETH/USDT"), 1.0)
        conn.execute("UPDATE trades SET qty=0.0001 WHERE id=?", (a,))
        conn.execute("UPDATE trades SET stop_loss=999999")
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(self.status(conn, b), "closed")
        self.assertTrue(any("could not check or close BTC" in m for m in api.sent))

    def test_unwatched_coin_is_still_protected(self):
        bot, api, conn, br, _, c = demo()
        tid = br.open_position(sig("BTC/USDT"), 1.0)
        conn.execute("UPDATE trades SET stop_loss=999999")
        send(bot, "/watch remove BTC")
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(self.status(conn, tid), "closed")

    def test_failed_balance_read_does_not_halt(self):
        bot, api, conn, br, _, c = demo()
        bot.check_drawdown()

        def boom():
            raise ExchangeError("timeout")
        c.total_equity = boom
        bot.last_scan = 0
        bot.tick()
        self.assertFalse(bot.halted())
        send(bot, "/status")
        self.assertIn("Could not read", api.sent[-1])


class SurvivingRestarts(unittest.TestCase):
    def test_stop_is_backed_up(self):
        bot, api, conn, br, backup = make_bot()
        send(bot, "/stop")
        self.assertIn("emergency stop", backup.reasons)

    def test_failed_restore_starts_stopped_and_keeps_old_backup(self):
        class Down(FakeAPI):
            def call(self, method, http_timeout=15, **p):
                if method == "getChat":
                    raise ExchangeError("down")
                return super().call(method, http_timeout, **p)
        api = Down()
        manager = BackupManager(api, 1, True)
        manager.restore_if_missing("/nonexistent/astra.db")
        conn = connect(":memory:")
        manager.attach(conn)
        self.assertEqual(get_state(conn, "halted"), "1")
        self.assertFalse(manager.backup(conn))
        self.assertEqual(api.docs, [])


class Fallback(unittest.TestCase):
    def test_returns_to_bybit(self):
        up = {"bybit": False}

        def get(url, params, timeout=8):
            if "binance" in url:
                return {"price": "1"}
            if not up["bybit"]:
                raise ExchangeError("blip")
            return {"retCode": 0, "result": {"list": [{"lastPrice": "1"}]}}
        old, astra_market._get = astra_market._get, get
        try:
            m = astra_market.MultiSourceClient()
            m.get_price("BTC/USDT")
            self.assertEqual(m.source, "binance")
            up["bybit"] = True
            m.fell_back_at -= m.RETRY_PRIMARY
            m.get_price("BTC/USDT")
            self.assertEqual(m.source, "bybit")
        finally:
            astra_market._get = old


if __name__ == "__main__":
    unittest.main()
