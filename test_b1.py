"""Phase B step 1: four data defects found in the audit. Offline, with stand-in data."""
import os
import tempfile
import unittest

import astra_history as h
import astra_manifest as manifest
from astra_exchange import ExchangeError
from astra_market import MultiSourceClient
from astra_monitor import Monitor

H = h.H


class Client(MultiSourceClient):
    """Chosen timeframes fail on the named hosts; the 5-minute retry falls due between requests."""

    def __init__(self, down):
        super().__init__()
        self.down = down

    def _candles(self, name, tf):
        if (name, tf) in self.down:
            raise ExchangeError("down")
        return [{"time": 0, "from": name}]

    def _candles_bybit(self, host, symbol, tf, limit):
        return self._candles("bybit-alt" if "bytick" in host else "bybit", tf)

    def _candles_binance(self, host, symbol, tf, limit):
        return self._candles("binance", tf)

    def get_candles(self, symbol, tf="1h", limit=200):
        self.fell_back_at = 0.0          # the retry timer has run out before every request
        return super().get_candles(symbol, tf, limit)


def fetched(down):
    monitor = Monitor(client=Client(down), background=False)
    monitor._fetch(["BTC/USDT"])
    return monitor.ready[0], monitor.ready[1]


class Source(unittest.TestCase):
    def test_one_binance_frame_rejects_the_coin(self):
        for tf in ("1h", "4h", "1d"):
            data, failed = fetched({("bybit", tf), ("bybit-alt", tf)})
            self.assertEqual(data, {}, "a Binance %s frame was accepted" % tf)
            self.assertIn("not Bybit data", failed[0])

    def test_second_bybit_host_is_bybit(self):
        data, failed = fetched({("bybit", tf) for tf in ("1h", "4h", "1d")})
        self.assertEqual(failed, [])
        self.assertEqual(data["BTC/USDT"]["1h"][0]["from"], "bybit-alt")


class History(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "history.db")
        self.db = h.connect_history(self.path)
        self.addCleanup(self.db.close)

    def add(self, ts=0, o=10, hi=12, lo=9, c=11, v=5):
        self.db.execute("INSERT INTO bars VALUES('BTC/USDT',?,?,?,?,?,?)", (ts, o, hi, lo, c, v))
        self.db.commit()

    def test_open_high_or_low_edit_changes_the_signature(self):
        self.add()
        for column in ("open", "high", "low"):
            before = manifest.history_signature(self.path)
            self.db.execute("UPDATE bars SET %s=%s+0.5" % (column, column))
            self.db.commit()
            self.assertNotEqual(before, manifest.history_signature(self.path), column)

    def get(self, path, q):             # ten hours offered; hour 5 closes far above its high
        rows = [[str(i * H), "10", "12", "9", "50" if i == 5 else "11", "5"] for i in range(9, -1, -1)
                if q["start"] <= i * H <= q["end"]]
        return {"list": rows}

    def load(self):
        return h.load_symbol(self.db, "BTC/USDT", 1, get=self.get, now_ms=10 * H, sleep=lambda s: None)

    def rejected(self):
        return [tuple(r) for r in self.db.execute("SELECT ts, origin, values_json FROM bars_rejected ORDER BY ts")]

    def test_bad_download_is_kept_and_counted_once(self):
        self.assertEqual(self.load(), 9)
        self.load()                      # the gap is asked for again
        self.assertEqual(self.rejected(), [(5 * H, "download", "[10.0, 12.0, 9.0, 50.0, 5.0]")])
        self.assertEqual(h.rejected_counts(self.db), {"BTC/USDT": 1})

    def test_bad_stored_bar_is_kept_before_removal(self):
        self.add(ts=2 * H, c=99)
        self.load()
        self.assertIn((2 * H, "stored", "[10.0, 12.0, 9.0, 99.0, 5.0]"), self.rejected())
        self.assertEqual(self.db.execute("SELECT close FROM bars WHERE ts=?", (2 * H,)).fetchone()[0], 11)


if __name__ == "__main__":
    unittest.main()
