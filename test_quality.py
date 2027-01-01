"""Phase B step B3: quality checks and scorecard. Stand-in Bybit replies, no network."""
import json
import os
import sqlite3
import unittest

import astra_quality as q
import astra_store as st
from test_store import NOW, H, Bybit, Case

FRESH = NOW + 10


def edited(change):
    """A stand-in whose reply rows are altered by change(rows)."""
    api = Bybit()

    def get(params):
        host, text = api(params)
        reply = json.loads(text)
        reply["result"]["list"] = change(reply["result"]["list"])
        return host, json.dumps(reply)
    return get


class Quality(Case):
    def card(self, get, hours=100, now=FRESH):
        self.fill(get, hours=hours)
        self.build()
        return q.scorecard(self.root, now_ms=now)

    def one(self, *a, **kw):
        cards = self.card(*a, **kw)
        self.assertEqual(len(cards), 1, cards)
        return cards[0]

    def test_clean_data_is_ok(self):
        c = self.one(Bybit())
        self.assertEqual((c["source"], c["symbol"], c["month"], c["expected"], c["present"], c["status"], c["reasons"]),
                         ("bybit", "BTC/USDT", "1970-03", 100, 100, "OK", []))

    def test_gap(self):
        c = self.one(Bybit(absent={1950}), hours=200)
        self.assertEqual((c["present"], c["status"], c["reasons"]), (199, "WARNING", ["GAP"]))

    def test_large_gap_at_the_end_is_bad(self):
        c = self.one(Bybit(absent=set(range(1990, 2000))))
        self.assertEqual(c["status"], "BAD")
        self.assertIn("GAP", c["reasons"])

    def test_nothing_received_is_bad(self):
        c = self.one(Bybit(absent=set(range(1900, 2000))))
        self.assertEqual((c["present"], c["status"]), (0, "BAD"))

    def test_months_are_scored_separately(self):
        cards = self.card(Bybit(absent={1000}), hours=1500)
        self.assertEqual([(c["month"], c["status"]) for c in cards],
                         [("1970-01", "OK"), ("1970-02", "WARNING"), ("1970-03", "OK")])

    def test_disorder_and_duplicates(self):
        c = self.one(edited(lambda rows: [rows[1], rows[0]] + rows[2:] + rows[-1:]))
        self.assertEqual(c["reasons"], ["DISORDER", "DUPLICATE"])

    def test_stale(self):
        c = self.one(Bybit(), now=NOW + 5 * H)
        self.assertEqual((c["status"], c["reasons"]), ("BAD", ["STALE"]))

    def test_impossible_price(self):
        c = self.one(Bybit(bad={1995}), hours=200)
        self.assertEqual((c["rejected"], c["reasons"]), (1, ["GAP", "REJECTED"]))

    def test_sudden_jump_is_flagged_not_removed(self):
        def spike(rows):
            rows[5][2], rows[5][4] = "40", "30"
            return rows
        c = self.one(edited(spike))
        self.assertEqual((c["present"], c["status"], c["reasons"]), (100, "OK", ["JUMP"]))      # a note, not a defect

    def test_source_disagreement(self):
        self.card(Bybit())
        db = sqlite3.connect(os.path.join(self.root, st.DB))
        db.execute("INSERT INTO candles SELECT 'binance', market, symbol, interval, event_time, open, high, low, close*1.03, "
                   "volume, turnover, 'binance', method, received_time, available_time, available_assumed, schema_version, "
                   "code_version, raw_sha256 FROM candles WHERE event_time=?", (1999 * H,))
        db.commit()
        db.close()
        card = [c for c in q.scorecard(self.root, now_ms=FRESH, db=os.path.join(self.root, st.DB)) if c["source"] == "bybit"][0]
        self.assertEqual(card["reasons"], ["DISAGREES"])

    def test_damaged_raw_data_stops_the_scorecard(self):
        self.card(Bybit())
        os.remove(self.raw_files()[0])
        with self.assertRaises(st.StoreError):
            q.scorecard(self.root, now_ms=FRESH)

    def test_absent_before_the_first_candle_is_unknown_not_a_confirmed_gap(self):
        cards = self.card(Bybit(absent=set(range(500, 1000))), hours=1500)      # listed part way through February
        self.assertEqual([(c["status"], c["missing"], c["before_first"]) for c in cards],
                         [("UNKNOWN", 0, 244), ("UNKNOWN", 0, 256), ("OK", 0, 0)])
        self.assertEqual(cards[1]["reasons"], ["BEFORE_FIRST"])

    def test_evidence_fields(self):
        c = self.one(Bybit(absent={1950}), hours=200)
        self.assertEqual((c["expected"], c["present"], c["missing"], c["rejected"], c["revised"], c["coverage_pct"],
                          c["assessed_at"], c["ruleset"]), (200, 199, 1, 0, 0, 99.5, FRESH, q.RULESET))

    def test_data_newer_than_the_database_is_not_a_gap(self):
        self.fill(Bybit(), hours=100)
        self.build()
        self.clock = NOW + H
        self.fill(Bybit(), hours=101)
        c = q.scorecard(self.root, now_ms=NOW + H + 10)[0]
        self.assertEqual((c["present"], c["reasons"]), (101, []))

    def test_same_bad_candle_in_two_replies_counts_once(self):
        self.fill(Bybit(bad={1995}), hours=100)
        self.fill(Bybit(bad={1995}), hours=100, refetch=True)
        self.assertEqual(q.scorecard(self.root, now_ms=FRESH)[0]["rejected"], 1)

    def test_unreadable_row_is_counted(self):
        c = self.one(edited(lambda rows: rows + [["junk"]]))
        self.assertEqual((c["rejected"], c["reasons"]), (1, ["REJECTED"]))

    def test_conflicting_duplicate_in_one_reply_is_not_a_revision(self):
        c = self.one(edited(lambda rows: rows + [rows[0][:4] + ["11.5"] + rows[0][5:]]))
        self.assertEqual(c["revised"], 0)
        self.assertNotIn("REVISED", c["reasons"])
        self.assertIn("DUPLICATE", c["reasons"])

    def test_a_real_correction_is_counted(self):
        api = Bybit()
        self.fill(api, hours=3)
        api.close = "11.5"
        self.fill(api, hours=3, refetch=True)
        c = q.scorecard(self.root, now_ms=FRESH)[0]
        self.assertEqual((c["revised"], c["reasons"]), (3, ["REVISED"]))

    def test_hours_between_two_downloads_say_they_were_never_requested(self):
        self.fill(Bybit(), hours=10)
        self.clock = NOW + 100 * H
        self.fill(Bybit(), hours=10)
        c = q.scorecard(self.root, now_ms=NOW + 100 * H + 10)[0]
        self.assertEqual((c["missing"], c["reasons"]), (90, ["GAP", "NOT_REQUESTED"]))

    def test_same_data_and_time_give_the_same_scorecard(self):
        first = self.card(Bybit(absent={1950}, bad={1960}))
        os.remove(os.path.join(self.root, st.DB))
        self.assertEqual(q.scorecard(self.root, now_ms=FRESH), first)


del Case
if __name__ == "__main__":
    unittest.main()
