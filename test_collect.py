"""Phase B step B4: forward collector. Stand-in Bybit, stand-in clock, no network."""
import glob
import json
import os
import shutil
import tempfile
import unittest

import astra_archive as ar
import astra_collect as col
import astra_store as st

T = 1_800_000_000_000 // 3_600_000 * 3_600_000          # the start of an hour


class World:
    def __init__(self):
        self.now, self.down, self.frozen, self.limited, self.trade, self.sent, self.crossed = T, False, False, False, 0, [], False

    def get(self, path, params):
        if self.down:
            raise st.Temporary("no network")
        if self.limited:
            return "h", json.dumps({"retCode": 10006, "retMsg": "limit"})
        if "orderbook" in path:
            ts = T if self.frozen else self.now
            bid = 101 if self.crossed else 99.99
            result = {"s": params["symbol"], "ts": ts, "b": [[str(bid), "2"], ["99.5", "3"], ["98", "10"]],
                      "a": [["100.01", "1"], ["100.4", "4"], ["103", "10"]]}
        else:
            ids = range(self.trade, self.trade + params["limit"])
            result = {"list": [{"execId": str(i), "time": str(self.now), "side": "Buy", "price": "100", "size": "1"}
                               for i in reversed(ids)]}
        return "h", json.dumps({"retCode": 0, "result": result})


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.w = folder.name, World()
        self.c = self.collector()

    def collector(self):
        return col.Collector(self.root, ["BTC/USDT"], get=self.w.get, now_ms=lambda: self.w.now, alert=self.w.sent.append)

    def run_minutes(self, n, new_trades=10, c=None):
        for _ in range(n):
            (c or self.c).cycle()
            self.w.now += 60_000
            self.w.trade += new_trades

    def day(self):
        return col.summary(self.root)[0]


class Collect(Case):
    def test_records_spread_and_depth_with_both_times(self):
        self.run_minutes(1)
        row = next(col.rows(self.root, "BTC/USDT"))
        self.assertEqual((row["bid"], row["ask"], row["event_time"], row["received_time"]), (99.99, 100.01, T, T))
        self.assertAlmostEqual(row["spread_bps"], 2.0, places=2)
        self.assertAlmostEqual(row["bid_depth_10bps"], 99.99 * 2)
        self.assertAlmostEqual(row["ask_depth_50bps"], 100.01 + 100.4 * 4)
        self.assertEqual(row["book_reaches_100bps"], True)

    def test_disconnect_is_counted_and_alerts_once_then_recovers(self):
        self.run_minutes(3)
        self.w.down = True
        self.run_minutes(8)
        self.w.down = False
        self.run_minutes(2)
        d = self.day()
        self.assertEqual((d["minutes_expected"], d["minutes_received"], d["minutes_missing"]), (13, 5, 8))
        self.assertEqual(len(self.w.sent), 2, self.w.sent)
        self.assertIn("ALERT", self.w.sent[0])
        self.assertIn("recovered", self.w.sent[1])

    def test_a_frozen_feed_counts_as_failure(self):
        self.w.frozen = True
        self.run_minutes(8)
        self.assertEqual(self.day()["minutes_received"], 2)       # up to 60 s old is accepted
        self.assertEqual(len(self.w.sent), 1)

    def test_rate_limit_and_crossed_book_are_not_data(self):
        self.w.limited = True
        self.run_minutes(1)
        self.w.limited, self.w.crossed = False, True
        self.run_minutes(1)
        self.assertEqual(list(col.rows(self.root, "BTC/USDT")), [])

    def test_restart_keeps_earlier_data_and_shows_the_gap(self):
        self.run_minutes(3)
        with open(glob.glob(self.root + "/live/*/*.jsonl")[0], "a") as fh:
            fh.write('{"half')
        self.w.now += 10 * 60_000
        self.run_minutes(2, c=self.collector())
        d = self.day()
        self.assertEqual((d["minutes_received"], d["minutes_missing"]), (5, 10))
        self.assertEqual(col.verify(self.root), [])

    def test_trades_lost_between_samples_are_counted(self):
        self.run_minutes(3, new_trades=10)
        self.assertEqual((self.day()["trade_samples_with_loss"], self.day()["trades"]), (0, 80))
        self.run_minutes(3, new_trades=500)
        self.assertEqual(self.day()["trade_samples_with_loss"], 2)

    def test_finished_hours_are_sealed_and_edits_detected(self):
        self.run_minutes(62)
        sealed = glob.glob(self.root + "/live/*/*.gz")
        self.assertEqual(len(sealed), 1)
        self.assertEqual(self.day()["minutes_received"], 62)
        self.assertEqual(col.verify(self.root), [])
        with open(sealed[0], "ab") as fh:
            fh.write(b"x")
        self.assertTrue(col.verify(self.root))

    def test_sealed_hours_are_backed_up_and_restored(self):
        self.run_minutes(62)
        dest, clean = self.root + "-b", self.root + "-r"
        for f in (dest, clean):
            self.addCleanup(shutil.rmtree, f, True)
        ar.backup(self.root, dest)
        ar.restore(dest, clean)
        self.assertEqual(col.verify(clean), [])
        self.assertEqual(len(list(col.rows(clean, "BTC/USDT"))), 60)       # the open hour is not in the backup yet


if __name__ == "__main__":
    unittest.main()
