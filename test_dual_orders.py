"""Both directions of the two-order problem, and the /protect off confirmation. Run: python -m unittest -v test_dual_orders"""
import time
import unittest

from astra_bot import Bot
from test_astra import make_bot
from test_bybit_stops import SIG, Venue, sells, trade
from test_commands import button, msg, tap

DIRECTIONS = {"stop fills, target must go": (95.0, 110.0, "stop_loss"), "target fills, stop must go": (110.0, 95.0, "take_profit")}


def setup():
    venue = Venue()
    bot, api, conn, br, _ = make_bot("demo", client=venue)
    bot.started = time.time() - 3600
    bot.market.get_price = lambda s: 100.0
    tid = br.open_position(SIG, 1.0)
    bot.protect()
    return bot, api, conn, br, venue, tid


def restart(bot, conn, br):
    again = Bot(bot.s, conn, bot.api, bot.market, br, bot.backup, bot.guard)
    br.protector.swept.clear()
    br.protector.__init__(br)                    # nothing remembered in memory
    again.market.get_price = lambda s: 100.0
    return again


def waiting(v):
    return [t for t in v.triggers.values() if t["status"] == "Untriggered"]


class BothDirections(unittest.TestCase):
    def test_full_fill_cancels_the_other(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                v.fire(fills)
                bot.protect()
                bot.protect()
                self.assertEqual((trade(conn, tid)["status"], trade(conn, tid)["exit_reason"]), ("closed", reason))
                self.assertEqual((v.resting(), sells(v)), ([], []))

    def test_partial_fill_replaces_both_for_the_remainder(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                qty = trade(conn, tid)["qty"]
                v.fire(fills, part=0.5)
                bot.protect()
                bot.protect()
                self.assertEqual(trade(conn, tid)["status"], "open")
                self.assertEqual(v.resting(), [95.0, 110.0])
                self.assertTrue(all(t["qty"] <= trade(conn, tid)["qty"] + 1e-9 for t in waiting(v)))
                self.assertLess(trade(conn, tid)["qty"], qty * 0.51)

    def test_delayed_cancellation_is_not_treated_as_done(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                v.slow_cancel = True
                v.fire(fills)
                bot.protect()
                self.assertEqual(v.resting(), [other])                 # still live on the exchange
                self.assertEqual([r["note"] for r in br.protector.rows()], ["cancel requested"])
                v.settle()
                bot.protect()
                self.assertEqual((v.resting(), br.protector.rows()), ([], []))

    def test_partial_fill_with_delayed_cancel_adds_no_order_until_confirmed(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                v.slow_cancel = True
                v.fire(fills, part=0.5)
                bot.protect()
                bot.protect()
                self.assertEqual(v.resting(), [other])
                self.assertEqual(len(v.triggers), 2)
                v.settle()
                bot.protect()
                bot.protect()
                self.assertEqual(v.resting(), [95.0, 110.0])
                self.assertTrue(all(t["qty"] <= trade(conn, tid)["qty"] + 1e-9 for t in waiting(v)))

    def test_leftover_that_sells_before_cancel_takes_effect_is_reported_loudly(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                v.slow_cancel = True
                v.fire(fills)
                bot.protect()
                v.fire(other)
                bot.protect()
                self.assertTrue(any("after the position was already closed" in m for m in api.sent))
                self.assertEqual(trade(conn, tid)["exit_reason"], reason)


class RestartRecovery(unittest.TestCase):
    def test_fill_while_offline_is_recorded_once_and_the_other_cancelled(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            for part in (1.0, 0.5):
                with self.subTest("%s, part %s" % (name, part)):
                    bot, api, conn, br, v, tid = setup()
                    v.fire(fills, part=part)                        # nobody is watching
                    self.assertEqual(v.resting(), [other])
                    again = restart(bot, conn, br)
                    again.protect()
                    again.protect()
                    closed = conn.execute("SELECT COUNT(*) FROM trades WHERE status='closed'").fetchone()[0]
                    self.assertEqual((closed, sells(v)), (1, []))
                    self.assertEqual(v.resting(), [] if part == 1.0 else [95.0, 110.0])

    def test_unconfirmed_cancel_is_finished_after_restart(self):
        for name, (fills, other, reason) in DIRECTIONS.items():
            with self.subTest(name):
                bot, api, conn, br, v, tid = setup()
                v.slow_cancel = True
                v.fire(fills)
                bot.protect()
                again = restart(bot, conn, br)
                again.protect()
                self.assertEqual(v.resting(), [other])
                v.settle()
                again.protect()
                self.assertEqual((v.resting(), br.protector.rows()), ([], []))


class ProtectOff(unittest.TestCase):
    def ask(self):
        bot, api, conn, br, v, tid = setup()
        msg(bot, "/protect off")
        return bot, api, conn, br, v, button(api)

    def test_asking_removes_nothing_and_warns_with_the_count(self):
        bot, api, conn, br, v, yes = self.ask()
        bot.protect()
        self.assertEqual(v.resting(), [95.0, 110.0])
        self.assertIn("1 open position(s) will lose", api.sent[-1])

    def test_fresh_confirmation_removes_and_works_only_once(self):
        bot, api, conn, br, v, yes = self.ask()
        tap(bot, yes, cq="one")
        self.assertEqual(v.resting(), [])
        msg(bot, "/protect on")
        tap(bot, yes, cq="two", message_id=77)                    # the used button again, even as a "new" message
        self.assertEqual(v.resting(), [95.0, 110.0])
        self.assertIn("no longer valid", api.sent[-1])

    def test_stale_command_and_expired_button_change_nothing(self):
        bot, api, conn, br, v, tid = setup()
        msg(bot, "/protect off", age=61)
        self.assertIn("NOT APPLIED", api.sent[-1])
        msg(bot, "/protect off")
        tap(bot, button(api), age=61)
        self.assertEqual(v.resting(), [95.0, 110.0])

    def test_restart_cancels_a_waiting_confirmation(self):
        bot, api, conn, br, v, yes = self.ask()
        again = restart(bot, conn, br)
        again.started = time.time() - 3600                      # even if the age rules would allow it
        tap(again, yes)
        again.protect()
        self.assertEqual(v.resting(), [95.0, 110.0])

    def test_changed_position_count_needs_a_new_warning(self):
        bot, api, conn, br, v, yes = self.ask()
        v.fire(95.0)
        bot.protect()
        tap(bot, yes)
        self.assertIn("number of open positions changed", api.sent[-1])
        self.assertEqual(conn.execute("SELECT value FROM runtime_state WHERE key='exchange_stops'").fetchone(), None)

    def test_slow_cancellation_is_reported_as_unconfirmed(self):
        bot, api, conn, br, v, yes = self.ask()
        v.slow_cancel = True
        tap(bot, yes)
        self.assertIn("NOT yet confirmed", api.sent[-1])
        v.settle()
        bot.protect()
        self.assertEqual(br.protector.rows(), [])


if __name__ == "__main__":
    unittest.main()
