"""Stage 2: order intents, recovery and entry liquidity. Run: python -m unittest test_execution"""
import unittest

import astra_intents as intents
from astra_brokers import DemoBroker
from astra_db import connect, set_state
from astra_exchange import BybitAPIError
from astra_strategies import Signal
from test_astra import ExchangeError, FakeDemoClient, make_bot, send

SIG = Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout")


class Crash(Exception):
    pass


def demo(client=None):
    client = client or FakeDemoClient()
    bot, api, conn, broker, backup = make_bot("demo", client=client)
    bot.init_accounting()
    return bot, api, conn, broker, client


def statuses(conn):
    return [r[0] for r in conn.execute("SELECT status FROM order_intents ORDER BY rowid")]


class Intents(unittest.TestCase):
    def test_written_before_the_order_is_sent(self):
        bot, api, conn, br, c = demo()
        seen, real = [], c.market_order

        def spy(*a):
            seen.append(statuses(conn))
            return real(*a)
        c.market_order = spy
        br.open_position(SIG, 1.0)
        self.assertEqual(seen, [["pending"]])
        self.assertEqual(statuses(conn), ["done"])

    def test_crash_after_sending_is_recovered_once(self):
        bot, api, conn, br, c = demo()
        real = c.market_order

        def sent_then_crash(*a):
            real(*a)
            raise Crash()
        c.market_order = sent_then_crash
        with self.assertRaises(Crash):
            br.open_position(SIG, 1.0)
        c.market_order = real
        link = conn.execute("SELECT link FROM order_intents").fetchone()[0]
        c.find_order = lambda s, l: "ord%d" % len(c.orders) if l == link else None
        bot.recover_pending()
        bot.recover_pending()
        self.assertEqual(len(br.open_trades()), 1)
        self.assertEqual(statuses(conn), ["done"])
        self.assertFalse(bot.halted())

    def test_refused_order_is_closed_off(self):
        bot, api, conn, br, c = demo()

        def refuse(*a):
            raise BybitAPIError(170131, "Insufficient balance")
        c.market_order = refuse
        self.assertIsNone(br.open_position(SIG, 1.0))
        self.assertEqual(statuses(conn), ["failed"])

    def test_timeout_is_not_treated_as_not_placed_until_repeatedly_absent(self):
        bot, api, conn, br, c = demo()

        def timeout(*a):
            raise ExchangeError("timeout")
        c.market_order, c.find_order = timeout, lambda s, l: None
        with self.assertRaises(ExchangeError):
            br.open_position(SIG, 1.0)
        for _ in range(5):
            bot.recover_pending()
        self.assertEqual(statuses(conn), ["pending"])
        self.assertTrue(bot.halted())
        conn.execute("UPDATE order_intents SET created_at=datetime('now','-1 hour')")
        bot.recover_pending()
        self.assertEqual(statuses(conn), ["failed"])
        self.assertFalse(bot.halted())

    def test_no_second_order_while_one_is_unresolved(self):
        bot, api, conn, br, c = demo()
        intents.begin(conn, br.environment, "x", "BTC/USDT", "Buy", 1.0, signal=SIG)
        sent = len(c.orders)
        self.assertIsNone(br.open_position(SIG, 1.0))
        self.assertEqual(len(c.orders), sent)

    def test_settling_an_order_does_not_lift_a_manual_stop(self):
        bot, api, conn, br, c = demo()
        send(bot, "/stop")
        bot.handle_uncertain(ExchangeError("x"), "BTC/USDT")
        bot.recover_pending()
        self.assertTrue(bot.halted())

    def test_old_pending_list_is_imported(self):
        bot, api, conn, br, c = demo()
        set_state(conn, "pending_orders", '[{"kind":"sell","trade_id":9,"order_id":"abc","reason":"stop","symbol":"BTC/USDT","ts":1}]')
        bot.import_old_pending()
        self.assertEqual([(p["order_id"], p["side"]) for p in bot.pending()], [("abc", "Sell")])


class Liquidity(unittest.TestCase):
    def broker(self, **book):
        data = {"complete": True, "spread_pct": 0.05, "slippage_pct": 0.05}
        data.update(book)
        return DemoBroker(connect(":memory:"), "t", FakeDemoClient(), sleep=lambda x: None, book=lambda s, u: data)

    def test_wide_spread_thin_book_and_slippage_skip_the_entry(self):
        for bad in ({"spread_pct": 0.9}, {"slippage_pct": 0.9}, {"complete": False}):
            b = self.broker(**bad)
            self.assertIsNone(b.open_position(SIG, 1.0))
            self.assertEqual(b.client.orders, [])

    def test_good_book_buys_and_exits_ignore_the_book(self):
        b = self.broker()
        tid = b.open_position(SIG, 1.0)
        b.book = lambda s, u: {"complete": False, "spread_pct": 9, "slippage_pct": 9}
        self.assertIsNotNone(b.close_trade(tid, 100.0, "stop_loss"))


if __name__ == "__main__":
    unittest.main()
