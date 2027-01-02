"""Phase B step B3: quality status for each source, coin, interval and month. Reads the B2 raw store.

    python astra_quality.py FOLDER          (rebuilds data.db from raw, then prints the scorecard)

Status: BAD (over BAD_MISSING of candles missing, or stale), else UNKNOWN (candles absent before the first one ever received:
not listed yet or missing, which this data cannot tell apart), else WARNING (a data problem), else OK.
JUMP and BEFORE_FIRST are notes: a large move may be real, so JUMP alone never changes the status."""
import gzip
import json
import math
import os
import sqlite3
import sys
import time

import astra_store as st

RULESET = "b3-2"            # change when any rule or threshold below changes
BAD_MISSING = 0.01          # share of a month's judged candles
STALE_BARS = 2              # closed candles overdue
JUMP = 0.25                 # close-to-close move between neighbouring candles
DISAGREE = 0.01             # close difference between exchanges


def _month(ms):
    return time.strftime("%Y-%m", time.gmtime(ms / 1000))


def _time(row):
    try:
        return int(row[0])
    except (ValueError, TypeError, IndexError, KeyError):
        return None


def scorecard(root, now_ms=None, db=None):
    """One dict per (source, symbol, interval, month). The same raw files and now_ms give the same result.

    data.db is rebuilt first so that it cannot lag behind the raw files. Passing db assesses that database as it is.
    expected = every candle from the first to the last one asked for; present + missing + before_first = expected."""
    if db is None:
        st.rebuild(root)                    # verifies the raw files too
        db = os.path.join(root, st.DB)
    else:
        problems = st.verify(root)
        if problems:
            raise st.StoreError("raw data failed verification: " + "; ".join(problems[:5]))
    now = int(time.time() * 1000) if now_ms is None else now_ms
    data = st.checksum(db)
    cards, asked, replies, seen, rejected = {}, {}, {}, {}, {}

    def card(series, ms):
        key = series + (_month(ms),)
        if key not in cards:
            cards[key] = {"source": series[0], "symbol": series[1], "interval": series[2], "month": key[3],
                          "expected": 0, "present": 0, "missing": 0, "before_first": 0, "not_requested": 0,
                          "rejected": 0, "revised": 0, "jumps": 0, "reasons": set()}
        return cards[key]

    for e in st._entries(root)[0]:
        series = ("bybit", e["symbol"], e["interval"])
        replies[e["sha256"]] = (series, e["end"])
        asked.setdefault(series, []).append((e["start"], e["end"]))
        with gzip.open(os.path.join(root, e["path"]), "rt") as fh:
            rows = json.loads(json.load(fh)["body"])["result"]["list"]
        times = [t for t in map(_time, rows) if t is not None]
        found = set()
        for t in times:                                         # duplicates need not be neighbours
            if t in found:
                card(series, t)["reasons"].add("DUPLICATE")
            found.add(t)
        for newer, older in zip(times, times[1:]):              # Bybit sends newest first
            if older > newer:
                card(series, older)["reasons"].add("DISORDER")

    conn = sqlite3.connect(db)
    try:
        closes = {}
        for exchange, symbol, interval, t, close in conn.execute(
                "SELECT exchange, symbol, interval, event_time, close FROM candles ORDER BY 1,2,3,4"):
            closes.setdefault((exchange, symbol, interval), {})[t] = close
        for sha, row_json in conn.execute("SELECT raw_sha256, row_json FROM quarantine ORDER BY 1, position"):
            series, end = replies[sha]
            row = json.loads(row_json)
            t = _time(row)
            rejected[(series, t, row_json)] = end if t is None else t        # unreadable time: the reply's last month
            if t is not None:
                seen[series] = min(t, seen.get(series, t))
        for (series, _, _), t in rejected.items():
            c = card(series, t)
            c["rejected"] += 1                                  # the same bad row received twice counts once
            c["reasons"].add("REJECTED")

        for series, windows in sorted(asked.items()):
            width, have = st.INTERVALS[series[2]][1], closes.get(series, {})
            lo, hi = min(w[0] for w in windows), max(w[1] for w in windows)
            requested = set()
            for start, end in windows:
                requested.update(range(start, end + 1, width))
            firsts = ([min(have)] if have else []) + ([seen[series]] if series in seen else [])
            first = min(firsts) if firsts else None
            for t in range(lo, hi + 1, width):
                c = card(series, t)
                c["expected"] += 1
                if t not in requested:
                    c["not_requested"] += 1
                if t not in have:
                    if first is not None and t < first and t in requested:
                        c["before_first"] += 1
                    else:
                        c["missing"] += 1
                    continue
                c["present"] += 1
                if t - width in have and abs(have[t] / have[t - width] - 1) > JUMP:
                    c["jumps"] += 1
                for other, values in closes.items():
                    if other[0] != series[0] and other[1:] == series[1:] and t in values \
                            and abs(values[t] / have[t] - 1) > DISAGREE:
                        c["reasons"].add("DISAGREES")
            newest = max(have) if have else lo - width
            if now - (newest + width) >= STALE_BARS * width:
                card(series, hi)["reasons"].add("STALE")
        # a reply that repeats a candle with other values is a DUPLICATE above, not a correction over time
        for symbol, interval, t, _ in conn.execute(
                "SELECT symbol, interval, event_time, new_raw FROM revisions WHERE old_raw != new_raw ORDER BY 1,2,3,4"):
            card(("bybit", symbol, interval), t)["revised"] += 1
    finally:
        conn.close()

    for c in cards.values():
        for count, reason in (("missing", "GAP"), ("before_first", "BEFORE_FIRST"), ("not_requested", "NOT_REQUESTED"),
                              ("revised", "REVISED"), ("jumps", "JUMP")):
            if c[count]:
                c["reasons"].add(reason)
        judged = c["expected"] - c["before_first"]
        c["coverage_pct"] = math.floor(10000 * c["present"] / judged) / 100 if judged else None    # never rounds up
        if "STALE" in c["reasons"] or (judged and c["missing"] / judged > BAD_MISSING):
            c["status"] = "BAD"
        elif c["before_first"]:
            c["status"] = "UNKNOWN"
        else:
            c["status"] = "WARNING" if c["reasons"] - {"JUMP"} else "OK"
        c["reasons"] = sorted(c["reasons"])
        c.update(assessed_at=now, ruleset=RULESET, data_checksum=data)
    return [cards[k] for k in sorted(cards)]


def lines(cards):
    if not cards:
        return ["no data"]
    head = "ruleset %s, assessed %s UTC, data %s" % (
        cards[0]["ruleset"], time.strftime("%Y-%m-%d %H:%M", time.gmtime(cards[0]["assessed_at"] / 1000)),
        cards[0]["data_checksum"][:12])
    return [head] + ["%s %s %s %s: %s, coverage %s, expected %d, received %d, missing %d, before first %d, rejected %d, "
                     "revised %d %s" % (
                         c["source"], c["symbol"], c["interval"], c["month"], c["status"],
                         "n/a" if c["coverage_pct"] is None else "%.2f%%" % c["coverage_pct"], c["expected"], c["present"],
                         c["missing"], c["before_first"], c["rejected"], c["revised"], " ".join(c["reasons"]))
                     for c in cards]


if __name__ == "__main__":
    print("\n".join(lines(scorecard(sys.argv[1]))))
