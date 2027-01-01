"""B1 revision: rejected candles survive backup and restore, and the history checksum sees every value. SIMULATED Telegram."""
import unittest

import astra_history as hist
import astra_manifest as manifest
from test_backup_restore import Telegram, live, restore

T = 1_700_000_000_000
BAD = (T, "download", "[10.0, 12.0, 9.0, 50.0, 5.0]", 1)


def history(path):
    return hist.connect_history(hist.history_path(path))


def reject(path, row=BAD):
    h = history(path)
    h.execute("INSERT INTO bars_rejected VALUES('BTC/USDT',?,?,?,?)", row)
    h.commit()
    h.close()


def kept(path):
    h = history(path)
    rows = [tuple(r) for r in h.execute("SELECT ts, origin, values_json, seen_at FROM bars_rejected ORDER BY ts")]
    h.close()
    return rows


class Checksum(unittest.TestCase):
    def changed_by(self, sql):
        _, path = live(bars=3)
        target = hist.history_path(path)
        before = manifest.history_signature(target)
        h = history(path)
        h.execute(sql)
        h.commit()
        h.close()
        return before != manifest.history_signature(target)

    def test_edits_that_cancel_in_a_total(self):
        self.assertTrue(self.changed_by("UPDATE bars SET close=close+CASE WHEN symbol='BTC/USDT' THEN .25 ELSE -.25 END"))

    def test_a_renamed_row(self):
        self.assertTrue(self.changed_by("UPDATE bars SET symbol='SOL/USDT' WHERE symbol='ETH/USDT'"))

    def test_same_rows_give_the_same_checksum(self):
        a, b = live(bars=3)[1], live(bars=3)[1]
        self.assertEqual(manifest.history_signature(hist.history_path(a)), manifest.history_signature(hist.history_path(b)))


class Rejected(unittest.TestCase):
    def backed_up(self, bars=3):
        conn, path = live(bars=bars)
        reject(path)
        api = Telegram()
        from astra_backup import BackupManager
        manager = BackupManager(api, 1, True)
        self.assertTrue(manager.backup(conn), manager.last_error)
        return api, conn, manager, path

    def test_restored_after_a_disk_wipe(self):
        api = self.backed_up()[0]
        _, note, path = restore(api)
        self.assertEqual(kept(path), [BAD], note)

    def test_restored_when_there_are_no_good_bars(self):
        api = self.backed_up(bars=0)[0]
        _, note, path = restore(api)
        self.assertEqual(kept(path), [BAD], note)

    def test_backupcheck_verifies_them(self):
        api = self.backed_up()[0]
        self.assertIn("1 rejected candles", manifest.check_latest(api, 1))
        for name, (label, data) in list(api.files.items()):
            if "rejected" in label:
                api.files[name] = (label, data[:-4])
        self.assertIn("RESULT: FAILED", manifest.check_latest(api, 1))

    def test_a_new_history_file_does_not_replace_the_backed_up_rows(self):
        api, conn, manager, path = self.backed_up()
        import os
        os.remove(hist.history_path(path))                  # lost, e.g. its restore failed
        later = (T + 3_600_000, "download", "[1.0, 2.0, 0.5, 9.0, 1.0]", 2)
        reject(path, later)
        self.assertTrue(manager.backup(conn), manager.last_error)
        _, note, restored = restore(api)
        self.assertEqual(kept(restored), [BAD, later], note)


if __name__ == "__main__":
    unittest.main()
