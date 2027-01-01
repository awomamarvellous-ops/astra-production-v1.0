"""Phase A step 5: what a backup contains, how to prove a restore is complete, and candle-history parts."""
import gzip
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time

from astra_config import VERSION
from astra_db import connect
from astra_exchange import ExchangeError

RESTORE_LIMIT = 19_500_000          # a Telegram bot cannot download files above 20 MB
CHUNK_ROWS = 150_000
CORE = {"signals", "trades", "equity_snapshots", "runtime_state"}       # enough for a backup from an older version


def _objects(c):
    return {r[1]: r[2] for r in c.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL")
            if not r[1].startswith("sqlite_") and r[1] != "backup_manifest"}


def _tables(c):
    return sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if not r[0].startswith("sqlite_") and r[0] != "backup_manifest")


def fingerprint(c, table):
    columns = len(c.execute('PRAGMA table_info("%s")' % table).fetchall())
    order = ",".join(str(i) for i in range(1, columns + 1))
    digest, rows = hashlib.sha256(), 0
    for row in c.execute('SELECT * FROM "%s" ORDER BY %s' % (table, order)):
        digest.update(repr(tuple(row)).encode())
        rows += 1
    return {"rows": rows, "sha256": digest.hexdigest()}


def snapshot(conn, history_parts=(), rejected_parts=()):
    """A consistent copy of COMMITTED data only, with its manifest inside."""
    source = conn.execute("PRAGMA database_list").fetchone()[2]
    if not source and conn.in_transaction:
        raise ExchangeError("a database write is in progress; backup postponed")
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        reader = sqlite3.connect(source, timeout=30) if source else conn     # a second connection never sees unfinished writes
        dest = sqlite3.connect(path)
        reader.backup(dest)
        if source:
            reader.close()
        dest.execute("PRAGMA journal_mode=DELETE")                           # one self-contained file
        manifest = {"format": 1, "app": VERSION, "created": int(time.time()), "schema": _objects(dest),
                    "tables": {t: fingerprint(dest, t) for t in _tables(dest)}, "history": list(history_parts),
                    "rejected": list(rejected_parts)}     # separate key: older versions ignore it
        dest.execute("DROP TABLE IF EXISTS backup_manifest")
        dest.execute("CREATE TABLE backup_manifest(json TEXT)")
        dest.execute("INSERT INTO backup_manifest VALUES(?)", (json.dumps(manifest),))
        dest.commit()
        dest.close()
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        os.remove(path)


def check_file(path):
    """(ok, problem, manifest or None). A file without a manifest was made by an older version."""
    try:
        c = sqlite3.connect(path)
        try:
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return False, "SQLite integrity check failed", None
            tables = set(_tables(c))
            if not CORE <= tables:
                return False, "core tables are missing", None
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='backup_manifest'").fetchone():
                return True, "", None
            m = json.loads(c.execute("SELECT json FROM backup_manifest").fetchone()[0])
            missing = sorted(set(m["tables"]) - tables)
            if missing:
                return False, "missing table(s): %s" % ", ".join(missing), m
            if _objects(c) != m["schema"]:
                return False, "the schema differs from the manifest", m
            for t, want in m["tables"].items():
                got = fingerprint(c, t)
                if got != want:
                    return False, "table %s: %d rows, expected %d, or contents differ" % (t, got["rows"], want["rows"]), m
            return True, "", m
        finally:
            c.close()
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError):
        return False, "not a readable database", None


def unpack(data):
    if data[:2] != b"\x1f\x8b":
        return data
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, ValueError):
        return b""


# ----- candle history -----
def history_signature(path):
    """SHA-256 over every stored row, identifiers included, in key order. Rejected candles are part of it."""
    if not os.path.exists(path):
        return None
    from astra_history import connect_history
    c = connect_history(path)
    try:
        digest = hashlib.sha256()
        for table, order in (("bars", "symbol, ts"), ("bars_rejected", "symbol, ts, origin, values_json")):
            digest.update(table.encode() + b"\n")
            for row in c.execute("SELECT * FROM %s ORDER BY %s" % (table, order)):
                digest.update(json.dumps(list(row)).encode() + b"\n")
        return digest.hexdigest()
    finally:
        c.close()


def rejected_chunks(path):
    """[(name, json lines, rows)] for the rejected candles, which cannot be downloaded again."""
    from astra_history import connect_history
    c = connect_history(path)
    try:
        cur = c.execute("SELECT * FROM bars_rejected ORDER BY seen_at, symbol, ts, origin, values_json")
        out = []
        while True:
            rows = cur.fetchmany(CHUNK_ROWS)
            if not rows:
                return out
            text = "".join(json.dumps(list(r)) + "\n" for r in rows).encode()
            out.append(("rejected-%d" % (len(out) + 1), text, len(rows)))
    finally:
        c.close()


def _part_rows(api, part):
    text = unpack(api.download_file(part["file_id"]))
    if hashlib.sha256(text).hexdigest() != part["sha256"]:
        raise ExchangeError("history part %s is damaged" % part["name"])
    rows = [json.loads(line) for line in io.BytesIO(text)]
    if len(rows) != part["rows"]:
        raise ExchangeError("history part %s is incomplete" % part["name"])
    return rows


def _mark(parts):
    return json.dumps(sorted(p["sha256"] for p in parts))


def set_mark(h, parts):
    """Records, inside history.db, which backed-up rejected parts this file already contains."""
    h.execute("CREATE TABLE IF NOT EXISTS rejected_mark(parts TEXT)")
    h.execute("DELETE FROM rejected_mark")
    h.execute("INSERT INTO rejected_mark VALUES(?)", (_mark(parts),))
    h.commit()


def merge_rejected(api, parts, path):
    """A history file that does not hold the backed-up rejected candles gets them back before anything replaces them."""
    from astra_history import connect_history
    h = connect_history(path)
    try:
        h.execute("CREATE TABLE IF NOT EXISTS rejected_mark(parts TEXT)")
        row = h.execute("SELECT parts FROM rejected_mark").fetchone()
        if parts and (row is None or row[0] != _mark(parts)):
            for p in parts:
                h.executemany("INSERT OR IGNORE INTO bars_rejected VALUES(?,?,?,?,?)", _part_rows(api, p))
            set_mark(h, parts)
    finally:
        h.close()


def history_chunks(path):
    """[(name, csv bytes, rows)] split by year so that finished years never change and are uploaded only once."""
    c = sqlite3.connect(path, timeout=30)
    try:
        out = []
        years = [r[0] for r in c.execute("SELECT DISTINCT strftime('%Y', ts/1000, 'unixepoch') FROM bars ORDER BY 1")]
        for year in years:
            cur = c.execute("SELECT symbol, ts, open, high, low, close, volume FROM bars WHERE "
                            "strftime('%Y', ts/1000, 'unixepoch')=? ORDER BY symbol, ts", (year,))
            number = 0
            while True:
                rows = cur.fetchmany(CHUNK_ROWS)
                if not rows:
                    break
                number += 1
                text = "".join(json.dumps(list(r)) + "\n" for r in rows).encode()
                out.append(("history-%s-%d" % (year, number), text, len(rows)))
        return out
    finally:
        c.close()


def rebuild_history(api, parts, target, rejected=()):
    """Download every part, check it, and only then put the file in place. Returns the number of candles."""
    from astra_history import connect_history
    folder = tempfile.mkdtemp(dir=os.path.dirname(target) or ".")
    tmp = os.path.join(folder, "history.db")
    h, total = connect_history(tmp), 0
    try:
        for p in parts:
            rows = _part_rows(api, p)
            h.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?)", rows)
            total += len(rows)
        for p in rejected:
            h.executemany("INSERT INTO bars_rejected VALUES(?,?,?,?,?)", _part_rows(api, p))
        set_mark(h, rejected)
        h.commit()
        h.execute("PRAGMA journal_mode=DELETE")
        h.close()
        for suffix in ("-wal", "-shm"):
            if os.path.exists(target + suffix):
                os.remove(target + suffix)
        os.replace(tmp, target)
        return total
    finally:
        h.close()
        for name in os.listdir(folder):
            os.remove(os.path.join(folder, name))
        os.rmdir(folder)


# ----- /backupcheck -----
def check_latest(api, chat_id):
    """Restore the pinned backup into a throw-away folder and use it. Never touches the running database."""
    lines, ok = ["🧰 Backup check (temporary copy; the live database is not touched)"], True

    def result(passed, text):
        nonlocal ok
        ok = ok and passed
        lines.append("%s %s" % ("✅" if passed else "❌", text))

    try:
        pinned = api.call("getChat", chat_id=chat_id).get("pinned_message") or {}
        doc = pinned.get("document")
        if not doc:
            return "No pinned backup found. Send /backup first."
        data = unpack(api.download_file(doc["file_id"]))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "check.db")
            with open(path, "wb") as fh:
                fh.write(data)
            good, problem, m = check_file(path)
            result(good, "downloaded %.1f MB; %s" % (len(data) / 1e6, problem or "integrity check ok"))
            if not good:
                return "\n".join(lines + ["RESULT: FAILED"])
            if m is None:
                return "\n".join(lines + ["RESULT: CANNOT VERIFY. An older version made this backup. Send /backup, then /backupcheck."])
            result(True, "made %s UTC by v%s: %d tables match schema, row counts and checksums" % (
                time.strftime("%Y-%m-%d %H:%M", time.gmtime(m["created"])), m["app"], len(m["tables"])))
            lines.append("   rows: " + ", ".join("%s %d" % (t, m["tables"][t]["rows"]) for t in
                                                 ("trades", "ledger_entries", "signals", "protection", "research_signals",
                                                  "ml_predictions") if t in m["tables"]))
            db = connect(path)                       # the same opening code the bot uses, on the temporary copy
            one = lambda sql: db.execute(sql).fetchone()[0]
            unbalanced = one("SELECT COUNT(*) FROM (SELECT tx_id FROM ledger_entries GROUP BY tx_id HAVING ABS(SUM(usd_value))>0.01)")
            with db:
                db.execute("INSERT OR REPLACE INTO runtime_state(key, value) VALUES('backupcheck', 'writable')")
            result(unbalanced == 0, "opens and accepts writes: %d open trades, %d resting orders recorded, %d unbalanced "
                                    "ledger entries" % (one("SELECT COUNT(*) FROM trades WHERE status='open'"),
                                                        one("SELECT COUNT(*) FROM protection WHERE status='live'"), unbalanced))
            db.close()
            rejected = m.get("rejected", [])
            if m["history"] or rejected:
                target = os.path.join(folder, "history.db")
                try:
                    n = rebuild_history(api, m["history"], target, rejected)
                    result(True, "candle history: %d parts restored, %d candles, %d rejected candles" % (
                        len(m["history"]) + len(rejected), n, sum(p["rows"] for p in rejected)))
                except ExchangeError as exc:
                    result(False, "candle history: %s" % exc)
            else:
                lines.append("➖ no candle history in this backup")
    except (ExchangeError, OSError, sqlite3.Error) as exc:
        result(False, "check could not finish: %s" % str(exc)[:200])
    return "\n".join(lines + ["RESULT: " + ("PASSED" if ok else "FAILED")])
