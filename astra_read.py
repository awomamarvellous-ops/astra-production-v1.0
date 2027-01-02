"""Phase B step B7: the read functions for later phases. They refuse data that is missing, disputed or altered.

    candles()        Phase C simulator         training_rows()  Phase E entry research, Phase D exit research
    latest()         Phase F regime, Botler    spreads()        Phases C and E (collected order books)

Nothing here trades, and the bot does not import it."""
import json
import os
import sqlite3

import astra_collect as col
import astra_dataset as ds
import astra_quality as quality
import astra_store as st


class BadData(Exception):
    pass


def candles(root, symbol, interval, start, end, db=None):
    """Every candle opening in [start, end), or BadData. db assesses an already built database."""
    width = st.INTERVALS[interval][1]
    if start % width or end % width or end <= start:
        raise BadData("start and end must be candle boundaries")
    cards = quality.scorecard(root, db=db)                      # rebuilds from verified raw files when db is None
    months = {quality._month(t) for t in range(start, end, width)}
    for c in cards:
        if (c["symbol"], c["interval"]) == (symbol, interval) and c["month"] in months and "DISAGREES" in c["reasons"]:
            raise BadData("%s %s: sources disagree in %s" % (symbol, interval, c["month"]))
    conn = sqlite3.connect(db or os.path.join(root, st.DB))
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM candles WHERE exchange='bybit' AND symbol=? AND interval=? AND event_time>=? AND event_time<? "
            "ORDER BY event_time", (symbol, interval, start, end))]
    finally:
        conn.close()
    missing = (end - start) // width - len(rows)
    if missing:
        raise BadData("%s %s: %d candles missing in the range" % (symbol, interval, missing))
    return rows


def _lines(path, name):
    with open(os.path.join(path, name)) as fh:
        return [json.loads(line) for line in fh]


def training_rows(path, before):
    """[(features, label)] from a verified entry or exit dataset, using only what was known by `before`."""
    problems = ds.verify(path)
    if problems:
        raise BadData("dataset refused: " + "; ".join(problems))
    key = lambda r: (r.get("position"), r["symbol"], r["decision_time"])
    labels = {key(r): r for r in _lines(path, "labels.jsonl")}
    return [(f, labels[key(f)]) for f in _lines(path, "features.jsonl")
            if f["decision_time"] < before and key(f) in labels and labels[key(f)]["label_time"] <= before]


def latest(root, symbol, interval, now_ms):
    """The newest closed candle, its age and quality. stale=True means do not treat it as current."""
    width = st.INTERVALS[interval][1]
    cards = [c for c in quality.scorecard(root, now_ms=now_ms) if (c["symbol"], c["interval"]) == (symbol, interval)]
    conn = sqlite3.connect(os.path.join(root, st.DB))
    try:
        row = conn.execute("SELECT event_time, close FROM candles WHERE exchange='bybit' AND symbol=? AND interval=? "
                           "AND available_time<=? ORDER BY event_time DESC LIMIT 1", (symbol, interval, now_ms)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise BadData("no %s %s data" % (symbol, interval))
    closed = row[0] + width
    return {"event_time": row[0], "close": row[1], "age_ms": now_ms - closed,
            "stale": now_ms - closed >= quality.STALE_BARS * width,
            "month_status": cards[-1]["status"], "reasons": cards[-1]["reasons"]}


def spreads(root, symbol, start, end):
    """Collected order book observations received in [start, end). Gaps are possible: see astra_collect.summary."""
    return [r for r in col.rows(root, symbol) if start <= r["received_time"] < end]
