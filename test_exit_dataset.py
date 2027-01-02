"""Phase B step B5, second part: position-state rows and exit labels. Stand-in trades and candles."""
import json
import os
import shutil

import astra_archive as ar
import astra_dataset as ds
import astra_db
import astra_exit_dataset as ex
from test_dataset import END, Case, price

H = 3_600_000
OPEN = END // H - 60                 # position opened half way through this hour
CUT = (OPEN + 20) * H                # a decision time in the middle of the position


def stamp(ms):
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ms / 1000))


class Exits(Case):
    def setUp(self):
        self.root = self.store()
        self.db = os.path.join(self.root, "astra.db")
        conn = astra_db.connect(self.db)
        conn.close()
        self.entry = price(OPEN)
        self.trade(1, None, 1.0, self.entry + 3, (OPEN + 40) * H + 60_000)

    def trade(self, id_, parent, qty, exit_price, closed, opened=None, status="closed"):
        conn = astra_db.connect(self.db)
        conn.execute("INSERT OR REPLACE INTO trades(id, parent_id, symbol, environment, strategy_version, side, qty, entry_price,"
                     " stop_loss, take_profit, opened_at, exit_price, closed_at, status, pnl) "
                     "VALUES(?,?, 'BTC/USDT', 'demo', 'v', 'BUY', ?,?,?,?,?,?,?,?,?)",
                     (id_, parent, qty, self.entry, self.entry - 5, self.entry + 10,
                      stamp(opened or OPEN * H + H // 2), exit_price, closed and stamp(closed), status, 0.0))
        conn.commit()
        conn.close()

    def build(self, as_of=END + 5, root=None):
        path = ex.build(root or self.root, self.db, as_of)
        out = []
        for name in ("features.jsonl", "labels.jsonl"):
            with open(os.path.join(path, name)) as fh:
                out.append({r["decision_time"]: r for r in map(json.loads, fh)})
        with open(os.path.join(path, "manifest.json")) as fh:
            return path, out[0], out[1], json.load(fh)

    def test_one_row_for_each_closed_hour_while_open(self):
        _, states, labels, _ = self.build()
        self.assertEqual(sorted(states), [h * H for h in range(OPEN + 1, OPEN + 41)])
        self.assertEqual(sorted(labels), sorted(states))
        row = states[CUT]
        self.assertAlmostEqual(row["unrealised_r"], (price(OPEN + 20) - self.entry) / 5, places=6)
        self.assertAlmostEqual(row["to_stop_r"] - row["unrealised_r"], 1.0, places=6)
        self.assertEqual((row["hours_held"], row["remaining"]), (19.5, 1.0))
        self.assertIn("rsi_1h", row)

    def test_a_state_does_not_know_the_future(self):
        before = self.build()[1]
        self.trade(1, None, 0.5, self.entry - 4, (OPEN + 30) * H + 60_000)      # other exit, other time, two legs
        self.trade(2, 1, 0.5, self.entry + 9, (OPEN + 50) * H + 60_000)
        after = self.build()[1]
        self.assertEqual({t: r for t, r in before.items() if t <= CUT}, {t: r for t, r in after.items() if t <= CUT})
        self.assertEqual(after[(OPEN + 35) * H]["remaining"], 0.5)

    def test_no_label_until_the_position_has_closed(self):
        _, states, labels, manifest = self.build(as_of=CUT)
        self.assertEqual((max(states), labels), (CUT, {}))
        self.assertEqual(manifest["skipped"]["not_closed_yet"], 1)

    def test_labels_compare_leaving_now_with_what_happened(self):
        row = self.build()[2][CUT]
        self.assertEqual(row["label_time"], (OPEN + 40) * H + 60_000)
        self.assertAlmostEqual(row["hold_minus_exit_r"], row["actual_r"] - row["exit_now_r"], places=6)
        self.assertGreaterEqual(row["future_mfe_r"], row["future_mae_r"] * -1)

    def test_unusable_trades_are_counted(self):
        self.entry, keep = 0.0, self.entry
        self.trade(3, None, 1.0, 1.0, (OPEN + 5) * H)
        self.entry = keep
        self.assertEqual(self.build()[3]["skipped"]["unusable_trade"], 1)

    def test_trade_database_is_not_changed_and_version_is_stable(self):
        raw = open(self.db, "rb").read()
        first = self.build()[0]
        self.assertEqual(self.build()[0], first)
        self.assertEqual(open(self.db, "rb").read(), raw)
        self.assertEqual(ds.verify(first), [])

    def test_exit_dataset_is_backed_up_and_restored(self):
        path = self.build()[0]
        dest, clean = self.root + "-b", self.root + "-r"
        for f in (dest, clean):
            self.addCleanup(shutil.rmtree, f, True)
        ar.backup(self.root, dest)
        ar.restore(dest, clean)
        self.assertEqual(ds.verify(os.path.join(clean, "datasets", os.path.basename(path))), [])


del Case
if __name__ == "__main__":
    import unittest
    unittest.main()
