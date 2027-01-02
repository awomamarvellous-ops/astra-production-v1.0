"""Phase B step B6: backup and restore of the raw store and datasets. Stand-in candles, no network."""
import json
import os
import zipfile

import astra_archive as ar
import astra_dataset as ds
import astra_store as st
from test_dataset import END, Case, market


class Backup(Case):
    def setUp(self):
        self.root = self.store()
        self.data = ds.build(self.root, ["BTC/USDT"], END + 5)
        self.dest, self.clean = self.root + "-backup", self.root + "-restored"
        for folder in (self.dest, self.clean):
            self.addCleanup(__import__("shutil").rmtree, folder, True)

    def parts(self):
        return sorted(f for f in os.listdir(self.dest) if f.endswith(".zip"))

    def test_restore_on_a_clean_folder_is_identical(self):
        ar.backup(self.root, self.dest)
        ar.restore(self.dest, self.clean)
        self.assertEqual(st.checksum(os.path.join(self.clean, st.DB)), st.rebuild(self.root))
        self.assertEqual(ds.verify(os.path.join(self.clean, "datasets", os.path.basename(self.data))), [])

    def test_second_backup_holds_only_what_is_new(self):
        ar.backup(self.root, self.dest)
        self.assertEqual(ar.backup(self.root, self.dest), [])
        st.backfill(self.root, "BTC/USDT", "1h", 5, get=market(), now_ms=lambda: END + 5 * 3_600_000 + 5, sleep=lambda s: None)
        new = ar.backup(self.root, self.dest)
        with zipfile.ZipFile(os.path.join(self.dest, new[0])) as z:
            self.assertEqual(len(z.namelist()), 2)          # one new reply and the manifest
        ar.restore(self.dest, self.clean)
        self.assertEqual(st.checksum(os.path.join(self.clean, st.DB)), st.rebuild(self.root))

    def test_large_backups_are_split_and_each_part_fits(self):
        ar.backup(self.root, self.dest, part_bytes=40_000)
        self.assertGreater(len(self.parts()), 1)
        self.assertTrue(all(os.path.getsize(os.path.join(self.dest, p)) <= 40_000 for p in self.parts()))
        ar.restore(self.dest, self.clean)

    def refused(self):
        with self.assertRaises(st.StoreError):
            ar.restore(self.dest, self.clean)
        self.assertFalse(os.path.exists(self.clean))         # nothing half restored

    def test_corrupt_part(self):
        ar.backup(self.root, self.dest)
        path = os.path.join(self.dest, self.parts()[0])
        data = bytearray(open(path, "rb").read())
        data[len(data) // 2] ^= 1
        open(path, "wb").write(bytes(data))
        self.refused()

    def test_missing_part(self):
        ar.backup(self.root, self.dest, part_bytes=40_000)
        os.remove(os.path.join(self.dest, self.parts()[0]))
        self.refused()

    def test_edited_or_missing_index(self):
        ar.backup(self.root, self.dest)
        path = os.path.join(self.dest, ar.INDEX)
        index = json.load(open(path))
        index["database"] = "0" * 64
        json.dump(index, open(path, "w"))
        self.refused()
        os.remove(path)
        self.refused()

    def test_existing_folder_is_never_overwritten(self):
        ar.backup(self.root, self.dest)
        with self.assertRaises(st.StoreError):
            ar.restore(self.dest, self.root)

    def test_damaged_source_is_not_backed_up(self):
        path = os.path.join(self.data, "labels.jsonl")
        open(path, "a").write("{}\n")
        with self.assertRaises(st.StoreError):
            ar.backup(self.root, self.dest)
        self.assertFalse(os.path.exists(os.path.join(self.dest, ar.INDEX)))


del Case
if __name__ == "__main__":
    import unittest
    unittest.main()
