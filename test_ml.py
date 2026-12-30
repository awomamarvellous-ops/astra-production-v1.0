"""Stage 8: advisory ML. Run: python -m unittest test_ml"""
import math
import unittest

import astra_ml as ml
import astra_monitor as mon
from astra_strategies import Signal
from test_astra import FakeDemoClient, make_bot, send
from test_regime import series

DAY = 86_400_000
COINS = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "ADA/USDT", "BNB/USDT")
AT = 190 * DAY


def data(until=200 * DAY):
    return {s: {tf: [b for b in series(n, tf, 0.001, 0.01, k) if b["time"] <= until]
                for tf, n in (("1h", 4800), ("4h", 1200), ("1d", 200))} for k, s in enumerate(COINS, 1)}


def closed(d, at):
    return {s: {tf: [b for b in bars if b["time"] + {"1h": 3_600_000, "4h": 14_400_000, "1d": DAY}[tf] <= at]
                for tf, bars in frames.items()} for s, frames in d.items()}


FULL = data()


class Features(unittest.TestCase):
    def test_nothing_after_the_signal_is_used(self):
        a = ml.features(ml.context(FULL), "ETH/USDT", AT, 100.0, 95.0, "breakout", "live")
        b = ml.features(ml.context(closed(FULL, AT)), "ETH/USDT", AT, 100.0, 95.0, "breakout", "live")
        self.assertIsNotNone(a)
        self.assertEqual(a, b)

    def test_missing_or_stale_data_gives_no_score(self):
        ctx = ml.context(closed(FULL, AT))
        self.assertIsNone(ml.features(ctx, "ETH/USDT", AT + 30 * DAY, 100.0, 95.0, "breakout", "live"))
        self.assertIsNone(ml.features(ctx, "DOGE/USDT", AT, 100.0, 95.0, "breakout", "live"))
        self.assertIsNone(ml.features(ctx, "ETH/USDT", AT, 100.0, 105.0, "breakout", "live"))

    def test_shipped_models_match_the_features(self):
        models = ml.load_models()
        self.assertEqual(set(models), {"live", "candidates"})
        ctx = ml.context(closed(FULL, AT))
        for name, model in models.items():
            values = ml.features(ctx, "ETH/USDT", AT, 100.0, 95.0, "breakout", name)
            self.assertEqual(set(model["features"]), set(values))
            p = ml.probability(model, values)
            self.assertTrue(0 < p < 1)

    def test_logistic_arithmetic(self):
        model = {"features": ["a"], "mean": [1.0], "scale": [2.0], "coef": [3.0], "intercept": -1.0}
        self.assertAlmostEqual(ml.probability(model, {"a": 3.0}), 1 / (1 + math.exp(-2)))
        self.assertIsNone(ml.probability(model, {}))

    def test_missing_model_file_is_harmless(self):
        self.assertEqual(ml.load_models("/nonexistent"), {})


class Advisory(unittest.TestCase):
    def test_scores_once_and_changes_nothing_else(self):
        client = FakeDemoClient()
        bot, api, conn, br, _ = make_bot("demo", client=client)
        tid = br.open_position(Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout"), 1.0)
        conn.execute("UPDATE trades SET opened_at=datetime(?, 'unixepoch') WHERE id=?", (AT // 1000, tid))
        before, sent = tuple(conn.execute("SELECT * FROM trades").fetchone()), len(client.orders)
        self.assertEqual(ml.score_new(conn, FULL, br.environment, AT + DAY), 1)
        self.assertEqual(ml.score_new(conn, FULL, br.environment, AT + DAY), 0)
        self.assertEqual(tuple(conn.execute("SELECT * FROM trades").fetchone()), before)
        self.assertEqual(len(client.orders), sent)
        send(bot, "/ml")
        self.assertIn("advice only", api.sent[-1])
        self.assertIn("FAILED", api.sent[-1])

    def test_trading_modules_never_read_predictions(self):
        for name in ("astra_brokers.py", "astra_risk.py", "astra_strategies.py", "astra_gate.py", "astra_portfolio.py",
                     "astra_exits.py", "astra_protect.py", "astra_demotest.py", "astra_exchange.py", "astra_intents.py"):
            with open(name, encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("astra_ml", text, name)
            for table in ("ml_predictions", "ml_shadow", "ml_signal_log"):
                self.assertNotIn(table, text, name)


if __name__ == "__main__":
    unittest.main()
