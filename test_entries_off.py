"""Phase A step 1: no buys from unvalidated strategies. Run: python -m unittest test_entries_off"""
import unittest
from dataclasses import replace

from astra_config import load_settings
from astra_strategies import Signal
from test_astra import FakeDemoClient, make_bot, send

SIG = Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout")


def locked(env="demo"):
    """A bot exactly as production builds it: Settings as shipped."""
    from astra_bot import Bot
    client = FakeDemoClient()
    bot, api, conn, br, backup = make_bot(env, client=client)
    shipped = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"})
    bot = Bot(replace(bot.s, strategy_entries=shipped.strategy_entries), conn, api, bot.market, br, backup, bot.guard)
    return bot, api, conn, br, client


def buys(client):
    return [o for o in client.orders if o[0] == "Buy"]


class EntriesOff(unittest.TestCase):
    def test_off_as_shipped(self):
        self.assertFalse(load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).strategy_entries)

    def test_broker_refuses_every_strategy(self):
        bot, api, conn, br, client = locked()
        self.assertIsNone(br.open_position(SIG, 1.0))
        self.assertEqual(buys(client), [])

    def test_no_prompt_and_no_order_from_scanning_in_either_mode(self):
        import astra_bot
        STRATEGIES = astra_bot.STRATEGIES          # the gated list the bot really scans with
        for mode in ("on", "off"):
            bot, api, conn, br, client = locked()
            conn.execute("INSERT OR REPLACE INTO runtime_state(key,value) VALUES('mode',?)",
                         ("auto" if mode == "on" else "manual",))
            saved = dict(STRATEGIES)
            STRATEGIES.clear()
            STRATEGIES["breakout"] = lambda s, c1, c4, cfg: Signal(s, "1h", 99, c1[-1]["close"], c1[-1]["close"] * .95,
                                                                  c1[-1]["close"] * 1.1, 2.0, "up", "r", True, "", "breakout")
            try:
                bot.scan("BTC/USDT")
            finally:
                STRATEGIES.clear()
                STRATEGIES.update(saved)
            self.assertEqual(buys(client), [])
            rows = conn.execute("SELECT status, reject_reason FROM signals").fetchall()
            self.assertEqual({r[0] for r in rows}, {"rejected"})
            self.assertIn(astra_bot.ENTRIES_OFF, [r[1] for r in rows])
            self.assertFalse(any("Approve" in m for m in api.sent))

    def test_old_prompt_cannot_be_approved(self):
        bot, api, conn, br, client = locked()
        sid = bot.record_signal(SIG, "pending")
        bot.on_button("ok:%d" % sid)
        bot.execute(sid, SIG)
        self.assertEqual(buys(client), [])

    def test_controlled_test_trade_still_works(self):
        bot, api, conn, br, client = locked()
        bot.init_accounting()
        send(bot, "/testtrade")
        self.assertIn("TEST OK", api.sent[-1])
        self.assertEqual(len(buys(client)), 1)

    def test_existing_position_stays_managed(self):
        bot, api, conn, br, client = locked()
        br.allow_strategy_entries = True
        tid = br.open_position(SIG, 1.0)
        br.allow_strategy_entries = False
        conn.execute("UPDATE trades SET stop_loss=999999")
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(conn.execute("SELECT status FROM trades WHERE id=?", (tid,)).fetchone()[0], "closed")

    def test_auto_and_status_say_off(self):
        bot, api, conn, br, client = locked()
        send(bot, "/auto on")
        self.assertIn("switched OFF", api.sent[-1])
        send(bot, "/status")
        self.assertIn("Strategy buys: OFF", api.sent[-1])


if __name__ == "__main__":
    unittest.main()
