"""Phase A step 5: backup and restore. SIMULATED Telegram. Run: python -m unittest -v test_backup_restore"""
import gzip
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import astra_backup
import astra_history as hist
from astra_backup import BackupManager, snapshot_bytes, valid_db_bytes
from astra_db import connect, set_state, get_state
from test_astra import FakeAPI


class Telegram(FakeAPI):
    def __init__(self):
        super().__init__()
        self.files, self.pinned, self.n, self.fail_upload = {}, None, 0, ""

    def send_document(self, chat, name, data, caption=""):
        if self.fail_upload and self.fail_upload in name:
            raise astra_backup.ExchangeError("upload failed")
        self.n += 1
        self.files["f%d" % self.n] = (name, bytes(data))
        return {"message_id": self.n, "document": {"file_id": "f%d" % self.n}}

    def call(self, method, http_timeout=15, **p):
        if method == "getChat":
            return {"pinned_message": {"message_id": self.pinned, "document": {"file_id": "f%d" % self.pinned}}} if self.pinned else {}
        if method == "pinChatMessage":
            self.pinned = p["message_id"]
        return {}

    def download_file(self, file_id):
        return self.files[file_id][1]

    def latest(self):
        data = self.files["f%d" % self.pinned][1]
        return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def live(bars=0):
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "astra.db")
    conn = connect(path)
    set_state(conn, "marker", "kept")
    conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit) "
                 "VALUES('BTC/USDT','exchange_demo','1','buy',1,100,95,110)")
    conn.commit()
    if bars:
        h = hist.connect_history(hist.history_path(path))
        h.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?)",
                      [(s, 1_700_000_000_000 + i * 86_400_000, 1, 2, .5, 1.5, 9) for s in ("BTC/USDT", "ETH/USDT") for i in range(bars)])
        h.commit()
        h.close()
    return conn, path


def fresh():
    return os.path.join(tempfile.mkdtemp(), "astra.db")


def restore(api, path=None):
    path = path or fresh()
    manager = BackupManager(api, 1, True)
    return manager, manager.restore_if_missing(path), path


def tamper(data, sql):
    path = fresh()
    with open(path, "wb") as fh:
        fh.write(data)
    c = sqlite3.connect(path)
    c.execute(sql)
    c.commit()
    c.close()
    with open(path, "rb") as fh:
        return fh.read()


def replace_latest(api, data):
    api.files["f%d" % api.pinned] = ("x.db", data)


class Defects(unittest.TestCase):
    """Each of these failed on v1.19.0."""

    def test_uncommitted_writes_are_not_in_the_snapshot(self):
        conn, _ = live()
        conn.execute("UPDATE runtime_state SET value='half-done' WHERE key='marker'")
        data = snapshot_bytes(conn)
        path = fresh()
        with open(path, "wb") as fh:
            fh.write(data)
        self.assertEqual(get_state(connect(path), "marker"), "kept")
        conn.rollback()

    def test_missing_table_is_refused(self):
        api = Telegram()
        conn, _ = live()
        BackupManager(api, 1, True).backup(conn)
        replace_latest(api, tamper(api.latest(), "DROP TABLE protection"))
        self.assertTrue(restore(api)[0].restore_failed)

    def test_missing_rows_are_refused(self):
        api = Telegram()
        conn, _ = live()
        BackupManager(api, 1, True).backup(conn)
        replace_latest(api, tamper(api.latest(), "DELETE FROM trades"))
        self.assertTrue(restore(api)[0].restore_failed)

    def test_history_survives_a_wiped_disk(self):
        api = Telegram()
        conn, _ = live(bars=50)
        BackupManager(api, 1, True).backup(conn)
        _, _, path = restore(api)
        self.assertEqual(len(hist.load_candles(hist.connect_history(hist.history_path(path)), "ETH/USDT")), 50)

    def test_leftover_wal_file_does_not_spoil_a_restore(self):
        api = Telegram()
        conn, _ = live()
        BackupManager(api, 1, True).backup(conn)
        other, old = live()
        set_state(other, "marker", "stale")                      # leaves old.db-wal behind
        path = fresh()
        with open(old + "-wal", "rb") as src, open(path + "-wal", "wb") as dst:
            dst.write(src.read())
        restore(api, path)
        self.assertEqual(get_state(connect(path), "marker"), "kept")

    def test_backup_too_big_to_restore_does_not_replace_the_good_one(self):
        api = Telegram()
        conn, _ = live()
        manager = BackupManager(api, 1, True)
        manager.backup(conn)
        good = api.pinned
        with mock.patch.object(astra_backup, "RESTORE_LIMIT", 100, create=True):
            self.assertFalse(manager.backup(conn))
        self.assertEqual(api.pinned, good)


class Acceptance(unittest.TestCase):
    def test_round_trip_plain_and_compressed_is_verified_and_usable(self):
        for limit in (astra_backup.COMPRESS_ABOVE, 10):
            api = Telegram()
            conn, _ = live(bars=30)
            with mock.patch.object(astra_backup, "COMPRESS_ABOVE", limit):
                self.assertTrue(BackupManager(api, 1, True).backup(conn))
            manager, note, path = restore(api)
            self.assertIn("(verified)", note)
            db = connect(path)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 1)
            db.execute("INSERT INTO handled_commands VALUES('x', 1)")

    def test_committed_data_still_in_the_wal_file_is_included(self):
        api = Telegram()
        conn, path = live()
        conn.execute("PRAGMA wal_autocheckpoint=0")
        set_state(conn, "late", "only-in-wal")
        self.assertGreater(os.path.getsize(path + "-wal"), 0)
        BackupManager(api, 1, True).backup(conn)
        self.assertEqual(get_state(connect(restore(api)[2]), "late"), "only-in-wal")

    def test_truncated_garbage_and_changed_schema_start_stopped(self):
        api = Telegram()
        conn, _ = live()
        BackupManager(api, 1, True).backup(conn)
        good = api.latest()
        for bad in (good[: len(good) // 2], b"not a database", gzip.compress(good)[:40],
                    tamper(good, "ALTER TABLE trades ADD COLUMN surprise TEXT")):
            replace_latest(api, bad)
            manager, note, path = restore(api)
            self.assertTrue(manager.restore_failed, note)
            self.assertFalse(os.path.exists(path))

    def test_older_version_backup_still_restores_but_is_not_called_verified(self):
        api = Telegram()
        conn, _ = live()
        BackupManager(api, 1, True).backup(conn)
        replace_latest(api, tamper(api.latest(), "DROP TABLE backup_manifest"))
        manager, note, _ = restore(api)
        self.assertFalse(manager.restore_failed)
        self.assertIn("not verifiable", note)
        self.assertIn("CANNOT VERIFY", astra_backup.manifest.check_latest(api, 1))

    def test_history_parts_upload_only_when_changed(self):
        api = Telegram()
        conn, path = live(bars=800)                        # spans several years
        manager = BackupManager(api, 1, True)
        manager.backup(conn)
        parts = [n for n, _ in api.files.values() if "history" in n]
        self.assertGreater(len(parts), 1)
        manager.backup(conn)
        self.assertEqual(len([n for n, _ in api.files.values() if "history" in n]), len(parts))
        h = hist.connect_history(hist.history_path(path))
        h.execute("INSERT INTO bars VALUES('BTC/USDT', ?, 1,2,.5,1.5,9)", (1_700_000_000_000 + 900 * 86_400_000,))
        h.commit()
        manager.backup(conn)
        self.assertEqual(len([n for n, _ in api.files.values() if "history" in n]), len(parts) + 1)

    def test_failed_history_upload_keeps_records_backup_and_says_so(self):
        api = Telegram()
        conn, _ = live(bars=20)
        api.fail_upload = "history"
        manager = BackupManager(api, 1, True)
        self.assertTrue(manager.backup(conn))
        self.assertIn("history not backed up", manager.last_error)

    def test_damaged_or_missing_history_part_is_reported_and_leaves_no_partial_file(self):
        api = Telegram()
        conn, _ = live(bars=800)
        BackupManager(api, 1, True).backup(conn)
        key = next(k for k, (n, _) in api.files.items() if "history" in n)
        api.files[key] = ("history", gzip.compress(b"[1]\n"))
        report = astra_backup.manifest.check_latest(api, 1)
        self.assertIn("damaged", report)
        self.assertIn("RESULT: FAILED", report)
        manager, note, path = restore(api)
        self.assertIn("history NOT restored", note)
        self.assertFalse(manager.restore_failed)
        self.assertFalse(os.path.exists(hist.history_path(path)))

    def test_backupcheck_passes_and_leaves_the_live_database_alone(self):
        api = Telegram()
        conn, path = live(bars=40)
        BackupManager(api, 1, True).backup(conn)
        before, files = conn.total_changes, sorted(os.listdir(os.path.dirname(path)))
        report = astra_backup.manifest.check_latest(api, 1)
        self.assertIn("RESULT: PASSED", report)
        self.assertIn("80 candles", report)
        self.assertEqual((conn.total_changes, sorted(os.listdir(os.path.dirname(path)))), (before, files))
        self.assertIsNone(get_state(conn, "backupcheck", None))

    def test_one_earlier_copy_is_kept(self):
        api = Telegram()
        deleted = []
        real = api.call
        api.call = lambda m, **p: deleted.append(p["message_id"]) if m == "deleteMessage" else real(m, **p)
        conn, _ = live()
        manager = BackupManager(api, 1, True)
        for _ in range(3):
            manager.backup(conn)
        self.assertEqual(deleted, [1])


if __name__ == "__main__":
    unittest.main()
