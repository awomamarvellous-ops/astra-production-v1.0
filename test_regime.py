"""Stage 6: regime classification and the signal-only monitor. Run: python -m unittest test_regime"""
import math
import random
import unittest

import astra_monitor as mon
import astra_regime as rg
from astra_config import load_settings
from astra_db import connect
from test_astra import FakeDemoClient, make_bot, send

RISK = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).risk
STEP = rg.TF_MS


def series(n, tf="4h", drift=0.0, noise=0.01, seed=1, start=0):
    r, price, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = price
        price *= math.exp(drift + r.gauss(0, noise))
        out.append({"time": start + i * STEP[tf], "open": o, "high": max(o, price) * 1.003, "low": min(o, price) * 0.997,
                    "close": price, "volume": 100 * (1 + 3 * (r.random() > 0.9))})
    return out


class Regimes(unittest.TestCase):
    def test_later_bars_never_change_earlier_labels(self):
        bars = series(700)
        self.assertEqual(rg.classify(bars, "4h")[:500], rg.classify(bars[:500], "4h"))

    def test_trends_and_short_history(self):
        self.assertEqual(rg.classify(series(300, drift=0.01, noise=0.002), "4h")[-1]["trend"], "strong_up")
        self.assertEqual(rg.classify(series(300, drift=-0.01, noise=0.002), "4h")[-1]["trend"], "strong_down")
        self.assertTrue(all(r is None for r in rg.classify(series(100), "4h")))

    def test_confirmation_reduces_switching(self):
        bars = series(3000, noise=0.02)
        changes = []
        for n in (1, 3):
            seq = [r["trend"] for r in rg.classify(bars, "4h", {"confirm": n}) if r]
            changes.append(sum(a != b for a, b in zip(seq, seq[1:])))
        self.assertLess(changes[1], changes[0])

    def test_shock_warning_is_immediate_and_gap_is_flagged(self):
        bars = series(300)
        bars[250]["low"] = bars[250]["close"] * 0.7
        self.assertTrue(rg.classify(bars, "4h")[250]["shock"])
        del bars[200]
        self.assertFalse(rg.classify(bars, "4h")[-1]["data_ok"])

    def test_only_closed_higher_bars_are_used(self):
        day = STEP["1d"]
        recs = {0: "first", day: "second"}
        self.assertEqual(rg.latest_closed(recs, [0, day], "1d", 2 * day - 1), "first")
        self.assertEqual(rg.latest_closed(recs, [0, day], "1d", 2 * day), "second")
        self.assertIsNone(rg.latest_closed(recs, [0, day], "1d", day - 1))

    def test_conflicting_timeframes(self):
        up, down, flat = ({"trend": t} for t in ("weak_up", "strong_down", "sideways"))
        self.assertEqual(rg.combined(up, down), "conflict")
        self.assertEqual(rg.combined(up, up), "bullish")
        self.assertEqual(rg.combined(up, flat), "neutral")
        self.assertEqual(rg.combined(None, up), "unknown")

    def test_market_breadth_labels_and_missing_coins(self):
        def daily(drift, n):
            return {s: (b, rg.classify(b, "1d")) for s, b in
                    ((c, series(200, "1d", drift, 0.001, k)) for k, c in enumerate(["BTC/USDT", "A", "B", "C", "D", "E"][:n]))}
        self.assertEqual(list(rg.market(daily(-0.01, 6)).values())[-1]["label"], "broad_weakness")
        self.assertIn(list(rg.market(daily(0.01, 6)).values())[-1]["label"], ("broad_strength", "alt_strength"))
        self.assertEqual(rg.market(daily(0.01, 4)), {})


def frames(until_ms, seeds=(3, 4)):
    out = {}
    for seed, sym in zip(seeds, ("BTC/USDT", "ETH/USDT")):
        out[sym] = {tf: [b for b in series(n, tf, 0.001, 0.02 if tf != "1h" else 0.01, seed) if b["time"] <= until_ms]
                    for tf, n in (("1h", 4800), ("4h", 1200), ("1d", 200))}
    return out


def table(conn):
    cols = "strategy, symbol, signal_time, entry, stop, status, exit_time, exit_price, r, portfolio_ok, qty, bars_held"
    return [tuple(r) for r in conn.execute("SELECT %s FROM research_signals ORDER BY signal_time, strategy, symbol" % cols)]


END = 200 * STEP["1d"]


class Monitoring(unittest.TestCase):
    def run_in_steps(self, conn, points):
        for t in points:                                   # a new Monitor each time is a restart
            mon.Monitor(start=0, background=False).process(conn, frames(t), RISK, t)

    def test_records_and_closes_signals(self):
        conn = connect(":memory:")
        self.run_in_steps(conn, [END])
        rows = table(conn)
        self.assertGreater(len(rows), 10)
        self.assertTrue(any(r[5] == "closed" for r in rows))

    def test_restarts_and_repeats_give_the_same_record(self):
        once, many = connect(":memory:"), connect(":memory:")
        points = [END // 2 + i * 7 * STEP["4h"] for i in range(0, 87)] + [END]
        self.run_in_steps(once, [END // 2, END])
        self.run_in_steps(many, points)
        self.run_in_steps(many, [END, END])
        self.assertEqual([r[:9] for r in table(once)], [r[:9] for r in table(many)])

    def test_nothing_before_the_forward_date_counts(self):
        conn = connect(":memory:")
        mon.Monitor(start=END // 2, background=False).process(conn, frames(END), RISK, END)
        self.assertTrue(all(r[2] >= END // 2 for r in table(conn)))

    def test_it_cannot_place_orders_and_does_not_touch_trades(self):
        client = FakeDemoClient()
        bot, api, conn, br, backup = make_bot("demo", client=client)

        class Data:
            source = "bybit"

            def get_candles(self, sym, tf, limit):
                return frames(END)[sym][tf]
        bot.research = mon.Monitor(client=Data(), start=0, background=False)
        bot.watchlist = lambda: ["BTC/USDT", "ETH/USDT"]
        bot.research.step(bot)
        bot.research.step(bot)
        self.assertGreater(len(table(conn)), 0)
        self.assertEqual(client.orders, [])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)
        send(bot, "/conditions")
        self.assertIn("Market", api.sent[-1])
        send(bot, "/conditions BTC")
        self.assertIn("4h and daily together", api.sent[-1])
        send(bot, "/research")
        self.assertIn("no orders", api.sent[-1])

    def test_bad_or_non_bybit_data_records_nothing(self):
        class Broken:
            source = "bybit"

            def get_candles(self, *a):
                raise RuntimeError("down")

        class Other(Broken):
            source = "binance"

            def get_candles(self, sym, tf, limit):
                return frames(END)[sym][tf]
        for client in (Broken(), Other()):
            bot, api, conn, br, backup = make_bot()
            bot.watchlist = lambda: ["BTC/USDT"]
            m = mon.Monitor(client=client, start=0, background=False)
            m.step(bot)
            m.step(bot)
            self.assertEqual(table(conn), [])
            self.assertIn("skipped", m.note)

    def test_switch_off(self):
        bot, api, conn, br, backup = make_bot()
        send(bot, "/research off")
        m = mon.Monitor(client=None, start=0, background=False)
        m.step(bot)
        self.assertEqual(m.last, 0.0)


if __name__ == "__main__":
    unittest.main()
