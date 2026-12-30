"""Step 6 corrections. Each test class covers one approved recommendation. SIMULATED data only."""
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

import astra_ml as ml
import astra_monitor as mon
from astra_strategies import Signal
from test_astra import make_bot, send
from test_ml import AT, DAY, FULL

H = 3_600_000
CUT = mon.FORWARD_START


def shipped():
    with open(ml.MODEL_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def when(ms):
    return "datetime(%d,'unixepoch')" % (ms // 1000)


def prediction(conn, dataset, ref, version, signal, made, keep=1):
    conn.execute("INSERT INTO ml_predictions(dataset,ref_id,model_version,signal_time,probability,would_keep,features_json,created_at)"
                 " VALUES(?,?,?,?,0.5,?,'{}',%s)" % when(made), (dataset, ref, version, signal, keep))


def research(conn, ref, signal, r=1.0):
    conn.execute("INSERT INTO research_signals(id,strategy,version,symbol,timeframe,signal_time,ref_price,entry,stop,portfolio_ok,"
                 "level,peak,last_bar,status,r) VALUES(?,'squeeze','s5-1','ETH/USDT','4h',?,100,100,95,1,95,100,0,'closed',?)",
                 (ref, signal, r))


class R1Presentation(unittest.TestCase):
    def test_score_is_called_uncalibrated_and_failure_is_disclosed(self):
        bot, api, conn, br, _ = make_bot()
        send(bot, "/ml")
        self.assertIn("uncalibrated score", api.sent[-1])
        self.assertIn("Calibration FAILED", api.sent[-1])
        self.assertNotIn("Probability", api.sent[-1])


class R2Eligibility(unittest.TestCase):
    def count(self, trained_to, signal, made):
        bot, api, conn, br, _ = make_bot()
        models = shipped()
        models["candidates"]["trained_to"] = trained_to
        research(conn, 1, signal)
        prediction(conn, "candidates", 1, models["candidates"]["version"], signal, made)
        text = ml.report(conn, CUT, models)
        return "1 closed" in text

    def test_in_sample_and_backfilled_predictions_do_not_count(self):
        self.assertFalse(self.count("2027-01-31", CUT + 5 * DAY, CUT + 5 * DAY))     # model trained past the signal
        self.assertFalse(self.count("2026-12-25", CUT - DAY, CUT + DAY))             # signal older than the start
        self.assertTrue(self.count("2026-12-25", CUT + DAY, CUT + DAY + H))


class R3Monitoring(unittest.TestCase):
    def setUp(self):
        self.bot, self.api, self.conn, br, _ = make_bot()
        self.m = self.bot.research = mon.Monitor(client=mock.Mock(), background=False)
        self.m.clock = lambda: self.now
        self.now = 1_000_000.0
        self.m.last = 10 ** 12                                  # no real fetching in this test

    def messages(self, word):
        return sum(word in t for t in self.api.sent)

    def good(self):
        self.m.ready = ({"BTC/USDT": FULL["BTC/USDT"]}, [], int(self.now * 1000))
        self.m.step(self.bot)

    def test_failure_alerts_once_then_recovery_once(self):
        with mock.patch.object(mon.Monitor, "process", side_effect=ValueError("boom")):
            for _ in range(3):
                self.m.ready = ({"BTC/USDT": FULL["BTC/USDT"]}, [], 0)
                try:
                    self.m.step(self.bot)
                except ValueError:
                    pass
        self.assertEqual(self.messages("MONITOR FAILED"), 1)
        self.good()
        self.good()
        self.assertEqual(self.messages("MONITOR RECOVERED"), 1)

    def test_stall_alerts_once(self):
        self.good()
        self.now += 3 * 3600
        self.m.step(self.bot)
        self.m.step(self.bot)
        self.assertEqual(self.messages("MONITOR STALLED"), 1)


class R4Ledger(unittest.TestCase):
    def test_every_eligible_signal_is_scored_or_explained(self):
        bot, api, conn, br, _ = make_bot()
        research(conn, 1, AT)
        conn.execute("INSERT INTO research_signals(id,strategy,version,symbol,timeframe,signal_time,ref_price,entry,stop,"
                     "portfolio_ok,level,peak,last_bar) VALUES(2,'squeeze','s5-1','DOGE/USDT','4h',?,100,100,95,1,95,100,0)", (AT,))
        ml.score_new(conn, FULL, "simulation", AT + H)
        rows = {r["ref_id"]: r for r in conn.execute("SELECT * FROM ml_signal_log WHERE dataset='candidates'")}
        self.assertEqual((rows[1]["status"], rows[2]["status"]), ("scored", "unscored"))
        self.assertTrue(rows[2]["reason"])
        self.assertIsNotNone(rows[1]["delay_ms"])


class R5Integrity(unittest.TestCase):
    def path(self, content):
        path = os.path.join(tempfile.mkdtemp(), "m.json")
        with open(path, "w") as fh:
            fh.write(content)
        return path

    def test_changed_corrupt_and_missing_models_are_refused_and_named(self):
        bad = shipped()
        bad["candidates"]["coef"][0] += 5
        loaded = ml.load_models(self.path(json.dumps(bad)))
        self.assertNotIn("candidates", loaded)
        self.assertIn("live", loaded)
        bot, api, conn, br, _ = make_bot()
        for path, word in ((self.path(json.dumps(bad)), "mismatch"), (self.path("{"), "corrupt"), ("/none.json", "missing")):
            with mock.patch.object(ml, "MODEL_FILE", path):
                self.assertIn(word, ml.report(conn, CUT))


class R6WholePositions(unittest.TestCase):
    def test_partial_sales_are_part_of_the_result(self):
        bot, api, conn, br, _ = make_bot()
        models = shipped()
        sql = ("INSERT INTO trades(id,symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,status,"
               "r_multiple,pnl,parent_id) VALUES(?,'ETH/USDT','exchange_demo','1','buy',1,100,95,110,'closed',?,?,?)")
        conn.execute(sql, (1, -1.0, -5.0, None))                # last part lost 1R
        conn.execute(sql, (2, 3.0, 15.0, 1))                    # earlier partial sale made 3R
        prediction(conn, "live", 1, models["live"]["version"], CUT + DAY, CUT + DAY)
        self.assertIn("would keep +1.00R (1)", ml.report(conn, CUT, models))


class R7FromTheBot(unittest.TestCase):
    def test_a_real_scan_with_buys_off_yields_a_paper_evaluation_and_no_order(self):
        import astra_bot
        import astra_brokers
        from test_entries_off import locked
        self.assertEqual(ml.ENTRIES_OFF, astra_brokers.ENTRIES_OFF)
        bot, api, conn, br, client = locked()
        strategies = astra_bot.STRATEGIES
        saved = dict(strategies)
        strategies.clear()
        strategies["breakout"] = lambda s, c1, c4, cfg: Signal(s, "1h", 99, c1[-1]["close"], c1[-1]["close"] * .95,
                                                              c1[-1]["close"] * 1.1, 2.0, "up", "r", True, "", "breakout")
        try:
            conn.execute("INSERT INTO runtime_state(key,value) VALUES('ml_shadow_since','1')")
            bot.scan("BTC/USDT")
        finally:
            strategies.clear()
            strategies.update(saved)
        row = conn.execute("SELECT id, CAST(strftime('%s',created_at) AS INTEGER)*1000 AS at FROM signals WHERE reject_reason=?",
                           (ml.ENTRIES_OFF,)).fetchone()
        ml.shadow_step(conn, FULL, row["at"] + 60_000, clock=lambda: row["at"] / 1000 + 60)
        logged = conn.execute("SELECT status, reason FROM ml_signal_log WHERE dataset='live_shadow' AND ref_id=?",
                              (row["id"],)).fetchone()
        self.assertIsNotNone(logged)                          # picked up and either scored or explained
        self.assertTrue(logged["status"] == "scored" or logged["reason"])
        self.assertEqual((client.orders, conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]), ([], 0))


class R7Shadow(unittest.TestCase):
    def signal(self, conn, at, reason="strategy entries are switched off (unvalidated strategies)", sid=1):
        conn.execute("INSERT INTO signals(id,created_at,symbol,timeframe,strategy_version,strategy,score,entry,stop_loss,"
                     "take_profit,status,reject_reason) VALUES(?,%s,'ETH/USDT','1h','1','breakout',90,100,95,110,'rejected',?)"
                     % when(at), (sid, reason))

    def test_new_recorded_signal_is_scored_before_its_outcome_and_followed(self):
        bot, api, conn, br, _ = make_bot()
        ml.shadow_step(conn, FULL, AT, ml.load_models(), clock=lambda: AT / 1000)          # sets the start mark
        self.signal(conn, AT + H)
        self.signal(conn, AT - 10 * DAY, sid=2)                                            # historical
        self.signal(conn, AT + H, "score too low", sid=3)                                  # not eligible
        ml.shadow_step(conn, FULL, AT + H + 600_000, ml.load_models(), clock=lambda: (AT + H + 600_000) / 1000)
        rows = conn.execute("SELECT * FROM ml_shadow").fetchall()
        self.assertEqual([r["signal_id"] for r in rows], [1])
        self.assertGreater(rows[0]["model_version"], "")
        ml.shadow_step(conn, FULL, AT + 9 * DAY, ml.load_models(), clock=lambda: (AT + 9 * DAY) / 1000)
        row = conn.execute("SELECT * FROM ml_shadow").fetchone()
        self.assertGreater(row["entry_time"], row["scored_at"])
        self.assertIn(row["status"], ("open", "closed"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)

    def test_a_late_signal_is_never_scored_as_forward(self):
        bot, api, conn, br, _ = make_bot()
        ml.shadow_step(conn, FULL, AT, ml.load_models(), clock=lambda: AT / 1000)
        self.signal(conn, AT + H)
        ml.shadow_step(conn, FULL, AT + 2 * DAY, ml.load_models(), clock=lambda: (AT + 2 * DAY) / 1000)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ml_shadow").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT status FROM ml_signal_log WHERE dataset='live_shadow'").fetchone()[0], "unscored")

    def test_the_first_reason_is_kept_when_a_signal_becomes_too_late(self):
        bot, api, conn, br, _ = make_bot()
        ml.shadow_step(conn, {}, AT, ml.load_models(), clock=lambda: AT / 1000)
        self.signal(conn, AT + H)
        for hours in (2, 9):
            ml.shadow_step(conn, {}, AT + hours * H, ml.load_models(), clock=lambda: (AT + hours * H) / 1000)
        reason = conn.execute("SELECT reason FROM ml_signal_log WHERE dataset='live_shadow'").fetchone()[0]
        self.assertIn("too late", reason)
        self.assertIn("no candle data", reason)


if __name__ == "__main__":
    unittest.main()
