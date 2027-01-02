"""Phase B step B5: features, entry labels and dataset versions. Stand-in candles, no network."""
import json
import math
import os
import tempfile
import unittest

import astra_dataset as ds
import astra_store as st
from astra_features import compute_features

H = 3_600_000
END = 5200 * H          # a 4h boundary
HOURS, FOURS = 1300, 320


def price(hour):
    return 100 + 8 * math.sin(hour / 37) + 2 * math.sin(hour / 5)


def hourly(hour):
    o, c = price(hour), price(hour + 1)
    return [o, max(o, c) + 0.6, min(o, c) - 0.6, c, 10 + hour % 7]


def market(change_after=None, absent=(), override=None):
    """A stand-in Bybit. change_after: candles closing after that time get other prices."""
    def get(p):
        width = {"60": H, "240": 4 * H}[p["interval"]]
        rows = []
        for t in range(p["end"], p["start"] - 1, -width):
            parts = [hourly(h) for h in range(t // H, (t + width) // H)]
            bar = [parts[0][0], max(x[1] for x in parts), min(x[2] for x in parts), parts[-1][3], sum(x[4] for x in parts)]
            if override and width == H and t // H in override:
                bar = override[t // H]
            if change_after is not None and t + width > change_after:
                bar = [v * 1.5 for v in bar]
            if not (width == H and t // H in absent):
                rows.append([str(t)] + [repr(float(v)) for v in bar] + ["1"])
        return "api.bybit.com", json.dumps({"retCode": 0, "result": {"symbol": p["symbol"], "list": rows[:p["limit"]]}})
    return get


class Case(unittest.TestCase):
    def store(self, **kw):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for interval, n in (("1h", HOURS), ("4h", FOURS)):
            st.backfill(folder.name, "BTC/USDT", interval, n, get=market(**kw), now_ms=lambda: END + 5, sleep=lambda s: None)
        return folder.name

    def dataset(self, root=None, as_of=END + 5, **kw):
        path = ds.build(root or self.store(**kw), ["BTC/USDT"], as_of)
        def read(name):
            with open(os.path.join(path, name)) as fh:
                return [json.loads(line) for line in fh]
        with open(os.path.join(path, "manifest.json")) as fh:
            manifest = json.load(fh)
        return path, manifest, {r["decision_time"]: r for r in read("features.jsonl")}, \
            {r["decision_time"]: r for r in read("labels.jsonl")}


class Leakage(Case):
    def test_later_candles_cannot_change_earlier_features(self):
        cut = END - 150 * H
        a, b = self.dataset()[2], self.dataset(change_after=cut)[2]
        early = [t for t in a if t <= cut]
        self.assertGreater(len(early), 20)
        self.assertEqual([a[t] for t in early], [b[t] for t in early])
        self.assertNotEqual(a[max(a)], b[max(b)])

    def test_features_match_what_the_bot_computes(self):
        _, _, features, _ = self.dataset()
        t = max(features)

        def candles(width, n):
            out = []
            for start in range(t - n * width, t, width):
                parts = [hourly(h) for h in range(start // H, (start + width) // H)]
                out.append({"time": start, "open": parts[0][0], "high": max(x[1] for x in parts),
                            "low": min(x[2] for x in parts), "close": parts[-1][3], "volume": float(sum(x[4] for x in parts))})
            return out
        expected = compute_features(candles(H, 249), candles(4 * H, 249), None, is_btc=True)
        for name, value in expected.items():
            if isinstance(value, float):
                self.assertAlmostEqual(features[t][name], value, places=6, msg=name)
            else:
                self.assertEqual(features[t][name], value, name)

    def test_immature_labels_are_left_out(self):
        as_of = END - 100 * H
        _, manifest, features, labels = self.dataset(as_of=as_of)
        self.assertEqual(max(features), as_of)
        self.assertTrue(labels)
        self.assertTrue(all(r["label_time"] <= as_of for r in labels.values()))
        self.assertNotIn(as_of, labels)
        self.assertGreater(manifest["unlabelled"]["not_mature"], 0)

    def test_a_label_waits_for_the_candle_that_decides_it(self):
        labels = self.dataset()[3]
        for t, r in labels.items():
            self.assertEqual(r["label_time"], t + r["bars"] * H)


class Labels(Case):
    def flat(self, **over):
        override = {h: [100, 101, 99, 100, 5] for h in range(END // H - HOURS, END // H)}
        override.update(over.get("extra", {}))
        return self.dataset(override=override)[3]

    def test_a_flat_market_loses_the_costs(self):
        row = self.flat()[END - 60 * H]
        self.assertEqual((row["outcome"], row["bars"]), ("time", 48))
        self.assertLess(row["net_r"], 0)

    def test_a_gap_through_the_stop_is_filled_at_the_open(self):
        hour = END // H - 30
        row = self.flat(extra={hour: [80, 81, 79, 80, 5]})[(hour - 1) * H]
        self.assertEqual(row["outcome"], "stop")
        self.assertLess(row["net_r"], -3)

    def test_missing_candles_are_not_bridged(self):
        hole = END // H - 100
        _, manifest, features, labels = self.dataset(absent={hole})
        self.assertFalse([t for t in features if hole * H < t <= (hole + 249) * H])
        self.assertTrue(all(r["label_time"] <= hole * H for t, r in labels.items() if t <= hole * H))
        self.assertGreater(manifest["skipped"]["gap_or_short_history"], 0)


class Versions(Case):
    def test_same_inputs_give_the_same_dataset(self):
        root = self.store()
        first, manifest = self.dataset(root)[:2]
        self.assertEqual(self.dataset(root)[0], first)
        self.assertEqual(ds.verify(first), [])
        self.assertTrue(manifest["inputs"])
        self.assertEqual(manifest["dataset_id"], os.path.basename(first))
        self.assertNotEqual(self.dataset(root, as_of=END - H)[0], first)

    def test_newer_data_does_not_change_an_older_dataset(self):
        root, as_of = self.store(), END - 100 * H
        first = self.dataset(root, as_of=as_of)[0]
        st.backfill(root, "BTC/USDT", "1h", 10, get=market(), now_ms=lambda: END + 40 * H + 5, sleep=lambda s: None)
        self.assertEqual(self.dataset(root, as_of=as_of)[0], first)

    def test_an_edited_manifest_is_detected(self):
        path = self.dataset()[0]
        name = os.path.join(path, "manifest.json")
        with open(name) as fh:
            text = fh.read()
        with open(name, "w") as fh:
            fh.write(text.replace('"revised_candles_in_store": 0', '"revised_candles_in_store": 7'))
        self.assertTrue(ds.verify(path))

    def test_an_edited_dataset_is_detected(self):
        path = self.dataset()[0]
        with open(os.path.join(path, "labels.jsonl"), "a") as fh:
            fh.write("{}\n")
        self.assertTrue(ds.verify(path))


if __name__ == "__main__":
    unittest.main()
