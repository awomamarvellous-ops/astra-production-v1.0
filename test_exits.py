"""Stage 7: exit methods and the shadow record. Run: python -m unittest test_exits"""
import ast
import glob
import unittest

import astra_exits as ex
import astra_monitor as mon
from astra_strategies import Signal
from test_astra import FakeDemoClient, make_bot, send
from test_regime import series

H = 3_600_000


def bars(*rows):
    """(open, high, low, close) after 40 quiet bars at 100."""
    quiet = [(100, 100.2, 99.8, 100)] * 40
    return [{"time": i * H, "open": o, "high": h, "low": l, "close": c, "volume": 1} for i, (o, h, l, c) in enumerate(quiet + list(rows))]


def run(b, method, **kw):
    return ex.simulate(b, ex.indicators(b), 40, 100.0, 95.0, 115.0, method, **kw)


class Methods(unittest.TestCase):
    def test_break_even_turns_a_full_loss_into_about_nothing(self):
        b = bars((100, 106, 100, 105), (105, 105, 94, 94))
        self.assertLess(run(b, "fixed")["r"], -0.9)
        self.assertLess(abs(run(b, "break_even")["r"]), 0.05)

    def test_partial_books_half_at_one_r(self):
        b = bars((100, 106, 100, 105), (105, 105, 94, 94))
        out = run(b, "partial")
        self.assertTrue(out["half"])
        self.assertGreater(out["r"], run(b, "fixed")["r"] + 0.8)

    def test_trail_removes_the_target_and_never_lowers_the_stop(self):
        b = bars((100, 120, 100, 119), (119, 130, 118, 129), (129, 129, 100, 101))
        self.assertEqual(run(b, "fixed")["reason"], "target")
        self.assertGreater(run(b, "trail")["r"], run(b, "fixed")["r"])
        stops = [ex.simulate(b[:n], ex.indicators(b[:n]), 40, 100.0, 95.0, 115.0, "trail")["stop"] for n in range(41, 43)]
        self.assertEqual(stops, sorted(stops))

    def test_stop_comes_before_target_in_one_bar(self):
        self.assertEqual(run(bars((100, 120, 90, 100)), "fixed")["reason"], "stop")

    def test_reversal_and_time_exits_act_at_the_next_open(self):
        out = run(bars((100, 100.1, 98, 98.5), (97, 97.5, 96, 97)), "reversal")
        self.assertEqual((out["reason"], out["index"]), ("reversal", 41))
        flat = bars(*[(100, 100.2, 99.8, 100)] * 30)
        self.assertEqual(run(flat, "time")["reason"], "no progress")
        self.assertEqual(run(flat, "fixed")["status"], "open")

    def test_later_bars_do_not_change_a_finished_exit(self):
        b = series(600, "1h", 0.0, 0.02, 5)
        for method in ex.METHODS:
            full = ex.simulate(b, ex.indicators(b), 100, b[99]["close"], b[99]["close"] * 0.95, b[99]["close"] * 1.1, method)
            if full["status"] == "closed":
                cut = b[:full["index"] + 1]
                short = ex.simulate(cut, ex.indicators(cut), 100, b[99]["close"], b[99]["close"] * 0.95,
                                    b[99]["close"] * 1.1, method)
                self.assertEqual((short["index"], short["r"]), (full["index"], full["r"]), method)


class Commands(unittest.TestCase):
    def test_original_regime_command_is_untouched(self):
        bot, api, conn, br, _ = make_bot()
        for cmd in ("/regime", "/intelligence"):
            send(bot, cmd)
            self.assertIn("Market regime (from closed candles)", api.sent[-1])

    def test_no_method_or_command_is_defined_twice(self):
        for name in glob.glob("*.py"):
            tree = ast.parse(open(name, encoding="utf-8").read())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef)):
                    names = [x.name for x in node.body if isinstance(x, (ast.FunctionDef, ast.ClassDef))]
                    self.assertEqual(len(names), len(set(names)), name)
                if isinstance(node, ast.Dict):
                    keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                    self.assertEqual(len(keys), len(set(keys)), name)


class Shadow(unittest.TestCase):
    def test_records_without_touching_the_position(self):
        client = FakeDemoClient()
        bot, api, conn, br, _ = make_bot("demo", client=client)
        tid = br.open_position(Signal("BTC/USDT", "1h", 90, 100.0, 95.0, 110.0, 2.0, "up", "r", True, "", "breakout"), 1.0)
        conn.execute("UPDATE trades SET opened_at=datetime(144000, 'unixepoch') WHERE id=?", (tid,))
        before = tuple(conn.execute("SELECT * FROM trades").fetchone())
        sent = len(client.orders)
        data = {"BTC/USDT": {"1h": bars((100, 106, 100, 105), (105, 105, 94, 94))}}
        m = mon.Monitor(background=False)
        m.shadow_exits(conn, data, br.environment, 100 * H)
        m.shadow_exits(conn, data, br.environment, 100 * H)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM exit_shadow").fetchone()[0], len(ex.METHODS))
        self.assertEqual(tuple(conn.execute("SELECT * FROM trades").fetchone()), before)
        self.assertEqual(len(client.orders), sent)
        send(bot, "/exits")
        self.assertIn("unchanged", api.sent[-1])
        self.assertIn("every method has finished", api.sent[-1])


if __name__ == "__main__":
    unittest.main()
