"""Phase B step B7: the read functions later phases use. Stand-in data, no network."""
import json
import os
import sqlite3

import astra_dataset as ds
import astra_read as read
import astra_store as st
from test_dataset import END, Case, market

H = 3_600_000
START = END - 100 * H


class Reads(Case):
    def test_candles_for_a_complete_range(self):
        rows = read.candles(self.store(), "BTC/USDT", "1h", START, END)
        self.assertEqual((len(rows), rows[0]["event_time"], rows[-1]["event_time"]), (100, START, END - H))

    def test_a_gap_in_the_range_is_refused(self):
        root = self.store(absent={END // H - 50})
        with self.assertRaises(read.BadData):
            read.candles(root, "BTC/USDT", "1h", START, END)
        self.assertEqual(len(read.candles(root, "BTC/USDT", "1h", END - 40 * H, END)), 40)

    def test_disagreeing_sources_are_refused(self):
        root = self.store()
        st.rebuild(root)
        db = sqlite3.connect(os.path.join(root, st.DB))
        db.execute("INSERT INTO candles SELECT 'binance', market, symbol, interval, event_time, open, high, low, close*1.03, "
                   "volume, turnover, 'binance', method, received_time, available_time, available_assumed, schema_version, "
                   "code_version, raw_sha256 FROM candles WHERE event_time=?", (END - H,))
        db.commit()
        db.close()
        with self.assertRaises(read.BadData):
            read.candles(root, "BTC/USDT", "1h", START, END, db=os.path.join(root, st.DB))

    def test_damaged_raw_data_is_refused(self):
        root = self.store()
        path = next(os.path.join(d, f) for d, _, fs in os.walk(os.path.join(root, "raw")) for f in fs)
        open(path, "ab").write(b"x")
        with self.assertRaises(st.StoreError):
            read.candles(root, "BTC/USDT", "1h", START, END)

    def test_training_rows_never_use_a_label_from_after_the_split(self):
        path = ds.build(self.store(), ["BTC/USDT"], END + 5)
        rows = read.training_rows(path, before=START)
        self.assertTrue(rows)
        self.assertTrue(all(f["decision_time"] < START and y["label_time"] <= START for f, y in rows))

    def test_edited_dataset_is_refused(self):
        path = ds.build(self.store(), ["BTC/USDT"], END + 5)
        open(os.path.join(path, "labels.jsonl"), "a").write("{}\n")
        with self.assertRaises(read.BadData):
            read.training_rows(path, before=END)

    def test_latest_says_how_old_it_is(self):
        root = self.store()
        self.assertEqual(read.latest(root, "BTC/USDT", "1h", END + 5)["stale"], False)
        old = read.latest(root, "BTC/USDT", "1h", END + 10 * H)
        self.assertEqual((old["stale"], old["age_ms"]), (True, 10 * H))
        with self.assertRaises(read.BadData):
            read.latest(root, "ETH/USDT", "1h", END)

    def test_spreads_returns_only_the_asked_period(self):
        import astra_collect as col
        from test_collect import T, World
        root, world = self.store(), World()
        collector = col.Collector(root, ["BTC/USDT"], get=world.get, now_ms=lambda: world.now, alert=world.sent.append)
        for _ in range(3):
            collector.cycle()
            world.now += 60_000
        self.assertEqual([r["received_time"] for r in read.spreads(root, "BTC/USDT", T + 60_000, T + 120_000)], [T + 60_000])


del Case
if __name__ == "__main__":
    import unittest
    unittest.main()
