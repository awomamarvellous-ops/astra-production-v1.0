"""Stop-loss and take-profit resting on the exchange, and the persistent buttons. Run: python -m unittest test_bybit_stops"""
import time
import unittest

from astra_db import set_state
from astra_exchange import BybitAPIError, ExchangeError
from astra_strategies import Signal
from astra_ui import BUTTONS, keyboard
from test_astra import FakeDemoClient, make_bot, send

SIG = Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout")


class Venue(FakeDemoClient):
    """Behaves like Bybit's spot conditional orders."""
    refuse = lose_reply = slow_cancel = False

    def __init__(self):
        super().__init__()
        self.triggers, self.fills = {}, {}

    def trigger_order(self, symbol, qty, trigger, link):
        if self.refuse:
            raise BybitAPIError(170000, "not supported")
        self.triggers[link] = {"symbol": symbol, "qty": float(qty), "trigger": float(trigger), "status": "Untriggered",
                               "orderId": "t%d" % (len(self.triggers) + 1)}
        if self.lose_reply:
            raise ExchangeError("timeout")
        return self.triggers[link]["orderId"]

    def order_by_link(self, symbol, link):
        t = self.triggers.get(link)
        return t and {"orderId": t["orderId"], "status": t["status"], "qty": t.get("done", 0.0)}

    def cancel_trigger(self, symbol, link):
        t = self.triggers.get(link)
        if not t or t["status"] != "Untriggered":
            raise BybitAPIError(170213, "order does not exist")
        if self.slow_cancel:
            t["asked"] = True                  # accepted, not yet done
        else:
            t["status"] = "Deactivated"

    def settle(self):
        """The delayed cancellations take effect."""
        for t in self.triggers.values():
            if t.pop("asked", False) and t["status"] == "Untriggered":
                t["status"] = "Deactivated"

    def open_triggers(self, symbol):
        return [{"orderId": t["orderId"], "link": k} for k, t in self.triggers.items()
                if t["symbol"] == symbol and t["status"] == "Untriggered"]

    def open_orders(self, symbol):
        return [dict(o, side="Sell", status="Untriggered") for o in self.open_triggers(symbol)]

    def fire(self, price, part=1.0):
        t = next(t for t in self.triggers.values() if t["trigger"] == price and t["status"] == "Untriggered")
        qty = t["qty"] * part
        t["status"], t["done"] = "Filled" if part == 1 else "PartiallyFilledCanceled", qty
        self.fills[t["orderId"]] = [{"qty": qty, "price": price, "fee": 0.01, "fee_coin": "USDT",
                                     "exec_id": t["orderId"] + "e", "time": 1}]

    def executions(self, symbol, order_id):
        return self.fills[order_id] if order_id in self.fills else super().executions(symbol, order_id)

    def resting(self):
        return sorted(t["trigger"] for t in self.triggers.values() if t["status"] == "Untriggered")


def setup():
    venue = Venue()
    bot, api, conn, br, _ = make_bot("demo", client=venue)
    tid = br.open_position(SIG, 1.0)
    bot.market.get_price = lambda s: 100.0
    return bot, api, conn, br, venue, tid


def trade(conn, tid):
    return conn.execute("SELECT * FROM trades WHERE id=?", (tid,)).fetchone()


def sells(venue):
    return [o for o in venue.orders if o[0] == "Sell"]


class OnExchange(unittest.TestCase):
    def test_both_orders_are_placed_once(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        bot.protect()
        self.assertEqual(v.resting(), [95.0, 110.0])
        self.assertEqual(len(v.triggers), 2)
        self.assertTrue(br.protector.covered(tid))

    def test_exchange_stop_is_recorded_once_and_the_target_is_cancelled(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        v.fire(95.0)
        bot.protect()
        bot.protect()
        self.assertEqual((trade(conn, tid)["status"], trade(conn, tid)["exit_reason"]), ("closed", "stop_loss"))
        self.assertEqual(v.resting(), [])
        self.assertEqual(sells(v), [])
        self.assertEqual(sum("TRADE CLOSED" in m for m in api.sent), 1)

    def test_manual_close_cancels_bybit_orders_first(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        br.close_trade(tid, 100.0, "manual")
        self.assertEqual((v.resting(), len(sells(v))), ([], 1))

    def test_never_sells_twice_when_bybit_already_triggered(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        v.fire(95.0)
        with self.assertRaises(ExchangeError):
            br.close_trade(tid, 95.0, "manual")
        self.assertEqual(sells(v), [])
        bot.protect()
        self.assertEqual(trade(conn, tid)["status"], "closed")

    def test_partial_fill_reprotects_the_remainder(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        qty = trade(conn, tid)["qty"]
        v.fire(95.0, part=0.5)
        bot.protect()
        bot.protect()
        self.assertEqual(trade(conn, tid)["status"], "open")
        self.assertAlmostEqual(trade(conn, tid)["qty"], qty / 2, places=6)
        live = [t for t in v.triggers.values() if t["status"] == "Untriggered"]
        self.assertEqual(len(live), 2)
        self.assertTrue(all(t["qty"] <= trade(conn, tid)["qty"] + 1e-9 for t in live))

    def test_refusal_warns_and_leaves_the_software_stop_working(self):
        bot, api, conn, br, v, tid = setup()
        v.refuse = True
        bot.protect()
        self.assertFalse(br.protector.covered(tid))
        self.assertTrue(any("could not place" in m for m in api.sent))
        conn.execute("UPDATE trades SET stop_loss=999999")
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(trade(conn, tid)["status"], "closed")

    def test_lost_reply_does_not_create_duplicates(self):
        bot, api, conn, br, v, tid = setup()
        v.lose_reply = True
        bot.protect()
        v.lose_reply = False
        for _ in range(3):
            bot.protect()
        self.assertEqual(v.resting(), [95.0, 110.0])

    def test_backup_sell_only_after_bybit_fails_to_act(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        bot.market.get_price = lambda s: 90.0
        bot.check_exits("BTC/USDT")
        self.assertEqual(sells(v), [])
        set_state(conn, "breach_%d" % tid, "1")
        bot.check_exits("BTC/USDT")
        self.assertEqual((len(sells(v)), v.resting()), (1, []))

    def test_reconcile_accepts_the_resting_orders(self):
        bot, api, conn, br, v, tid = setup()
        bot.protect()
        send(bot, "/reconcile")
        self.assertNotIn("unexpected open", api.sent[-1])

    def test_unknown_leftover_orders_are_cancelled(self):
        bot, api, conn, br, v, tid = setup()
        v.trigger_order("BTC/USDT", "1", "50", "astra-p-orphan")
        bot.protect()
        self.assertEqual(v.triggers["astra-p-orphan"]["status"], "Deactivated")

    def test_switch_off_and_report(self):
        bot, api, conn, br, v, tid = setup()
        send(bot, "/protect")
        self.assertIn("✅", api.sent[-1])
        send(bot, "/protect off")
        bot.on_button(api.last_markup["inline_keyboard"][0][0]["callback_data"])
        self.assertEqual(v.resting(), [])
        send(bot, "/protect")
        self.assertIn("NOT on Bybit", api.sent[-1])


class Buttons(unittest.TestCase):
    def tap(self, bot, text):
        bot.handle_update({"update_id": 1, "message": {"from": {"id": bot.s.owner_id}, "text": text, "date": int(time.time())}})

    def test_every_button_does_something(self):
        for label in BUTTONS:
            bot, api, conn, br, v, tid = setup()
            seen = len(api.sent)
            self.tap(bot, label)
            self.assertGreater(len(api.sent), seen, label)
            self.assertNotIn("Unknown command", " ".join(api.sent[seen:]), label)

    def test_stop_is_immediate_but_resume_asks(self):
        bot, api, conn, br, v, tid = setup()
        self.tap(bot, "🛑 STOP")
        self.assertTrue(bot.halted())
        self.tap(bot, "▶️ Resume")
        self.assertTrue(bot.halted())

    def test_keyboard_stays_open(self):
        self.assertTrue(keyboard()["is_persistent"])


if __name__ == "__main__":
    unittest.main()
