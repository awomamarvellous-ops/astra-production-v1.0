"""Stage 11: whole-project checks. Run: python -m unittest test_integration"""
import gzip
import os
import re
import tempfile
import unittest
from unittest import mock

import astra_backup
import astra_monitor as mon
from astra_backup import BackupManager
from astra_bot import HELP
from astra_config import load_settings
from astra_db import connect, set_state, get_state
from test_astra import FakeAPI, FakeDemoClient, make_bot, send
from test_regime import frames, END

RISK = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).risk
# these need the network or start long jobs; each has its own tests
SKIP = {"/screen", "/coin", "/data", "/backtest", "/portfolio", "/llm", "/kill", "/stop", "/resume"}


class EveryCommand(unittest.TestCase):
    def test_every_command_in_help_answers_in_demo_and_simulation(self):
        commands = sorted(set(re.findall(r"(?<![\w.])/[a-z]+", HELP)) - SKIP)
        self.assertGreater(len(commands), 30)
        for mode in ("demo", None):
            bot, api, conn, br, _ = make_bot("demo", client=FakeDemoClient()) if mode else make_bot()
            for cmd in commands:
                with self.subTest(mode=mode, command=cmd):
                    seen = len(api.sent)
                    send(bot, cmd)
                    text = " ".join(api.sent[seen:])
                    self.assertNotIn("Something went wrong", text)
                    self.assertNotIn("Unknown command", text)


class Upgrade(unittest.TestCase):
    OLD = ("CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER, symbol TEXT NOT NULL, "
           "environment TEXT NOT NULL, strategy_version TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, "
           "entry_price REAL NOT NULL, stop_loss REAL NOT NULL, take_profit REAL NOT NULL, opened_at TEXT NOT NULL DEFAULT "
           "(datetime('now')), exit_price REAL, closed_at TEXT, exit_reason TEXT, fees REAL NOT NULL DEFAULT 0, "
           "slippage REAL NOT NULL DEFAULT 0, pnl REAL, r_multiple REAL, status TEXT NOT NULL DEFAULT 'open')")

    def test_old_database_keeps_its_trades_and_gains_new_tables(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        import sqlite3
        old = sqlite3.connect(path)
        old.execute(self.OLD)
        old.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit) "
                    "VALUES('BTC/USDT','x','1','buy',1,100,95,110)")
        old.commit()
        old.close()
        for _ in range(2):                                # twice: upgrading again must be harmless
            conn = connect(path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 1)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
            for name in ("order_intents", "research_signals", "regime_history", "exit_shadow", "ml_predictions", "closed_positions"):
                self.assertIn(name, tables)
            conn.close()


class Store(FakeAPI):
    def __init__(self):
        super().__init__()
        self.files, self.pinned = {}, None

    def send_document(self, chat, name, data, caption=""):
        self.files[len(self.files) + 1] = (name, data)
        return {"message_id": len(self.files)}

    def call(self, method, http_timeout=15, **p):
        if method == "getChat":
            return {"pinned_message": {"document": {"file_id": self.pinned}}}
        if method == "pinChatMessage":
            self.pinned = p["message_id"]
        return {}

    def download_file(self, file_id):
        return self.files[file_id][1]


class Recovery(unittest.TestCase):
    def test_backup_and_restore_plain_and_compressed(self):
        for limit, ending in ((astra_backup.COMPRESS_ABOVE, ".db"), (10, ".gz")):
            api = Store()
            conn = connect(":memory:")
            set_state(conn, "marker", "kept")
            with mock.patch.object(astra_backup, "COMPRESS_ABOVE", limit):
                self.assertTrue(BackupManager(api, 1, True).backup(conn))
            name, data = api.files[1]
            self.assertTrue(name.endswith(ending))
            path = os.path.join(tempfile.mkdtemp(), "a.db")
            BackupManager(api, 1, True).restore_if_missing(path)
            self.assertEqual(get_state(connect(path), "marker"), "kept")

    def test_damaged_compressed_backup_starts_stopped(self):
        api = Store()
        api.files[1], api.pinned = ("x.db.gz", gzip.compress(b"abc" * 100)[:20]), 1
        manager = BackupManager(api, 1, True)
        manager.restore_if_missing(os.path.join(tempfile.mkdtemp(), "a.db"))
        self.assertTrue(manager.restore_failed)


class RecordGrowth(unittest.TestCase):
    def test_only_changes_and_the_newest_are_kept(self):
        conn = connect(":memory:")
        for step in range(40):
            now = END - (39 - step) * 4 * 3_600_000
            mon.Monitor(start=0, background=False).process(conn, frames(now), RISK, now)
        hourly = conn.execute("SELECT COUNT(*) FROM regime_history WHERE timeframe='1h'").fetchone()[0]
        self.assertEqual(hourly, 2)                      # one per coin
        stray = conn.execute("SELECT COUNT(*) FROM regime_history r WHERE timeframe='4h' AND record_json NOT LIKE "
                             "'%\"changed\": true%' AND bar_time < (SELECT MAX(bar_time) FROM regime_history x WHERE "
                             "x.scope=r.scope AND x.timeframe=r.timeframe)").fetchone()[0]
        self.assertEqual(stray, 0)


if __name__ == "__main__":
    unittest.main()
