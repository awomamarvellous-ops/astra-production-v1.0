"""Layer 13a: free historical candles from Bybit's public API, kept in a separate file (history.db) so the
pinned Telegram backup of Astra's real records never grows with market data. It can always be downloaded again."""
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
    conn.commit()
    return conn


def _default_get():
    from astra_universe import bybit_public
    return bybit_public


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
    row = hist.execute("SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM bars WHERE symbol=?", (symbol,)).fetchone()
    ranges = []
    if row["hi"] is None:
        ranges.append((want_start, newest_closed))
    else:
        if row["hi"] < newest_closed:
            ranges.append((row["hi"] + H, newest_closed))
        if row["lo"] > want_start:
            ranges.append((want_start, row["lo"] - H))
    added = 0
    for lo, hi in ranges:
        end = hi
        while end >= lo:
            rows = _page(get, symbol, lo, end)
            if not rows:
                break
            keep = [r for r in rows if lo <= r[0] <= hi]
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
