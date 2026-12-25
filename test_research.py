"""Tests for the free-history loader, the backtest engine and the /data and /backtest commands (no internet needed)."""
import os
import random
import tempfile
import time
import unittest
from types import SimpleNamespace

import io
import zipfile

import astra_backtest as bt
import astra_gate
import astra_history as hist
import astra_research

H = 3_600_000


def make_series(n, end_ms, seed=1, start_price=100.0, drift=0.0):
    """n hourly bars ending at end_ms (the last bar OPENS at end_ms)."""
    rnd, p, out = random.Random(seed), start_price, []
    for i in range(n):
        o = p
        p *= 1 + drift + rnd.uniform(-0.006, 0.006)
        out.append({"time": end_ms - (n - 1 - i) * H, "open": o, "high": max(o, p) * 1.002, "low": min(o, p) * 0.998, "close": p, "volume": 1000.0})
    return out


def fake_get(series):
    calls = []

    def get(path, params):
        calls.append(params)
        lo, hi, limit = params["start"], params["end"], params["limit"]
        rows = [b for b in series if lo <= b["time"] <= hi]
        rows.sort(key=lambda b: -b["time"])
        return {"list": [[str(b["time"]), str(b["open"]), str(b["high"]), str(b["low"]), str(b["close"]), str(b["volume"]), "0"] for b in rows[:limit]]}
    get.calls = calls
    return get


class HistoryLoader(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000_000 - 1_800_000_000_000 % H + 1_234_567          # inside an hour: that hour's candle is unfinished
        self.newest_closed = self.now - self.now % H - H
        self.series = make_series(3005, self.now - self.now % H + 5 * H)           # includes the unfinished candle and a few later hours
        self.hist = hist.connect_history(":memory:")

    def test_pages_through_history_and_excludes_the_unfinished_candle(self):
        get = fake_get(self.series)
        added = hist.load_symbol(self.hist, "BTC/USDT", 90, get=get, now_ms=self.now, sleep=lambda x: None)
        bars = hist.load_candles(self.hist, "BTC/USDT")
        self.assertEqual(added, 90 * 24 + 1)
        self.assertEqual(len(bars), 90 * 24 + 1)
        self.assertEqual(bars[-1]["time"], self.newest_closed)
        self.assertEqual(hist.count_gaps(bars), 0)
        self.assertEqual(len({b["time"] for b in bars}), len(bars))
        self.assertGreaterEqual(len(get.calls), 3)                                  # more than 1000 bars needs several pages

    def test_resumes_extends_forward_and_backfills(self):
        get = fake_get(self.series)
        hist.load_symbol(self.hist, "BTC/USDT", 60, get=get, now_ms=self.now, sleep=lambda x: None)
        self.assertEqual(hist.load_symbol(self.hist, "BTC/USDT", 60, get=get, now_ms=self.now, sleep=lambda x: None), 0)
        self.assertEqual(hist.load_symbol(self.hist, "BTC/USDT", 60, get=get, now_ms=self.now + 3 * H, sleep=lambda x: None), 3)
        added = hist.load_symbol(self.hist, "BTC/USDT", 90, get=get, now_ms=self.now + 3 * H, sleep=lambda x: None)
        self.assertEqual(added, 30 * 24 - 3)                                        # the 90-day window slid forward by the 3 hours
        self.assertEqual(hist.count_gaps(hist.load_candles(self.hist, "BTC/USDT")), 0)

    def test_a_young_market_loads_only_what_exists(self):
        young = make_series(500, self.now - self.now % H)
        added = hist.load_symbol(self.hist, "NEW/USDT", 180, get=fake_get(young), now_ms=self.now, sleep=lambda x: None)
        self.assertEqual(added, 499)                                                # 500 bars minus the unfinished one


class Engine(unittest.TestCase):
    def flat_bars(self, n=400):
        return [{"time": 1_700_000_000_000 + i * H, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0, "volume": 1.0} for i in range(n)]

    def strategy_at(self, index, bars, stop=98.0, target=104.0):
        when = bars[index]["time"]

        def fn(sym, c1, c4, cfg):
            go = c1[-1]["time"] == when
            return SimpleNamespace(accepted=go, entry=100.0, stop_loss=stop, take_profit=target, score=90, strategy="fake", reject_reason="")
        return fn

    def test_target_hit_pays_the_exact_net_r_and_exits_only_on_later_bars(self):
        bars = self.flat_bars()
        bars[300]["high"] = 110.0                                                   # the entry bar's own range must NOT count
        bars[302]["high"] = 104.5
        trades, still = bt.run_symbol("X/USDT", bars, self.strategy_at(300, bars), None)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["reason"], t["bars"]), ("target", 2))
        self.assertAlmostEqual(t["r"], bt.trade_r(100.0 * (1 + bt.SLIP), 98.0, 104.0 * (1 - bt.SLIP)), places=9)
        self.assertGreater(t["r"], 1.5)
        self.assertFalse(still)

    def test_stop_hit_loses_about_one_r_plus_costs(self):
        bars = self.flat_bars()
        bars[301]["low"] = 97.0
        trades, _ = bt.run_symbol("X/USDT", bars, self.strategy_at(300, bars), None)
        self.assertEqual(trades[0]["reason"], "stop")
        self.assertLess(trades[0]["r"], -1.0)
        self.assertGreater(trades[0]["r"], -1.4)

    def test_stop_wins_when_one_bar_touches_both(self):
        bars = self.flat_bars()
        bars[301].update(high=105.0, low=97.0)
        trades, _ = bt.run_symbol("X/USDT", bars, self.strategy_at(300, bars), None)
        self.assertEqual(trades[0]["reason"], "stop")

    def test_one_position_at_a_time_and_open_trade_at_the_end_is_valued_at_the_last_close(self):
        bars = self.flat_bars(320)
        trades, still = bt.run_symbol("X/USDT", bars, self.strategy_at(318, bars), None)
        self.assertEqual([t["reason"] for t in trades], ["end"])
        self.assertTrue(still)
        calls = []

        def always(sym, c1, c4, cfg):
            calls.append(c1[-1]["time"])
            return SimpleNamespace(accepted=True, entry=100.0, stop_loss=98.0, take_profit=104.0, score=1, strategy="f", reject_reason="")
        bars = self.flat_bars(330)
        bt.run_symbol("X/USDT", bars, always, None)
        self.assertEqual(len(calls), 1)                                             # a flat market never exits, so no second entry

    def test_strategy_only_ever_sees_closed_candles_and_complete_4h_bars(self):
        seen = []

        def spy(sym, c1, c4, cfg):
            seen.append((c1[-1]["time"], c4[-1]["time"] + 4 * H if c4 else None))
            return SimpleNamespace(accepted=False, entry=0, stop_loss=0, take_profit=0, score=0, strategy="s", reject_reason="no")
        bars = self.flat_bars(400)
        bt.run_symbol("X/USDT", bars, spy, None)
        for last_1h, end_4h in seen:
            self.assertLessEqual(end_4h, last_1h + H)                               # the newest 4h bar finished by now: no peeking

    def test_summary_statistics(self):
        trades = [{"r": r, "exit_time": i} for i, r in enumerate([2.0, -1.0, 2.0, -1.0, -1.0, 2.0])]
        s = bt.summarize(trades)
        self.assertEqual((s["n"], s["wins"]), (6, 3))
        self.assertAlmostEqual(s["expectancy"], 0.5)
        self.assertAlmostEqual(s["profit_factor"], 2.0)
        self.assertAlmostEqual(s["max_dd_r"], 2.0)
        self.assertLess(s["win_ci"][0], 50.0)
        self.assertEqual(bt.verdict(s, [(2, 1.0)] * 4), "too few trades to judge")
        many = {"n": 80, "expectancy": 0.4, "se": 0.1}
        self.assertEqual(bt.verdict(many, [(20, .5), (20, .3), (20, -.1), (20, .6)]).split(" - ")[0], "promising")
        self.assertIn("unstable", bt.verdict(many, [(20, .5), (20, -.3), (20, -.1), (20, .6)]))
        self.assertEqual(bt.verdict({"n": 80, "expectancy": -0.1, "se": 0.1}, []), "no edge in this period")

    def test_blind_entry_yardstick_has_an_edge_in_a_rising_market_and_not_in_a_falling_one(self):
        end = 1_700_000_000_000
        up = bt.summarize(bt.baseline("U/USDT", make_series(900, end, seed=3, drift=0.004)))
        down = bt.summarize(bt.baseline("D/USDT", make_series(900, end, seed=3, drift=-0.004)))
        self.assertGreater(up["expectancy"], 0.3)
        self.assertLess(down["expectancy"], -0.5)


class Commands(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.sent, self.docs = [], []
        api = SimpleNamespace(send_document=lambda chat, name, data, caption="": self.docs.append((name, data)))
        self.bot = SimpleNamespace(
            s=SimpleNamespace(db_path=os.path.join(self.dir, "astra.db"), owner_id=1, strategy=SimpleNamespace(minimum_score=75, min_risk_reward=2.0, timeframe="1h")),
            api=api, say=self.sent.append, watchlist=lambda: ["BTC/USDT", "ETH/USDT"], shadow_list=lambda: ["HYPE/USDT"])
        self.now = int(time.time() * 1000)
        end = self.now - self.now % H - H
        self.series = {"BTC/USDT": make_series(1800, end, seed=1), "ETH/USDT": make_series(1800, end, seed=2), "HYPE/USDT": make_series(1800, end, seed=3)}

    def get(self, path, params):
        sym = params["symbol"][:-4] + "/USDT"
        return fake_get(self.series[sym])(path, params)

    def wait(self):
        astra_research.RUN["thread"].join(timeout=60)

    def test_data_load_status_and_busy_guard(self):
        self.assertIn("No history yet", astra_research.cmd_data(self.bot, []))
        reply = astra_research.cmd_data(self.bot, ["load", "40"], get=self.get)
        self.assertIn("Downloading 40 days", reply)
        self.wait()
        self.assertTrue(any("History download finished" in m and "3 coins" in m for m in self.sent))
        status = astra_research.cmd_data(self.bot, [])
        self.assertIn("HYPE/USDT: 961 bars", status)
        self.assertNotIn("missing", status)

    def test_backtest_needs_data_then_reports_and_sends_the_trades(self):
        self.assertIn("/data load", astra_research.cmd_backtest(self.bot, ["30"], strategies={}))
        astra_research.cmd_data(self.bot, ["load", "60"], get=self.get)
        self.wait()
        self.sent.clear()

        def every_day(sym, c1, c4, cfg):                                            # trades at 12:00 UTC each day, 2% stop, 4% target
            go = (c1[-1]["time"] // H) % 24 == 12
            c = c1[-1]["close"]
            return SimpleNamespace(accepted=go, entry=c, stop_loss=c * 0.98, take_profit=c * 1.04, score=80, strategy="daily", reject_reason="")
        reply = astra_research.cmd_backtest(self.bot, ["30"], strategies={"daily": every_day}, regime_fn=lambda c1, c4: "testregime")
        self.assertIn("Backtest started on 3 coins, requested the last 30 days", reply)
        self.assertIn("already running", astra_research.cmd_backtest(self.bot, ["30"], strategies={"daily": every_day}))
        self.wait()
        report = [m for m in self.sent if m.startswith("🧪")][0]
        self.assertIn("daily:", report)
        self.assertIn("by quarter of the period", report)
        self.assertIn("Yardstick", report)
        self.assertEqual(self.docs[0][0], "backtest_trades.csv")
        rows = self.docs[0][1].decode().strip().splitlines()
        self.assertGreater(len(rows), 10)
        self.assertIn("testregime", rows[1])

    def test_a_failing_strategy_is_reported_not_swallowed_silently(self):
        astra_research.cmd_data(self.bot, ["load", "60"], get=self.get)
        self.wait()
        self.sent.clear()

        def broken(sym, c1, c4, cfg):
            raise RuntimeError("boom")
        astra_research.cmd_backtest(self.bot, ["30"], strategies={"x": broken}, regime_fn=lambda a, b: "")
        self.wait()
        self.assertTrue(any("backtest failed" in m for m in self.sent))

    def test_report_states_what_was_really_covered(self):
        astra_research.cmd_data(self.bot, ["load", "40"], get=self.get)
        self.wait()
        self.sent.clear()
        quiet = lambda *a: SimpleNamespace(accepted=False, strategy="q", reject_reason="")
        astra_research.cmd_backtest(self.bot, ["3000"], strategies={"q": quiet}, regime_fn=lambda a, b: "")
        self.wait()
        text = "\n".join(self.sent)
        self.assertIn("requested the last 3000 days", text)
        self.assertIn("% of the requested period", text)


class Periods(unittest.TestCase):
    def test_nothing_is_silently_replaced(self):
        p = astra_research.parse_period
        self.assertEqual(p([])[0], ("days", 120))
        self.assertEqual(p(["all"])[0], ("all",))
        self.assertEqual(p(["9999"])[0], ("days", 9999))
        self.assertEqual(p(["365", "nogate"])[:2], (("days", 365), False))
        self.assertEqual(p(["2024-01-01", "2024-12-31"])[0][0], "range")
        for bad in (["3000d"], ["5"], ["2024-13-01", "2024-12-31"], ["a", "b", "c"]):
            self.assertIsNone(p(bad)[0])
            self.assertTrue(p(bad)[2])


class Realism(unittest.TestCase):
    def bars(self):
        return [{"time": i * H, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0, "volume": 1.0} for i in range(320)]

    def once(self, when):
        return lambda s, c1, c4, cfg: SimpleNamespace(accepted=c1[-1]["time"] == when * H, entry=100.0, stop_loss=98.0,
                                                      take_profit=104.0, score=1, strategy="f", reject_reason="")

    def test_gap_through_the_stop_fills_at_the_open(self):
        bars = self.bars()
        bars[302].update(open=80.0, high=81.0, low=79.0, close=80.0)
        t = bt.run_symbol("X", bars, self.once(300), None)[0][0]
        self.assertAlmostEqual(t["exit"], 80.0 * (1 - bt.SLIP))
        self.assertLess(t["r"], -5)

    def test_entry_is_the_next_open_with_levels_moved_along(self):
        bars = self.bars()
        bars[301].update(open=101.0, high=101.2, low=100.8, close=101.0)
        t = bt.run_symbol("X", bars, self.once(300), None)[0][0]
        self.assertAlmostEqual(t["entry"], 101.0 * (1 + bt.SLIP))
        self.assertEqual((t["stop"], t["target"], t["entry_time"]), (99.0, 105.0, 301 * H))

    def test_no_entry_across_a_data_gap(self):
        bars = self.bars()
        del bars[301]
        self.assertEqual(bt.run_symbol("X", bars, self.once(300), None)[0], [])


class DataQuality(unittest.TestCase):
    def test_impossible_candles_are_refused_and_holes_are_repaired(self):
        self.assertFalse(hist.valid_bar(0, 10, 9, 8, 10, 1))                        # high below open
        self.assertFalse(hist.valid_bar(5, 10, 11, 9, 10, 1))                       # not on the hour
        self.assertFalse(hist.valid_bar(0, float("nan"), 11, 9, 10, 1))
        now = 1_800_000_000_000 - 1_800_000_000_000 % H
        series, db = make_series(2000, now - H), hist.connect_history(":memory:")
        hist.load_symbol(db, "X/USDT", 60, get=fake_get(series), now_ms=now, sleep=lambda x: None)
        times = [b["time"] for b in hist.load_candles(db, "X/USDT")]
        db.execute("DELETE FROM bars WHERE ts>=? AND ts<=?", (times[100], times[400]))
        db.execute("UPDATE bars SET high=0 WHERE ts=?", (times[600],))
        hist.load_symbol(db, "X/USDT", 60, get=fake_get(series), now_ms=now, sleep=lambda x: None)
        c = hist.coverage(hist.load_candles(db, "X/USDT"))
        self.assertEqual((c["missing"], c["invalid"], c["bars"]), (0, 0, len(times)))


class RegimeGate(unittest.TestCase):
    def setUp(self):
        astra_gate.ALLOWED["value"] = {"uptrend"}

    def tearDown(self):
        astra_gate.ALLOWED["value"] = {"uptrend"}

    def sig(self, accepted=True):
        return SimpleNamespace(accepted=accepted, reject_reason="", entry=100.0, stop_loss=98.0, take_profit=104.0, score=90, strategy="s")

    def test_parse(self):
        self.assertEqual(astra_gate.parse("off"), (None, ""))
        self.assertEqual(astra_gate.parse("Uptrend, range"), ({"uptrend", "range"}, ""))
        self.assertFalse(astra_gate.parse("sideways")[0])
        self.assertFalse(astra_gate.parse("")[0])

    def test_signal_is_refused_outside_the_allowed_regime_with_a_reason(self):
        fn = astra_gate.gate(lambda *a: self.sig(), regime_fn=lambda c1, c4: "downtrend")
        s = fn("X/USDT", [], [], None)
        self.assertFalse(s.accepted)
        self.assertIn("regime gate: market is downtrend", s.reject_reason)
        up = astra_gate.gate(lambda *a: self.sig(), regime_fn=lambda c1, c4: "uptrend")("X/USDT", [], [], None)
        self.assertTrue(up.accepted)

    def test_only_accepted_signals_are_touched_and_unknown_regimes_are_refused(self):
        rejected = astra_gate.gate(lambda *a: self.sig(accepted=False), regime_fn=lambda a, b: "downtrend")("X", [], [], None)
        self.assertEqual(rejected.reject_reason, "")                               # the strategy's own verdict is kept
        unknown = astra_gate.gate(lambda *a: self.sig(), regime_fn=lambda a, b: "unknown")("X", [], [], None)
        self.assertFalse(unknown.accepted)

    def test_settings_can_be_changed_switched_off_and_bad_input_changes_nothing(self):
        self.assertTrue(astra_gate.set_allowed("uptrend,range")[0])
        fn = astra_gate.gate(lambda *a: self.sig(), regime_fn=lambda a, b: "range")
        self.assertTrue(fn("X", [], [], None).accepted)
        ok, err = astra_gate.set_allowed("moon")
        self.assertFalse(ok)
        self.assertEqual(astra_gate.ALLOWED["value"], {"uptrend", "range"})
        astra_gate.set_allowed("off")
        self.assertTrue(astra_gate.gate(lambda *a: self.sig(), regime_fn=lambda a, b: "downtrend")("X", [], [], None).accepted)
        self.assertIn("OFF", astra_gate.describe())

    def test_gate_all_wraps_every_strategy(self):
        wrapped = astra_gate.gate_all({"a": lambda *x: self.sig(), "b": lambda *x: self.sig()}, regime_fn=lambda a, b: "range")
        self.assertEqual(set(wrapped), {"a", "b"})
        self.assertFalse(wrapped["a"]("X", [], [], None).accepted)


class ExportCommand(Commands):
    def test_export_sends_one_csv_per_coin(self):
        self.assertIn("Nothing to export", astra_research.cmd_data(self.bot, ["export"]))
        astra_research.cmd_data(self.bot, ["load", "40"], get=self.get)
        self.wait()
        reply = astra_research.cmd_data(self.bot, ["export"])
        self.assertIn("Sent 3 coins", reply)
        name, data = self.docs[-1]
        self.assertEqual(name, "astra-history.zip")
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertEqual(sorted(z.namelist()), ["BTCUSDT_1h.csv", "ETHUSDT_1h.csv", "HYPEUSDT_1h.csv", "README.txt"])
        rows = z.read("BTCUSDT_1h.csv").decode().strip().splitlines()
        self.assertEqual(rows[0], "time,open,high,low,close,volume")
        self.assertEqual(len(rows) - 1, 40 * 24 + 1)


if __name__ == "__main__":
    unittest.main()
