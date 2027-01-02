"""Phase B step B2: raw market data and the canonical table rebuilt from it. Public Bybit Spot candles only.

No keys, no broker, not imported by the bot. Raw replies are written once and never changed; data.db can be deleted and
rebuilt from them. Which ranges are done is read from the manifest, so there is no separate checkpoint to go stale.

    python astra_store.py FOLDER backfill BTC/USDT 1h 2160      (hours of history; add --refill to ask again for gaps)
    python astra_store.py FOLDER verify | rebuild | status"""
import gzip
import hashlib
import http.client
import json
import math
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from astra_config import VERSION
from astra_history import valid_bar

SCHEMA_VERSION = 1
MANIFEST, DB = "manifest.jsonl", "data.db"
HOSTS = ("api.bybit.com", "api.bytick.com")
INTERVALS = {"1m": ("1", 60_000), "5m": ("5", 300_000), "15m": ("15", 900_000), "1h": ("60", 3_600_000),
             "4h": ("240", 14_400_000), "1d": ("D", 86_400_000)}
PAGE = 1000


class StoreError(Exception):
    pass


class Temporary(StoreError):
    """Network trouble or a rate limit: worth trying again."""


def bybit_get(params):
    """(host, reply text exactly as received)."""
    problem = None
    for host in HOSTS:
        url = "https://%s/v5/market/kline?%s" % (host, urllib.parse.urlencode(params))
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return host, resp.read().decode()
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            problem = str(exc)[:80]
    raise Temporary("Bybit unreachable: %s" % problem)


# ----- raw layer -----
def _entries(root):
    """(complete manifest entries, length in bytes of the complete part)."""
    path = os.path.join(root, MANIFEST)
    if not os.path.exists(path):
        return [], 0
    with open(path, "rb") as fh:
        data = fh.read()
    good = data.rfind(b"\n") + 1                    # a line cut short by a crash never counted
    try:
        return [json.loads(line) for line in data[:good].splitlines()], good
    except ValueError:
        raise StoreError("the manifest is damaged")


def _link(previous, entry):
    body = {k: v for k, v in entry.items() if k != "chain"}
    return hashlib.sha256((previous + json.dumps(body, sort_keys=True)).encode()).hexdigest()


def _save(root, meta, text):
    data = gzip.compress(json.dumps({"meta": meta, "body": text}, sort_keys=True).encode(), 6, mtime=0)
    sha = hashlib.sha256(data).hexdigest()
    rel = "/".join(("raw", "bybit", "spot", "kline", meta["symbol"].replace("/", ""), meta["interval"],
                    "%d-%s.json.gz" % (meta["received_ms"], sha[:12])))
    full = os.path.join(root, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full + ".tmp", "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(full + ".tmp", full)
    entries, good = _entries(root)
    entry = dict(meta, path=rel, sha256=sha)
    entry["chain"] = _link(entries[-1]["chain"] if entries else "", entry)
    with open(os.path.join(root, MANIFEST), "ab") as fh:
        fh.truncate(good)
        fh.write((json.dumps(entry, sort_keys=True) + "\n").encode())
        fh.flush()
        os.fsync(fh.fileno())


def verify(root):
    """List of problems; empty means every listed reply is present and unchanged."""
    problems, previous = [], ""
    for n, e in enumerate(_entries(root)[0], 1):
        if _link(previous, e) != e.get("chain"):
            problems.append("manifest line %d: chain broken (a line was edited or removed)" % n)
        previous = e.get("chain", "")
        try:
            with open(os.path.join(root, e["path"]), "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() != e["sha256"]:
                    problems.append("%s: contents changed" % e["path"])
        except OSError:
            problems.append("%s: missing" % e["path"])
    return problems


# ----- backfill -----
def _ranges(times, width):
    """Sorted open times -> inclusive (first, last) runs, each at most PAGE bars."""
    out = []
    for t in times:
        if out and t == out[-1][1] + width and (t - out[-1][0]) // width < PAGE:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def backfill(root, symbol, interval, bars, get=bybit_get, now_ms=lambda: int(time.time() * 1000), sleep=time.sleep,
             refill=False, refetch=False):
    """Stores replies for the last `bars` CLOSED candles not yet asked for. Returns the number of requests.
    refill also asks again for candles missing from earlier replies; refetch asks for everything, to find corrections."""
    code, width = INTERVALS[interval]
    os.makedirs(root, exist_ok=True)
    now = now_ms()
    last = now - now % width - width
    wanted = range(last - (bars - 1) * width, last + 1, width)
    done = set()
    if not refetch:
        for e in _entries(root)[0]:
            if (e["symbol"], e["interval"]) != (symbol, interval):
                continue
            if refill:                                  # only candles actually received count as done
                with gzip.open(os.path.join(root, e["path"]), "rt") as fh:
                    body = json.loads(json.load(fh)["body"])
                for r in body["result"]["list"]:
                    try:
                        done.add(int(r[0]))
                    except (ValueError, TypeError, IndexError, KeyError):
                        pass                        # no readable time: rebuild quarantines it
            else:
                done.update(range(e["start"], e["end"] + 1, width))
    requests = 0
    for start, end in _ranges([t for t in wanted if t not in done], width):
        params = {"category": "spot", "symbol": symbol.replace("/", ""), "interval": code, "start": start, "end": end,
                  "limit": PAGE}
        for attempt in range(5):
            try:
                host, text = get(params)
                reply = json.loads(text)
                if reply.get("retCode") == 10006:
                    raise Temporary("rate limit")
                break
            except (Temporary, ValueError) as exc:
                if attempt == 4:
                    raise StoreError("gave up after 5 tries: %s" % exc)
                sleep(2 ** attempt)
        result = reply.get("result") or {}
        if reply.get("retCode") != 0 or result.get("symbol") != params["symbol"] or "list" not in result:
            raise StoreError("unusable reply: %s %s" % (reply.get("retCode"), reply.get("retMsg")))
        _save(root, {"symbol": symbol, "interval": interval, "start": start, "end": end, "host": host,
                     "received_ms": now_ms(), "method": "backfill", "code_version": VERSION,
                     "schema_version": SCHEMA_VERSION}, text)
        requests += 1
        sleep(0.2)
    return requests


# ----- canonical -----
TABLES = (
    "CREATE TABLE candles(exchange TEXT, market TEXT, symbol TEXT, interval TEXT, event_time INTEGER, open REAL, high REAL, "
    "low REAL, close REAL, volume REAL, turnover REAL, source TEXT, method TEXT, received_time INTEGER, available_time "
    "INTEGER, available_assumed INTEGER, schema_version INTEGER, code_version TEXT, raw_sha256 TEXT, "
    "PRIMARY KEY(exchange, market, symbol, interval, event_time))",
    "CREATE TABLE quarantine(raw_sha256 TEXT, position INTEGER, row_json TEXT, reason TEXT, PRIMARY KEY(raw_sha256, position))",
    "CREATE TABLE revisions(symbol TEXT, interval TEXT, event_time INTEGER, old_raw TEXT, new_raw TEXT, "
    "PRIMARY KEY(symbol, interval, event_time, new_raw))")


def _parse(row, e, width):
    """(values, reason it is unusable)."""
    try:
        t, values = int(row[0]), [float(x) for x in row[1:7]]
        o, h, lo, c, v, turnover = values
    except (ValueError, TypeError, IndexError, KeyError):
        return None, "unreadable"
    if t % width or not e["start"] <= t <= e["end"]:
        return None, "time not asked for"
    if t + width > e["received_ms"]:
        return None, "candle still forming"
    if not valid_bar(0, o, h, lo, c, v) or not (math.isfinite(turnover) and turnover >= 0):
        return None, "impossible values"
    return [t] + values, ""


def checksum(db):
    c, digest = sqlite3.connect(db), hashlib.sha256()
    try:
        for table, order in (("candles", "1,2,3,4,5"), ("quarantine", "1,2"), ("revisions", "1,2,3,5")):
            digest.update(table.encode())
            for row in c.execute("SELECT * FROM %s ORDER BY %s" % (table, order)):
                digest.update(json.dumps(list(row)).encode() + b"\n")
    finally:
        c.close()
    return digest.hexdigest()


def rebuild(root):
    """Builds data.db afresh from verified raw replies and returns its checksum. The old one stays until this succeeds."""
    problems = verify(root)
    if problems:
        raise StoreError("raw data failed verification: " + "; ".join(problems[:5]))
    tmp = os.path.join(root, DB + ".tmp")
    if os.path.exists(tmp):
        os.remove(tmp)
    c = sqlite3.connect(tmp)
    try:
        for statement in TABLES:
            c.execute(statement)
        for e in sorted(_entries(root)[0], key=lambda e: (e["received_ms"], e["sha256"])):      # later replies win
            code, width = INTERVALS[e["interval"]]
            with gzip.open(os.path.join(root, e["path"]), "rt") as fh:
                rows = json.loads(json.load(fh)["body"])["result"]["list"]
            for position, row in enumerate(rows):
                values, reason = _parse(row, e, width)
                if reason:
                    c.execute("INSERT INTO quarantine VALUES(?,?,?,?)", (e["sha256"], position, json.dumps(row), reason))
                    continue
                key = ("bybit", "spot", e["symbol"], e["interval"], values[0])
                old = c.execute("SELECT open, high, low, close, volume, turnover, raw_sha256 FROM candles WHERE exchange=? "
                                "AND market=? AND symbol=? AND interval=? AND event_time=?", key).fetchone()
                if old:
                    if list(old[:6]) == values[1:]:
                        continue                        # same candle again: first receipt stands
                    c.execute("INSERT OR IGNORE INTO revisions VALUES(?,?,?,?,?)",
                              (e["symbol"], e["interval"], values[0], old[6], e["sha256"]))
                c.execute("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          key + tuple(values[1:]) + ("bybit", e["method"], e["received_ms"], values[0] + width, 1,
                                                     e["schema_version"], e["code_version"], e["sha256"]))
        c.commit()
    finally:
        c.close()
    os.replace(tmp, os.path.join(root, DB))
    return checksum(os.path.join(root, DB))


def coverage(root):
    c = sqlite3.connect(os.path.join(root, DB))
    try:
        out = []
        for symbol, interval, n, first, last in c.execute(
                "SELECT symbol, interval, COUNT(*), MIN(event_time), MAX(event_time) FROM candles GROUP BY 1,2 ORDER BY 1,2"):
            missing = (last - first) // INTERVALS[interval][1] + 1 - n
            out.append({"symbol": symbol, "interval": interval, "bars": n, "first": first, "last": last, "missing": missing})
        return out
    finally:
        c.close()


def main(args):
    root, command = args[0], args[1]
    if command == "backfill":
        print("requests:", backfill(root, args[2], args[3], int(args[4]), refill="--refill" in args,
                                    refetch="--refetch" in args))
    elif command == "verify":
        problems = verify(root)
        print("\n".join(problems) or "OK")
        return 1 if problems else 0
    elif command == "rebuild":
        print("checksum:", rebuild(root))
    elif command == "status":
        for row in coverage(root):
            print(row)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
