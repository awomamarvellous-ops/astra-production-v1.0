"""Order intents: every exchange order is written down BEFORE it is sent, so a crash or timeout can never lose it.
Keeps the expected price and the actual fill of each order."""
import json
from dataclasses import asdict

SCHEMA = """CREATE TABLE IF NOT EXISTS order_intents(
 link TEXT PRIMARY KEY, environment TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL,
 expected REAL, trade_id INTEGER, signal_id INTEGER, reason TEXT, signal_json TEXT, order_id TEXT,
 status TEXT NOT NULL DEFAULT 'pending', fill_price REAL, fill_qty REAL, latency_ms INTEGER, lookups INTEGER DEFAULT 0,
 note TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT)"""

def begin(conn, env, link, symbol, side, qty, expected=None, trade_id=None, signal_id=None, reason="", signal=None):
    data = json.dumps(asdict(signal)) if signal is not None else None
    with conn:
        conn.execute("INSERT INTO order_intents(link, environment, symbol, side, qty, expected, trade_id, signal_id, reason, "
                     "signal_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (link, env, symbol, side, qty, expected, trade_id, signal_id, reason, data))


def _update(conn, where, key, **values):
    cols = ", ".join("%s=?" % c for c in values)
    with conn:
        conn.execute("UPDATE order_intents SET %s, updated_at=datetime('now') WHERE %s=?" % (cols, where),
                     list(values.values()) + [key])


def set_order(conn, link, order_id):
    _update(conn, "link", link, order_id=order_id)


def done(conn, order_id, price, qty, latency=0):
    with conn:                                        # only an unresolved intent can be completed, and only once
        conn.execute("UPDATE order_intents SET status='done', fill_price=?, fill_qty=?, latency_ms=?, updated_at=datetime('now') "
                     "WHERE order_id=? AND status='pending'", (price, qty, latency, order_id))


def fail(conn, link, note):
    _update(conn, "link", link, status="failed", note=note[:300])


def looked(conn, link):
    with conn:
        conn.execute("UPDATE order_intents SET lookups=lookups+1 WHERE link=?", (link,))


def pending(conn, env):
    return conn.execute("SELECT *, lower(side) AS kind, CAST(strftime('%s','now') - strftime('%s', created_at) AS INTEGER) AS age "
                        "FROM order_intents WHERE status='pending' AND environment=? ORDER BY created_at", (env,)).fetchall()


def has_pending(conn, env, symbol):
    return conn.execute("SELECT 1 FROM order_intents WHERE status='pending' AND environment=? AND symbol=?",
                        (env, symbol)).fetchone() is not None
