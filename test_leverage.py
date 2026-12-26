"""Stage 10: simulators stay simulators. Run: python -m unittest test_leverage"""
import glob
import unittest

import sim_margin as margin
import sim_perp as perp


class Margin(unittest.TestCase):
    free = margin.MarginTerms(fee=0, slip=0, borrow_apr=0)

    def test_leverage_multiplies_gains_and_losses(self):
        for lev in (1, 3):
            self.assertAlmostEqual(margin.trade(100, 110, 100, 0, lev, self.free)[0], 0.1 * lev)
            self.assertAlmostEqual(margin.trade(100, 95, 95, 0, lev, self.free)[0], -0.05 * lev)

    def test_forced_sale_before_the_money_is_gone(self):
        ret, liquidated = margin.trade(100, 120, 60, 0, 3, self.free)
        self.assertTrue(liquidated)
        self.assertTrue(-1 <= ret < -0.8)
        self.assertFalse(margin.trade(100, 120, 1, 0, 1, self.free)[1])

    def test_interest_is_charged_on_borrowed_money_only(self):
        terms = margin.MarginTerms(fee=0, slip=0, borrow_apr=0.10)
        self.assertEqual(margin.trade(100, 100, 100, 8760, 1, terms)[0], 0)
        self.assertAlmostEqual(margin.trade(100, 100, 100, 8760, 3, terms)[0], -0.2)


class Perp(unittest.TestCase):
    free = perp.PerpTerms(fee=0, slip=0, funding=0)

    def test_liquidation_loses_the_whole_margin(self):
        self.assertEqual(perp.trade(100, 150, 80, 1, 5, self.free), (-1.0, True))
        self.assertFalse(perp.trade(100, 101, 81, 1, 5, self.free)[1])

    def test_funding_is_paid_each_full_eight_hours(self):
        terms = perp.PerpTerms(fee=0, slip=0, funding=0.001)
        self.assertEqual(perp.trade(100, 100, 100, 7, 2, terms)[0], 0)
        self.assertAlmostEqual(perp.trade(100, 100, 100, 24, 2, terms)[0], -0.006)


class Isolation(unittest.TestCase):
    def test_bot_never_imports_the_simulators_and_they_reach_nothing(self):
        for name in glob.glob("astra_*.py") + ["main.py"]:
            with open(name, encoding="utf-8") as fh:
                text = fh.read()
            self.assertNotIn("sim_margin", text, name)
            self.assertNotIn("sim_perp", text, name)
        for name in ("sim_margin.py", "sim_perp.py"):
            with open(name, encoding="utf-8") as fh:
                text = fh.read()
            for forbidden in ("astra_", "urllib", "requests", "api_key", "socket"):
                self.assertNotIn(forbidden, text, name)


if __name__ == "__main__":
    unittest.main()
