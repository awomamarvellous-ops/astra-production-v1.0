"""Phase B step B5: position-state rows and exit labels from real trade records. Opens the trade database read-only.

    python astra_exit_dataset.py FOLDER ASTRA_BACKUP.db AS_OF_MS

One row for each closed hourly candle while a position was open (features.jsonl), and separately, once the position has
closed, what leaving then would have given compared with what happened (labels.jsonl). Results are in R with modelled fees."""
import calendar
import json
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path

import astra_dataset as ds
import astra_store as st
from astra_backtest import FEE, SLIP, trade_r
from astra_config import VERSION
from astra_features import compute_features

STATE_VERSION, LABEL_VERSION = "s1", "exit-1"
H = 3_600_000


def _ms(text):
    return calendar.timegm(time.strptime(text[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")) * 1000


def _positions(trades_db):
    """Partial sells (parent_id set) are legs of the position they came from."""
    db = sqlite3.connect(Path(trades_db).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("SELECT id, parent_id, symbol, environment, qty, entry_price, stop_loss, take_profit, opened_at, "
                          "exit_price, closed_at, status FROM trades ORDER BY id").fetchall()
    finally:
        db.close()
    out = {}
    for r in rows:
        out.setdefault(r["parent_id"] or r["id"], []).append(dict(r))
    return out


def _read(legs, position, as_of):
    """(entry, stop, target, opened, quantity, [(closed, qty, exit price)], closed or None); raises if unusable."""
    main = next(r for r in legs if r["id"] == position)
    entry, stop, target = float(main["entry_price"]), float(main["stop_loss"]), float(main["take_profit"])
    opened, quantity = _ms(main["opened_at"]), sum(float(r["qty"]) for r in legs)
    if not (0 < stop < entry) or quantity <= 0:
        raise ValueError("no usable risk")
    sold = []
    for r in legs:
        if r["status"] == "closed" and r["closed_at"] and _ms(r["closed_at"]) <= as_of:
            if not r["exit_price"] or r["exit_price"] <= 0:
                raise ValueError("no exit price")
            sold.append((_ms(r["closed_at"]), float(r["qty"]), float(r["exit_price"])))
    closed = max(s[0] for s in sold) if len(sold) == len(legs) else None
    return entry, stop, target, opened, quantity, sold, closed


def build(root, trades_db, as_of_ms):
    """Writes (or finds) the exit dataset and returns its folder."""
    st.rebuild(root)
    database = os.path.join(root, st.DB)
    states, labels = [], []
    skipped = {"unusable_trade": 0, "not_closed_yet": 0, "no_candles": 0}
    db, candles = sqlite3.connect(database), {}

    def series(symbol, interval):
        if (symbol, interval) not in candles:
            rows = ds._candles(db, symbol, interval, as_of_ms)
            candles[symbol, interval] = rows, {c["time"]: i for i, c in enumerate(rows)}
        return candles[symbol, interval]

    try:
        for position, legs in sorted(_positions(trades_db).items()):
            try:
                entry, stop, target, opened, quantity, sold, closed = _read(legs, position, as_of_ms)
            except (ValueError, TypeError, KeyError, StopIteration):
                skipped["unusable_trade"] += 1
                continue
            symbol, environment = legs[0]["symbol"], legs[0]["environment"]
            c1, at1 = series(symbol, "1h")
            c4 = series(symbol, "4h")[0]
            end = closed if closed is not None else as_of_ms
            hours = [c for c in c1 if opened < c["time"] + H < end or (closed is None and c["time"] + H == end)]
            if not hours:
                skipped["no_candles"] += 1
                continue
            if closed is None:
                skipped["not_closed_yet"] += 1
            risk = entry - stop
            total = closed and sum(q * trade_r(entry, stop, p, FEE) for _, q, p in sold) / quantity
            for candle in hours:
                now, i = candle["time"] + H, at1[candle["time"]]
                whole = [c for c in c1[:i + 1] if c["time"] >= opened]          # the entry hour began before the buy
                key = {"position": position, "symbol": symbol, "environment": environment, "decision_time": now}
                row = dict(key, hours_held=(now - opened) / H, price=candle["close"],
                           unrealised_r=(candle["close"] - entry) / risk, to_stop_r=(candle["close"] - stop) / risk,
                           to_target_r=(target - candle["close"]) / risk,
                           mfe_r=max([0.0] + [(c["high"] - entry) / risk for c in whole]),
                           mae_r=max([0.0] + [(entry - c["low"]) / risk for c in whole]),
                           remaining=1 - sum(q for t, q, _ in sold if t <= now) / quantity, available_assumed=1)
                j = sum(1 for c in c4 if c["time"] + 4 * H <= now) - 1
                one, four = ds._window(c1, i, H), ds._window(c4, j, 4 * H) if j >= 0 else None
                if one and four and now - (four[-1]["time"] + 4 * H) < 4 * H:
                    btc, at = series("BTC/USDT", "1h")
                    window = ds._window(btc, at[candle["time"]], H) if symbol != "BTC/USDT" and candle["time"] in at else None
                    row.update(compute_features(one, four, window and [c["close"] for c in window],
                                                is_btc=(symbol == "BTC/USDT")) or {})
                states.append(ds._line(row))
                later = c1[i + 1] if i + 1 < len(c1) and c1[i + 1]["time"] == now else None
                if closed is None or later is None:
                    continue
                remaining = [(q, p) for t, q, p in sold if t > now]
                kept = sum(q for q, _ in remaining)
                actual = sum(q * trade_r(entry, stop, p, FEE) for q, p in remaining) / kept     # the part still held
                leave = trade_r(entry, stop, later["open"] * (1 - SLIP), FEE)
                future = [c for c in c1[i + 1:] if c["time"] + H <= closed]
                labels.append(ds._line(dict(
                    key, label_time=closed, actual_r=actual, exit_now_r=leave, hold_minus_exit_r=actual - leave,
                    position_r=total, future_mfe_r=max([0.0] + [(c["high"] - candle["close"]) / risk for c in future]),
                    future_mae_r=max([0.0] + [(candle["close"] - c["low"]) / risk for c in future]))))
    finally:
        db.close()

    texts = {"features.jsonl": "".join(states), "labels.jsonl": "".join(labels)}
    identity = {"feature_version": STATE_VERSION, "label_version": LABEL_VERSION, "window": ds.WINDOW, "fee": FEE,
                "slippage": SLIP, "as_of_ms": as_of_ms, "files": {n: ds._sha(t) for n, t in texts.items()}}
    manifest = dict(identity, dataset_id="exit-" + ds._sha(json.dumps(identity, sort_keys=True))[:16], code_version=VERSION,
                    rows=len(states), labels=len(labels), skipped=skipped, python=platform.python_version(),
                    data_checksum=st.checksum(database))
    manifest["manifest_sha256"] = ds._sha(json.dumps(manifest, sort_keys=True))
    path = os.path.join(root, "datasets", manifest["dataset_id"])
    if os.path.exists(os.path.join(path, "manifest.json")):
        problems = ds.verify(path)
        if problems:
            raise st.StoreError("stored dataset is damaged: " + "; ".join(problems))
        return path
    os.makedirs(path, exist_ok=True)
    texts["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=1)
    for name, text in texts.items():
        with open(os.path.join(path, name), "w") as fh:
            fh.write(text)
    return path


if __name__ == "__main__":
    folder = build(sys.argv[1], sys.argv[2], int(sys.argv[3]))
    with open(os.path.join(folder, "manifest.json")) as fh:
        summary = json.load(fh)
    print(folder, "rows", summary["rows"], "labels", summary["labels"], "skipped", summary["skipped"])
