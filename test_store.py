"""Phase B step B2: raw layer, provenance and resumable backfill. Stand-in Bybit replies, no network."""
import gzip
import json
import os
import sqlite3
import tempfile
import unittest

import astra_quality as q
import astra_store as st

H = 3_600_000
NOW = 2000 * H + 5          # hour 2000 is still forming; 1999 is the last closed one


class Bybit:
    def __init__(self, bad=(), absent=(), fail_at=None, errors=0):
        self.calls, self.bad, self.absent, self.fail_at, self.errors, self.close = [], set(bad), set(absent), fail_at, errors, "11"

    def __call__(self, params):
        if self.errors:
            self.errors -= 1
            raise st.Temporary("rate limit")
        if self.fail_at == len(self.calls):
            raise KeyboardInterrupt
        self.calls.append((params["start"], params["end"]))
        rows = [[str(t), "10", "12", "9", "50" if t // H in self.bad else self.close, "5", "55"]
                for t in range(params["end"], params["start"] - 1, -H) if t // H not in self.absent][:params["limit"]]
        body = {"retCode": 0, "result": {"category": "spot", "symbol": params["symbol"], "list": rows}}
        return "api.bybit.com", json.dumps(body)


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.clock = NOW

    def fill(self, api, hours=1500, root=None, **kw):
        self.clock += 1
        return st.backfill(root or self.root, "BTC/USDT", "1h", hours, get=api, now_ms=lambda: self.clock,
                           sleep=lambda s: None, **kw)

    def build(self, root=None):
        return st.rebuild(root or self.root)

    def rows(self, sql):
        c = sqlite3.connect(os.path.join(self.root, st.DB))
        try:
            return c.execute(sql).fetchall()
        finally:
            c.close()

    def raw_files(self):
        return sorted(os.path.join(d, f) for d, _, fs in os.walk(os.path.join(self.root, "raw")) for f in fs)


class Backfill(Case):
    def test_closed_candles_with_provenance(self):
        self.fill(Bybit())
        self.build()
        self.assertEqual(self.rows("SELECT COUNT(*), MIN(event_time), MAX(event_time) FROM candles"),
                         [(1500, 500 * H, 1999 * H)])
        row = self.rows("SELECT exchange, market, symbol, interval, source, method, turnover, received_time, "
                        "available_time, available_assumed, schema_version FROM candles ORDER BY event_time LIMIT 1")[0]
        self.assertEqual(row[:7], ("bybit", "spot", "BTC/USDT", "1h", "bybit", "backfill", 55.0))
        self.assertGreaterEqual(row[7], NOW)
        self.assertEqual(row[8:], (501 * H, 1, st.SCHEMA_VERSION))

    def test_second_run_asks_for_nothing(self):
        self.fill(Bybit())
        before, api = self.build(), Bybit()
        self.fill(api)
        self.assertEqual(api.calls, [])
        self.assertEqual(self.build(), before)

    def test_interrupted_run_resumes(self):
        with self.assertRaises(KeyboardInterrupt):
            self.fill(Bybit(fail_at=1))
        api = Bybit()
        self.fill(api)
        self.assertEqual(api.calls, [(1500 * H, 1999 * H)])
        self.build()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM candles"), [(1500,)])

    def test_temporary_errors_are_retried(self):
        self.fill(Bybit(errors=2), hours=10)
        self.build()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM candles"), [(10,)])

    def test_error_reply_is_not_marked_done(self):
        with self.assertRaises(st.StoreError):
            self.fill(lambda p: ("api.bybit.com", '{"retCode": 10001, "retMsg": "no"}'), hours=10)
        self.assertEqual(self.raw_files(), [])

    def test_missing_hours_are_counted_and_can_be_refilled(self):
        self.fill(Bybit(absent={1990, 1991}), hours=20)
        self.build()
        self.assertEqual(st.coverage(self.root)[0]["missing"], 2)
        api = Bybit()
        self.fill(api, hours=20, refill=True)
        self.assertEqual(api.calls, [(1990 * H, 1991 * H)])
        self.build()
        self.assertEqual(st.coverage(self.root)[0]["missing"], 0)

    def test_bad_rows_are_quarantined(self):
        self.fill(Bybit(bad={1995}), hours=10)
        self.build()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM candles"), [(9,)])
        self.assertEqual(self.rows("SELECT reason FROM quarantine"), [("impossible values",)])

    def test_a_correction_is_recorded_and_the_old_reply_kept(self):
        api = Bybit()
        self.fill(api, hours=3)
        api.close = "11.5"
        self.fill(api, hours=3, refetch=True)
        self.build()
        self.assertEqual(self.rows("SELECT DISTINCT close FROM candles"), [(11.5,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM revisions"), [(3,)])
        self.assertEqual(len(self.raw_files()), 2)


class BrokenRows(Case):
    def get(self, broken):
        api = Bybit(absent={1995})

        def get(params):
            host, text = api(params)
            reply = json.loads(text)
            reply["result"]["list"].append(broken)
            return host, json.dumps(reply)
        return get, api

    def test_refill_survives_and_the_row_is_quarantined(self):
        for broken in (["junk"], [], None, {}):
            with self.subTest(row=broken), tempfile.TemporaryDirectory() as root:
                get, api = self.get(broken)
                self.fill(get, hours=10, root=root)
                self.fill(get, hours=10, root=root, refill=True)
                self.assertEqual(api.calls[-1], (1995 * H, 1995 * H))       # only the missing hour again
                st.rebuild(root)
                card = q.scorecard(root, now_ms=NOW + 10)[0]
                self.assertEqual((card["present"], card["rejected"]), (9, 1))


class Integrity(Case):
    def test_rebuild_gives_the_same_checksum(self):
        self.fill(Bybit(bad={1995}))
        first = self.build()
        os.remove(os.path.join(self.root, st.DB))
        self.assertEqual(self.build(), first)

    def test_edited_raw_file_stops_the_rebuild(self):
        self.fill(Bybit(), hours=10)
        self.build()
        path = self.raw_files()[0]
        with gzip.open(path) as fh:
            data = fh.read().replace(b'11', b'12', 1)
        with gzip.open(path, "wb") as fh:
            fh.write(data)
        self.assertTrue(st.verify(self.root))
        with self.assertRaises(st.StoreError):
            self.build()

    def test_removed_manifest_line_is_detected(self):
        self.fill(Bybit())
        path = os.path.join(self.root, st.MANIFEST)
        lines = open(path).readlines()
        open(path, "w").writelines(lines[1:])
        self.assertTrue(st.verify(self.root))

    def test_half_written_manifest_line_is_recovered(self):
        self.fill(Bybit(), hours=10)
        with open(os.path.join(self.root, st.MANIFEST), "a") as fh:
            fh.write('{"path": "raw/')
        self.fill(Bybit(), hours=12)
        self.assertEqual(st.verify(self.root), [])


if __name__ == "__main__":
    unittest.main()
