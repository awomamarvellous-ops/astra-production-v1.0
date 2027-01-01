"""Layer 13a: free historical candles from Bybit's public API, kept in a separate file (history.db) so the
pinned Telegram backup of Astra's real records never grows with market data. It can always be downloaded again."""
import json
import math
import os
import sqlite3
import time

H = 3_600_000


def history_path(main_db_path):
    return os.path.join(os.path.dirname(main_db_path) or ".", "history.db")


def connect_history(path):
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS bars (symbol TEXT NOT NULL, ts INTEGER NOT NULL, open REAL, high REAL, low REAL, "
                 "close REAL, volume REAL, PRIMARY KEY(symbol, ts)) WITHOUT ROWID")
    conn.execute("CREATE TABLE IF NOT EXISTS bars_rejected (symbol TEXT NOT NULL, ts INTEGER NOT NULL, origin TEXT NOT NULL, "
                 "values_json TEXT NOT NULL, seen_at INTEGER NOT NULL, PRIMARY KEY(symbol, ts, origin, values_json))")
    conn.commit()
    return conn


def _reject(hist, symbol, rows, origin):
    """Keeps each impossible candle as it was received, once. rows: (ts, open, high, low, close, volume)."""
    now = int(time.time() * 1000)
    hist.executemany("INSERT OR IGNORE INTO bars_rejected VALUES(?,?,?,?,?)",
                     [(symbol, r[0], origin, json.dumps(list(r[1:])), now) for r in rows])


def rejected_counts(hist):
    """{symbol: number of rejected candles kept}."""
    return {r[0]: r[1] for r in hist.execute("SELECT symbol, COUNT(*) FROM bars_rejected GROUP BY symbol")}


def _default_get():
    from astra_universe import bybit_public
    return bybit_public


def valid_bar(ts, o, h, l, c, v):
    """A candle that could really have happened: on the hour, positive finite prices, high and low enclosing open and close."""
    values = (o, h, l, c, v)
    if any(x is None or not math.isfinite(x) for x in values):
        return False
    return ts % H == 0 and min(o, h, l, c) > 0 and v >= 0 and h >= max(o, c, l) and l <= min(o, c)


def find_gaps(hist, symbol):
    """Missing hour ranges (first missing, last missing) inside what is stored."""
    times = [r[0] for r in hist.execute("SELECT ts FROM bars WHERE symbol=? ORDER BY ts", (symbol,))]
    return [(a + H, b - H) for a, b in zip(times, times[1:]) if b - a > H]


def _fetch(hist, get, symbol, lo, hi, sleep, pause):
    added, end = 0, hi
    while end >= lo:
        rows = _page(get, symbol, lo, end)
        if not rows:
            break
        asked = [r for r in rows if lo <= r[0] <= hi]
        keep = [r for r in asked if valid_bar(*r)]
        _reject(hist, symbol, [r for r in asked if not valid_bar(*r)], "download")
        hist.commit()
        before = hist.total_changes
        hist.executemany("INSERT OR IGNORE INTO bars VALUES(?,?,?,?,?,?,?)", [(symbol,) + r for r in keep])
        hist.commit()
        added += hist.total_changes - before
        oldest = min(r[0] for r in rows)
        if oldest >= end or len(rows) < 1000:             # no progress, or we reached the start of the market's history
            break
        end = oldest - H
        sleep(pause)                                      # be polite to Bybit's rate limits
    return added


def coverage(candles):
    """What a list of hourly candles really covers."""
    if not candles:
        return {"bars": 0, "days": 0.0, "missing": 0, "first": None, "last": None, "invalid": 0}
    return {"bars": len(candles), "days": len(candles) / 24, "missing": count_gaps(candles),
            "first": candles[0]["time"], "last": candles[-1]["time"],
            "invalid": sum(not valid_bar(c["time"], c["open"], c["high"], c["low"], c["close"], c["volume"]) for c in candles)}


def _page(get, symbol, start_ms, end_ms):
    res = get("/v5/market/kline", {"category": "spot", "symbol": symbol.replace("/", ""), "interval": "60",
                                   "start": int(start_ms), "end": int(end_ms), "limit": 1000})
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in res.get("list", [])]


def load_symbol(hist, symbol, days, get=None, now_ms=None, sleep=time.sleep, pause=0.2):
    """Downloads closed hourly candles for the last `days`, resuming from what is already stored. Returns bars added."""
    get = get or _default_get()
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    newest_closed = now_ms - now_ms % H - H                   # open time of the last COMPLETED hour
    want_start = newest_closed - days * 24 * H
    stored = [tuple(r) for r in hist.execute("SELECT ts, open, high, low, close, volume FROM bars WHERE symbol=?", (symbol,))
              if not valid_bar(*tuple(r))]
    _reject(hist, symbol, stored, "stored")                 # copied aside before removal
    bad = [r[0] for r in stored]
    hist.executemany("DELETE FROM bars WHERE symbol=? AND ts=?", [(symbol, t) for t in bad])     # fetched again below
    hist.commit()
    row = hist.execute("SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM bars WHERE symbol=?", (symbol,)).fetchone()
    ranges = []
    if row["hi"] is None:
        ranges.append((want_start, newest_closed))
    else:
        if row["hi"] < newest_closed:
            ranges.append((row["hi"] + H, newest_closed))
        if row["lo"] > want_start:
            ranges.append((want_start, row["lo"] - H))
    added = sum(_fetch(hist, get, symbol, lo, hi, sleep, pause) for lo, hi in ranges)
    for lo, hi in find_gaps(hist, symbol):                # holes left by interrupted or short downloads
        added += _fetch(hist, get, symbol, lo, hi, sleep, pause)
    return added


def load_candles(hist, symbol, start_ms=None, end_ms=None):
    sql, args = "SELECT ts, open, high, low, close, volume FROM bars WHERE symbol=?", [symbol]
    if start_ms is not None:
        sql += " AND ts>=?"
        args.append(start_ms)
    if end_ms is not None:
        sql += " AND ts<=?"
        args.append(end_ms)
    return [{"time": r["ts"], "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"], "volume": r["volume"]}
            for r in hist.execute(sql + " ORDER BY ts", args)]


def count_gaps(candles):
    """Missing hourly bars inside the stored range (should be zero for a liquid market)."""
    return sum(max(0, (b["time"] - a["time"]) // H - 1) for a, b in zip(candles, candles[1:]))


def status(hist):
    return [dict(r) for r in hist.execute("SELECT symbol, COUNT(*) AS n, MIN(ts) AS first, MAX(ts) AS last FROM bars GROUP BY symbol ORDER BY symbol")]
