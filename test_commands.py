"""Stale, repeated and replayed trading commands, and the disabled /testtrade. Run: python -m unittest -v test_commands"""
import itertools
import os
import tempfile
import time
import unittest
from dataclasses import replace

from astra_bot import Bot
from astra_db import connect, set_state
from astra_strategies import Signal
from test_astra import FakeDemoClient, make_bot
from test_bybit_stops import Venue

IDS = itertools.count(1000)


def setup():
    client = FakeDemoClient()
    bot, api, conn, br, _ = make_bot("demo", client=client)
    bot.started = time.time() - 3600
    return bot, api, conn, br, client


def msg(bot, text, age=0, uid=None):
    u = {"update_id": uid or next(IDS), "message": {"from": {"id": bot.s.owner_id}, "text": text, "date": int(time.time()) - age}}
    bot.handle_update(u)
    return u


def tap(bot, data, age=0, cq="a", message_id=5):
    bot.handle_update({"update_id": next(IDS), "callback_query": {"id": cq, "from": {"id": bot.s.owner_id}, "data": data,
                       "message": {"message_id": message_id, "date": int(time.time()) - age}}})


def button(api):
    return api.last_markup["inline_keyboard"][0][0]["callback_data"]


def open_position(br):
    return br.open_position(Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout"), 1.0)


class TestTradeDisabled(unittest.TestCase):
    def test_places_no_order_by_any_spelling(self):
        bot, api, conn, br, client = setup()
        for text in ("/testtrade", "/testtrade ETH", "/TESTTRADE", "/testtrade@astrabot SOL"):
            msg(bot, text)
            self.assertIn("DISABLED", api.sent[-1])
        self.assertEqual(client.orders, [])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)


class Stale(unittest.TestCase):
    def test_old_trading_commands_change_nothing(self):
        bot, api, conn, br, client = setup()
        tid = open_position(br)
        orders = len(client.orders)
        for text in ("/close BTC", "/resume", "/protect off", "/fund 500", "/gate off", "/strategy off breakout",
                     "/watch remove BTC"):
            msg(bot, text, age=61)
            self.assertIn("NOT APPLIED", api.sent[-1], text)
        self.assertEqual(len(client.orders), orders)
        self.assertFalse(bot.halted())
        self.assertIn("BTC/USDT", bot.watchlist())
        self.assertEqual(conn.execute("SELECT status FROM trades WHERE id=?", (tid,)).fetchone()[0], "open")

    def test_fresh_command_runs(self):
        bot, api, conn, br, client = setup()
        msg(bot, "/gate off", age=30)
        self.assertNotIn("NOT APPLIED", api.sent[-1])

    def test_old_buttons_are_refused(self):
        bot, api, conn, br, client = setup()
        msg(bot, "/stop")
        msg(bot, "/resume")
        yes = button(api)
        tap(bot, yes, age=61)
        self.assertTrue(bot.halted())
        self.assertIn("Not done", api.sent[-1])
        tap(bot, yes, age=5, cq="b", message_id=9)
        self.assertFalse(bot.halted())

    def test_read_only_commands_and_buttons_never_expire(self):
        bot, api, conn, br, client = setup()
        for text in ("/status", "/protect", "/ml", "/positions", "/report", "/pnl", "/incidents", "📊 Status", "🛡 Protection"):
            seen = len(api.sent)
            msg(bot, text, age=3600)
            self.assertGreater(len(api.sent), seen, text)
            self.assertNotIn("NOT APPLIED", " ".join(api.sent[seen:]), text)
        tap(bot, "m:status", age=3600)
        self.assertNotIn("Not done", api.sent[-1])


class Emergency(unittest.TestCase):
    def test_stop_and_kill_run_at_any_age_and_across_a_restart(self):
        for text in ("/stop", "/kill", "/STOP@astrabot", "🛑 STOP"):
            bot, api, conn, br, client = setup()
            bot.started = time.time() + 1                    # sent before this process started
            msg(bot, text, age=86000)
            self.assertTrue(bot.halted(), text)
        bot, api, conn, br, client = setup()
        tap(bot, "m:stop", age=86000)
        self.assertTrue(bot.halted())
        self.assertEqual(client.orders, [])

    def test_the_same_stop_delivered_again_does_not_undo_a_resume(self):
        bot, api, conn, br, client = setup()
        u = msg(bot, "/stop", age=300)
        msg(bot, "/resume")
        tap(bot, button(api))
        bot.handle_update(u)
        self.assertFalse(bot.halted())
        self.assertIn("already applied", api.sent[-1])

    def test_only_the_owner_and_only_an_unambiguous_command(self):
        bot, api, conn, br, client = setup()
        bot.handle_update({"update_id": 1, "message": {"from": {"id": 1}, "text": "/stop", "date": 1}})
        for text in ("/stop BTC", "/stopp", "please stop"):
            msg(bot, text)
        self.assertFalse(bot.halted())

    def test_stop_works_even_if_the_command_record_cannot_be_written(self):
        bot, api, conn, br, client = setup()
        conn.execute("DROP TABLE handled_commands")
        msg(bot, "/stop", age=500)
        self.assertTrue(bot.halted())


class Confirmation(unittest.TestCase):
    def test_resume_and_close_do_nothing_until_confirmed(self):
        bot, api, conn, br, client = setup()
        open_position(br)
        msg(bot, "/stop")
        msg(bot, "/resume")
        self.assertTrue(bot.halted())
        msg(bot, "▶️ Resume")
        self.assertTrue(bot.halted())
        msg(bot, "/close BTC")
        self.assertEqual(len(br.open_trades()), 1)
        tap(bot, button(api))                                # closing still works while stopped
        self.assertEqual(br.open_trades(), [])
        self.assertTrue(bot.halted())

    def test_stale_buy_approval_is_refused(self):
        bot, api, conn, br, client = setup()
        bot.s = replace(bot.s, strategy_entries=True)
        br.allow_strategy_entries = True
        sid = bot.record_signal(Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout"), "pending")
        tap(bot, "ok:%d" % sid, age=61)
        self.assertEqual(client.orders, [])


class Duplicates(unittest.TestCase):
    def test_same_message_delivered_twice_runs_once(self):
        bot, api, conn, br, client = setup()
        open_position(br)
        u = msg(bot, "/close BTC")
        yes = button(api)
        tap(bot, yes, cq="x")
        self.assertEqual(br.open_trades(), [])
        open_position(br)                       # even with a new position in the same coin
        orders = len(client.orders)
        bot.handle_update(u)
        self.assertIn("already handled", api.sent[-1])
        tap(bot, yes, cq="y")                   # the old confirmation tapped again
        self.assertEqual(len(client.orders), orders)
        self.assertEqual(len(br.open_trades()), 1)

    def test_one_confirm_button_works_once(self):
        bot, api, conn, br, client = setup()
        msg(bot, "/stop")
        msg(bot, "/resume")
        yes = button(api)
        tap(bot, yes, cq="first")
        self.assertFalse(bot.halted())
        msg(bot, "/stop")
        tap(bot, yes, cq="second")
        self.assertTrue(bot.halted())


class Restart(unittest.TestCase):
    def restarted(self, bot, conn, br):
        new = Bot(bot.s, conn, bot.api, bot.market, br, bot.backup, bot.guard)
        return new

    def test_queued_and_replayed_commands_do_not_run_after_a_restart(self):
        bot, api, conn, br, client = setup()
        msg(bot, "/stop")
        done = msg(bot, "/resume")
        tap(bot, button(api))
        queued = {"update_id": next(IDS), "message": {"from": {"id": bot.s.owner_id}, "text": "/close BTC",
                                                      "date": int(time.time()) - 5}}
        again = self.restarted(bot, conn, br)
        again.started = time.time() + 1
        for u in (done, queued):
            again.handle_update(u)
            self.assertIn("before Astra last started", api.sent[-1])
        self.assertFalse(again.halted())

    def test_the_record_survives_on_disk_and_also_protects_without_it(self):
        path = os.path.join(tempfile.mkdtemp(), "a.db")
        import astra_commands
        first = connect(path)
        now = time.time()
        self.assertIsNone(astra_commands.refuse(first, ["m:1"], now, now - 100, now))
        first.close()
        self.assertEqual(astra_commands.refuse(connect(path), ["m:1"], now, now - 100, now), "it was already handled")
        wiped = connect(":memory:")              # disk lost: the start-time rule still refuses it
        self.assertIn("before Astra", astra_commands.refuse(wiped, ["m:1"], now - 5, now, now))


class ControlsStillWork(unittest.TestCase):
    def test_protection_and_exits_continue_while_stopped_and_after_refusals(self):
        client = Venue()
        bot, api, conn, br, _ = make_bot("demo", client=client)
        tid = open_position(br)
        bot.market.get_price = lambda s: 100.0
        msg(bot, "/stop", age=999)
        msg(bot, "/protect off", age=999)                    # stale: must not remove protection
        bot.tick()
        self.assertEqual(client.resting(), [95.0, 110.0])
        client.fire(95.0)
        bot.protect()
        self.assertEqual(conn.execute("SELECT status FROM trades WHERE id=?", (tid,)).fetchone()[0], "closed")

    def test_stop_loss_still_closes_and_protect_still_reports(self):
        client = Venue()
        bot, api, conn, br, _ = make_bot("demo", client=client)
        tid = open_position(br)
        bot.market.get_price = lambda s: 100.0
        bot.protect()
        self.assertEqual(client.resting(), [95.0, 110.0])      # exchange stop and target still placed
        msg(bot, "/protect", age=600)                           # an old read-only command still answers
        self.assertIn("Protection on Bybit", api.sent[-1])
        conn.execute("UPDATE trades SET stop_loss=999999")
        bot.market.get_price = lambda s: 90.0
        set_state(conn, "breach_%d" % tid, "1")
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(conn.execute("SELECT status FROM trades WHERE id=?", (tid,)).fetchone()[0], "closed")


if __name__ == "__main__":
    unittest.main()
