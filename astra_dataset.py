"""Phase B step B5: versioned features and entry labels built from the B2 raw store. Trains and trades nothing.

    python astra_dataset.py FOLDER AS_OF_MS BTC/USDT ETH/USDT ...

A dataset is a folder named by its own checksum: features.jsonl, labels.jsonl (kept apart) and manifest.json.
Features use only candles closed by the decision time, in the same windows the bot uses. A label exists only once the
candle that decides it had closed by AS_OF. These are ENTRY labels; exit labels need position records and are not here."""
import hashlib
import json
import os
import platform
import sqlite3
import sys

import astra_quality as quality
import astra_store as st
from astra_backtest import FEE, SLIP, trade_r
from astra_config import VERSION
from astra_data import walk_barriers
from astra_features import compute_features

FEATURE_VERSION, LABEL_VERSION = "f1", "entry-1"
H = 3_600_000
WINDOW = 249                # closed candles the bot passes to compute_features, for 1h and for 4h
LABEL = {"stop_atr": 2.0, "rr": 2.0, "horizon_bars": 48, "fee": FEE, "slippage": SLIP}     # label settings, not a strategy


def _candles(db, symbol, interval, as_of):
    rows = db.execute("SELECT event_time, open, high, low, close, volume FROM candles WHERE exchange='bybit' AND symbol=? "
                      "AND interval=? AND available_time<=? ORDER BY event_time", (symbol, interval, as_of))
    return [dict(zip(("time", "open", "high", "low", "close", "volume"), r)) for r in rows]


def _window(candles, last, width):
    """The WINDOW candles ending at index `last`, or None if history is short or has a hole."""
    first = last - WINDOW + 1
    if first < 0 or candles[last]["time"] - candles[first]["time"] != (WINDOW - 1) * width:
        return None
    return candles[first:last + 1]


def _label(after, atr):
    """after: unbroken hourly candles following the decision. Bought at the next open; costs included."""
    if not after or not atr:
        return None
    entry = after[0]["open"] * (1 + LABEL["slippage"])
    stop = entry - LABEL["stop_atr"] * atr
    target = entry + LABEL["rr"] * (entry - stop)
    if stop <= 0:
        return None
    result = walk_barriers(after, entry, stop, target, LABEL["horizon_bars"], LABEL["rr"])
    if result is None:
        return None
    last = after[result["bars"] - 1]
    if result["outcome"] == "stop":
        price = min(stop, last["open"]) * (1 - LABEL["slippage"])       # a gap below the stop fills at the open
    elif result["outcome"] == "target":
        price = target
    else:
        price = last["close"] * (1 - LABEL["slippage"])
    return {"label_time": last["time"] + H, "outcome": result["outcome"], "bars": result["bars"],
            "net_r": trade_r(entry, stop, price, LABEL["fee"]), "mfe_r": result["mfe"], "mae_r": result["mae"]}


def _line(row):
    # 10 significant digits: Python 3.12 adds floats slightly differently from 3.11
    return json.dumps({k: float("%.10g" % v) if isinstance(v, float) else v for k, v in row.items()}, sort_keys=True) + "\n"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def build(root, symbols, as_of_ms):
    """Writes (or finds) the dataset for these coins up to as_of_ms and returns its folder."""
    symbols = sorted(set(symbols))
    cards = quality.scorecard(root, now_ms=as_of_ms)                             # also rebuilds data.db from raw
    database = os.path.join(root, st.DB)
    features, labels = [], []
    skipped, unlabelled = {"gap_or_short_history": 0}, {"not_mature": 0, "gap_in_horizon": 0}
    db = sqlite3.connect(database)
    try:
        btc = _candles(db, "BTC/USDT", "1h", as_of_ms)
        btc_at = {c["time"]: i for i, c in enumerate(btc)}
        for symbol in symbols:
            c1, c4 = _candles(db, symbol, "1h", as_of_ms), _candles(db, symbol, "4h", as_of_ms)
            if not c1 or not c4:
                raise st.StoreError("%s needs both 1h and 4h candles" % symbol)
            j = -1
            for i, candle in enumerate(c1):
                decided = candle["time"] + H
                while j + 1 < len(c4) and c4[j + 1]["time"] + 4 * H <= decided:
                    j += 1
                one = _window(c1, i, H)
                four = _window(c4, j, 4 * H) if j >= 0 else None
                if not one or not four or decided - (four[-1]["time"] + 4 * H) >= 4 * H:
                    skipped["gap_or_short_history"] += 1
                    continue
                other = None
                if symbol != "BTC/USDT" and candle["time"] in btc_at:
                    window = _window(btc, btc_at[candle["time"]], H)
                    other = [c["close"] for c in window] if window else None
                values = compute_features(one, four, other, is_btc=(symbol == "BTC/USDT"))
                key = {"symbol": symbol, "decision_time": decided}
                features.append(_line(dict(values, available_assumed=1, **key)))
                after = []
                for n, later in enumerate(c1[i + 1:i + 1 + LABEL["horizon_bars"]]):
                    if later["time"] != candle["time"] + (n + 1) * H:
                        break
                    after.append(later)
                label = _label(after, values["atr"])
                if label:
                    labels.append(_line(dict(label, **key)))
                else:
                    broken = i + 1 + len(after) < len(c1) and len(after) < LABEL["horizon_bars"]
                    unlabelled["gap_in_horizon" if broken else "not_mature"] += 1
        revised = db.execute("SELECT COUNT(*) FROM revisions WHERE old_raw != new_raw").fetchone()[0]
    finally:
        db.close()

    wanted = set(symbols) | {"BTC/USDT"}
    texts = {"features.jsonl": "".join(features), "labels.jsonl": "".join(labels)}
    # The id covers only what defines the content, so data downloaded later does not rename an old dataset
    identity = {
        "feature_version": FEATURE_VERSION, "label_version": LABEL_VERSION, "window": WINDOW, "label_settings": LABEL,
        "symbols": symbols, "as_of_ms": as_of_ms, "files": {name: _sha(text) for name, text in texts.items()}}
    manifest = dict(
        identity, dataset_id=_sha(json.dumps(identity, sort_keys=True))[:16], code_version=VERSION,
        features=len(features), labels=len(labels), skipped=skipped, unlabelled=unlabelled,
        python=platform.python_version(), ruleset=quality.RULESET, revised_candles_in_store=revised,
        quality_when_built=quality.lines(cards)[1:], data_checksum=st.checksum(database),
        inputs=sorted(e["sha256"] for e in st._entries(root)[0] if e["symbol"] in wanted))
    manifest["manifest_sha256"] = _sha(json.dumps(manifest, sort_keys=True))
    path = os.path.join(root, "datasets", manifest["dataset_id"])
    if os.path.exists(os.path.join(path, "manifest.json")):     # a version is written once
        problems = verify(path)
        if problems:
            raise st.StoreError("stored dataset is damaged: " + "; ".join(problems))
        return path
    os.makedirs(path, exist_ok=True)
    texts["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=1)
    for name, text in texts.items():                            # manifest last: without it the folder is unfinished
        with open(os.path.join(path, name), "w") as fh:
            fh.write(text)
    return path


def verify(path):
    """List of problems; empty means the dataset is as it was written."""
    try:
        with open(os.path.join(path, "manifest.json")) as fh:
            manifest = json.load(fh)
        problems = []
        for name, sha in manifest["files"].items():
            with open(os.path.join(path, name)) as fh:
                if _sha(fh.read()) != sha:
                    problems.append("%s changed" % name)
        body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
        if _sha(json.dumps(body, sort_keys=True)) != manifest["manifest_sha256"]:
            problems.append("manifest changed")
        return problems
    except (OSError, ValueError, KeyError) as exc:
        return ["unreadable: %s" % exc]


if __name__ == "__main__":
    print(build(sys.argv[1], sys.argv[3:], int(sys.argv[2])))
