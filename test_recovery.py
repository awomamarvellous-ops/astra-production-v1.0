"""Phase A step 3: execution recovery. SIMULATED exchange. Run: python -m unittest -v test_recovery
Set RECOVERY_RESULTS=file to write each check's expected and actual result."""
import contextlib
import os
import sqlite3
import time
import unittest
from unittest import mock

import astra_accounting
import astra_intents as intents
import astra_recovery as rec
from astra_bot import Bot
from astra_exchange import ExchangeError
from test_astra import make_bot
from test_bybit_stops import SIG, Venue
from test_commands import msg

DAY = 86_400_000
NOW = lambda: int(time.time() * 1000)


def raw(n, order="o1", age_ms=60_000, spread=1, side="Sell", link="", qty=0.001):
    return [{"execId": "%s-e%d" % (order, i), "orderId": order, "orderLinkId": link, "side": side, "execQty": str(qty),
             "execPrice": "100", "execFee": "0", "feeCurrency": "USDT", "execTime": str(NOW() - age_ms + i * spread)}
            for i in range(n)]


class Exchange(Venue):
    """Venue whose history is served page by page through the real client code."""
    def __init__(self):
        super().__init__()
        self.feed, self.fail_after, self.calls = [], None, 0

    def execution_history(self, symbol, start, end):
        from test_recovery_pages import PagedBybit
        outer = self

        class Failing(PagedBybit):
            def _request(self, *a, **k):
                outer.calls += 1
                if outer.fail_after is not None and outer.calls > outer.fail_after:
                    raise ExchangeError("connection lost")
                return super()._request(*a, **k)
        return Failing(self.feed if symbol == "BTC/USDT" else []).execution_history(symbol, start, end)

    def executions(self, symbol, order_id):
        cache = self.__dict__.setdefault("cache", {})
        if not cache.get(order_id):
            cache[order_id] = super().executions(symbol, order_id)
        return cache[order_id]


def setup():
    v = Exchange()
    bot, api, conn, br, _ = make_bot("demo", client=v)
    bot.init_accounting()
    bot.market.get_price = lambda s: 100.0
    bot.started = time.time() - 3600
    return bot, api, conn, br, v


def count(conn, sql):
    return conn.execute(sql).fetchone()[0]


def categories(conn):
    return dict(conn.execute("SELECT category, COUNT(*) FROM recovery_orders GROUP BY category").fetchall())


class Case(unittest.TestCase):
    def check(self, what, expected, actual):
        path = os.environ.get("RECOVERY_RESULTS")
        if path:
            with open(path, "a") as fh:
                fh.write("%s | %s | expected %r | actual %r | %s\n" % (
                    self.id().split(".", 1)[1], what, expected, actual, "PASS" if expected == actual else "FAIL"))
        self.assertEqual(expected, actual, what)


class Pagination(Case):
    def test_volumes(self):
        from test_recovery_pages import PagedBybit
        self.check("fills of one order", 120, len(PagedBybit(raw(120)).executions("BTC/USDT", "o1")))
        self.check("fills over 3 days", 250,
                   len(PagedBybit(raw(250, age_ms=3 * DAY, spread=1_000_000)).execution_history("BTC/USDT", NOW() - 4 * DAY, NOW())))
        orders = [{"orderId": str(i)} for i in range(60)]
        self.check("open orders incl. stops", 60, len(PagedBybit(orders=orders).open_orders("BTC/USDT")))

    def test_windows_beyond_seven_days(self):
        from test_recovery_pages import PagedBybit
        old = raw(5, "a", age_ms=20 * DAY) + raw(5, "b", age_ms=9 * DAY) + raw(5, "c")
        self.check("fills across 21 days", 15,
                   len(PagedBybit(old).execution_history("BTC/USDT", NOW() - 21 * DAY, NOW())))

    def test_a_repeating_cursor_is_an_error_not_a_short_list(self):
        from astra_exchange import DemoClient
        client = DemoClient.__new__(DemoClient)
        client._request = lambda *a, **k: {"list": [{"execId": "1"}], "nextPageCursor": "same"}
        with self.assertRaises(ExchangeError):
            client.executions("BTC/USDT", "o1")
        self.check("raised on repeating page", True, True)


class Checkpoint(Case):
    def test_persists_across_restart_with_overlap(self):
        bot, api, conn, br, v = setup()
        bot.recovery.run()
        first = bot.recovery.checkpoint("BTC/USDT")
        again = Bot(bot.s, conn, api, bot.market, br, bot.backup, bot.guard)
        self.check("checkpoint after restart", first, again.recovery.checkpoint("BTC/USDT"))
        starts, real = [], v.execution_history
        v.execution_history = lambda s, a, b: starts.append((s, a)) or real(s, a, b)
        again.recovery.run()
        self.check("next scan starts one hour earlier", first - rec.HOUR, dict(starts)["BTC/USDT"])

    def test_api_failure_halfway_through_pages_stores_nothing(self):
        bot, api, conn, br, v = setup()
        v.feed = raw(250, side="Buy")
        v.fail_after = 6                               # empty older windows, then page 2 of 3 fails
        report = bot.recovery.run()
        self.check("checkpoint", None, bot.recovery.checkpoint("BTC/USDT"))
        self.check("rows stored from the partial scan", 0, count(conn, "SELECT COUNT(*) FROM recovery_orders"))
        self.check("report says incomplete", True, "SCAN INCOMPLETE" in report)
        v.fail_after = None
        bot.recovery.run()
        self.check("checkpoint after retry", True, bot.recovery.checkpoint("BTC/USDT") is not None)

    def test_crash_during_pagination_leaves_checkpoint_alone(self):
        bot, api, conn, br, v = setup()
        v.execution_history = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            bot.recovery.run()
        self.check("checkpoint", None, bot.recovery.checkpoint("BTC/USDT"))

    def test_database_failure_before_checkpoint_rolls_everything_back(self):
        bot, api, conn, br, v = setup()
        tid = br.open_position(SIG, 1.0)
        order = conn.execute("SELECT entry_order_id FROM trades WHERE id=?", (tid,)).fetchone()[0]
        conn.execute("DELETE FROM exchange_fills")
        conn.commit()
        v.feed = raw(1, order, side="Buy", qty=1.0)
        conn.execute("CREATE TRIGGER no_cp BEFORE INSERT ON recovery_checkpoint BEGIN SELECT RAISE(ABORT, 'disk error'); END")
        with self.assertRaises(sqlite3.Error):
            bot.recovery.scan("BTC/USDT")
        self.check("fills after rollback", 0, count(conn, "SELECT COUNT(*) FROM exchange_fills"))
        self.check("report rows after rollback", 0, count(conn, "SELECT COUNT(*) FROM recovery_orders"))


class Records(Case):
    def test_offline_fill_of_a_recorded_order_is_added_once(self):
        bot, api, conn, br, v = setup()
        tid = br.open_position(SIG, 1.0)
        order = conn.execute("SELECT entry_order_id FROM trades WHERE id=?", (tid,)).fetchone()[0]
        conn.execute("DELETE FROM exchange_fills")
        conn.commit()
        v.cache = {order: []}
        v.executions = lambda s, o: []
        v.feed = raw(3, order, side="Buy", qty=float(br.open_trades()[0]["qty"]) / 3 + 1e-6)
        trades, ledger = count(conn, "SELECT COUNT(*) FROM trades"), count(conn, "SELECT COUNT(*) FROM ledger_entries")
        for _ in range(3):
            bot.recovery.run()
        self.check("fill rows after 3 runs", 3, count(conn, "SELECT COUNT(*) FROM exchange_fills"))
        self.check("trade rows unchanged", trades, count(conn, "SELECT COUNT(*) FROM trades"))
        self.check("ledger rows unchanged", ledger, count(conn, "SELECT COUNT(*) FROM ledger_entries"))

    def test_delayed_execution_details_are_pending_then_recovered(self):
        bot, api, conn, br, v = setup()
        ready = []
        v.executions = lambda s, o: ready
        v.order_summary = lambda s, o: {"status": "Filled", "qty": 1.0, "avg": 100.0, "fee": 0.001, "side": "Buy"}
        br.open_position(SIG, 1.0)
        self.check("made-up fill rows", 0, count(conn, "SELECT COUNT(*) FROM exchange_fills"))
        self.check("trade recorded so it is protected", 1, len(br.open_trades()))
        bot.recovery.run()
        self.check("while unavailable", {"pending": 1}, categories(conn))
        ready.append({"exec_id": "real-1", "qty": 1.0, "price": 100.0, "fee": 0.001, "fee_coin": "BTC", "time": 5})
        bot.recovery.asked.clear()
        bot.recovery.run()
        self.check("after details arrive", {"recovered": 1}, categories(conn))
        self.check("fill ids", ["real-1"], [r[0] for r in conn.execute("SELECT exec_id FROM exchange_fills")])
        self.check("trades", 1, len(br.open_trades()))

    def test_unknown_and_missing_order_ids_are_reported_never_adopted(self):
        bot, api, conn, br, v = setup()
        v.feed = raw(1, "manual", side="Buy") + raw(1, "stray", side="Buy", link="astra-zzz") + raw(1, "", side="Sell")
        report = bot.recovery.run()
        self.check("categories", {"unresolved": 3}, categories(conn))
        self.check("trades created", 0, count(conn, "SELECT COUNT(*) FROM trades"))
        self.check("says not adopted", True, "NOT adopted" in report)
        self.check("orders sent", 0, len(v.orders))

    def test_pending_entry_is_settled_after_it_leaves_the_window(self):
        bot, api, conn, br, v = setup()
        br.open_position(SIG, 1.0)
        order = conn.execute("SELECT entry_order_id FROM trades").fetchone()[0]
        conn.execute("INSERT INTO recovery_orders VALUES(?,?,?,?,?,?)", (bot.env, order, "BTC/USDT", "pending", "old", 0))
        conn.commit()
        bot.recovery.run()
        self.check("category", {"recovered": 1}, categories(conn))

    def test_older_summary_row_is_not_duplicated(self):
        bot, api, conn, br, v = setup()
        br.open_position(SIG, 1.0)
        order = conn.execute("SELECT entry_order_id FROM trades").fetchone()[0]
        conn.execute("UPDATE exchange_fills SET exec_id=?", (order + "-summary",))
        conn.commit()
        v.feed = raw(2, order, side="Buy", qty=0.5)
        bot.recovery.run()
        self.check("fill rows", 1, count(conn, "SELECT COUNT(*) FROM exchange_fills"))

    def test_report_command_shows_the_four_groups_and_buys_nothing(self):
        bot, api, conn, br, v = setup()
        msg(bot, "/recovery")
        for title in ("Recovered:", "Already recorded:", "Pending:", "Unresolved:"):
            self.check(title, True, title in api.sent[-1])
        self.check("orders sent", 0, len(v.orders))


class RestartAtEveryOrderState(Case):
    def restart(self, bot, api, conn, br):
        again = Bot(bot.s, conn, api, bot.market, br, bot.backup, bot.guard)
        again.recover_pending()
        again.recover_pending()
        return again

    def test_saved_but_never_reached_bybit(self):
        bot, api, conn, br, v = setup()
        intents.begin(conn, br.environment, "astra-x", "BTC/USDT", "Buy", 1.0, signal=SIG)
        v.find_order = lambda s, l: None
        self.restart(bot, api, conn, br)
        self.check("still pending, not declared absent", 1, len(intents.pending(conn, br.environment)))
        self.check("orders sent again", 0, len(v.orders))

    def test_sent_filled_and_reply_lost_or_not_recorded(self):
        for stop_after in ("send", "order_id", "trade_row", "fills"):
            with self.subTest(stop_after):
                bot, api, conn, br, v = setup()
                if stop_after == "send":
                    real = v.market_order
                    v.market_order = lambda *a: (real(*a), (_ for _ in ()).throw(KeyboardInterrupt()))[0]
                    patch = contextlib.nullcontext()
                elif stop_after == "order_id":
                    patch = mock.patch.object(br, "confirm_order", side_effect=KeyboardInterrupt)
                elif stop_after == "trade_row":
                    patch = mock.patch.object(astra_accounting, "record_fills", side_effect=KeyboardInterrupt)
                else:
                    patch = mock.patch.object(intents, "done", side_effect=KeyboardInterrupt)
                with patch, self.assertRaises(KeyboardInterrupt):
                    br.open_position(SIG, 1.0)
                v.find_order = lambda s, l: "ord1"
                self.restart(bot, api, conn, br)
                self.check("%s: trades" % stop_after, 1, len(br.open_trades()))
                self.check("%s: buys sent" % stop_after, 1, len(v.orders))
                self.check("%s: fill rows" % stop_after, True, count(conn, "SELECT COUNT(*) FROM exchange_fills") >= 1)


if __name__ == "__main__":
    unittest.main()
