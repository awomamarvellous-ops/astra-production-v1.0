"""Stage 4: portfolio backtest and shared limits. Run: python -m unittest test_portfolio"""
import unittest
from dataclasses import replace

import astra_backtest as bt
import astra_portfolio as pf
from astra_config import load_settings
from astra_risk import check_limits, too_correlated
import test_research
from test_research import make_series
import astra_research

H = bt.H
RISK = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).risk


def flat(n=100):
    return [{"time": i * H, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0, "volume": 1.0} for i in range(n)]


def market(names):
    return {s: flat() for s in names}


class Limits(unittest.TestCase):
    def test_max_open_trades_and_cash(self):
        names = "ABCDEF"
        r = pf.simulate(market(names), {s: {10 * H: (95.0, 110.0, "x")} for s in names}, RISK)
        self.assertEqual(r["max_open"], RISK.maximum_open_trades)
        self.assertEqual(r["refused"], {"maximum open trades reached": 2})

    def test_risk_per_trade_is_what_is_lost_at_the_stop(self):
        data = market("A")
        data["A"][20]["low"] = 94.0
        r = pf.simulate(data, {"A": {10 * H: (95.0, 110.0, "x")}}, RISK, slip=0.0)
        self.assertAlmostEqual(r["final"], 10_000 * (1 - RISK.risk_per_trade_pct / 100), places=2)

    def test_exposure_is_capped(self):
        tight = {s: {10 * H: (99.9, 110.0, "x")} for s in "ABCD"}          # tiny stops want very large positions
        r = pf.simulate(market("ABCD"), tight, RISK)
        spent = sum(t["qty"] * t["entry"] for t in r["trades"])
        self.assertLessEqual(spent, 10_000 * RISK.max_exposure_pct / 100 * 1.001)

    def test_loss_pause_applies(self):
        data = market("ABCD")
        for s in "ABC":
            data[s][11]["low"] = 94.0
        sigs = {s: {10 * H: (95.0, 110.0, "x")} for s in "ABC"}
        sigs["D"] = {13 * H: (95.0, 110.0, "x")}
        r = pf.simulate(data, sigs, RISK)
        self.assertEqual(r["refused"], {"consecutive-loss pause": 1})

    def test_drawdown_stop_ends_entries(self):
        data = market("A")
        for i in range(11, 99, 2):
            data["A"][i]["low"] = 90.0
        sigs = {"A": {i * H: (95.0, 110.0, "x") for i in range(10, 98, 2)}}
        loose = replace(RISK, risk_per_trade_pct=4, max_drawdown_pct=10, daily_loss_limit_pct=99, weekly_loss_limit_pct=99,
                        max_consecutive_losses=999, max_open_risk_pct=99)
        a = pf.simulate(data, sigs, loose)
        b = pf.simulate(data, sigs, loose, halt=False)
        self.assertIsNotNone(a["halted_at"])
        self.assertLess(len(a["trades"]), len(b["trades"]))

    def test_shared_limit_function(self):
        self.assertEqual(check_limits(RISK, 1000, ["A"], "A", 0, 0, 0, 0, [])[1], "already holding A")
        self.assertFalse(check_limits(RISK, 1000, [], "A", 0, 0, -20, 0, [])[0])
        self.assertTrue(check_limits(RISK, 1000, [], "A", 0, 0, 0, 0, [])[0])

    def test_correlation_limit_is_off_by_default(self):
        closes = [c["close"] for c in make_series(100, 0)]
        self.assertEqual(too_correlated(RISK, closes, [closes, closes]), "")
        self.assertIn("move together", too_correlated(replace(RISK, max_correlation=0.8), closes, [closes, closes]))


class Signals(unittest.TestCase):
    def test_signals_never_see_the_entry_bar(self):
        bars, seen = flat(400), []

        def spy(s, c1, c4, cfg):
            seen.append(c1[-1]["time"])

            class R:
                accepted, entry, stop_loss, take_profit, score, strategy = True, 100.0, 95.0, 110.0, 1, "x"
            return R()
        out = pf.signals("A", bars, {"x": spy}, None, lambda a, b: "uptrend")
        self.assertEqual(min(out), min(seen) + H)


class PortfolioCommand(unittest.TestCase):
    setUp, get, wait = test_research.Commands.setUp, test_research.Commands.get, test_research.Commands.wait

    def test_report_and_csv(self):
        self.bot.s.risk = RISK
        astra_research.cmd_data(self.bot, ["load", "60"], get=self.get)
        self.wait()
        self.sent.clear()
        reply = astra_research.cmd_portfolio(self.bot, ["30", "nogate"], regime_fn=lambda a, b: "uptrend")
        self.assertIn("2 watchlist coins", reply)
        self.wait()
        text = "\n".join(self.sent)
        self.assertIn("As live would run", text)
        self.assertIn("Blind entry", text)
        self.assertEqual(self.docs[-1][0], "portfolio_trades.csv")


if __name__ == "__main__":
    unittest.main()
