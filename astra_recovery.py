"""Phase A step 3: find what happened on Bybit that Astra's records do not yet show.

Reads exchange history, adds missing fill rows for orders Astra already knows, and reports the rest. It places, changes and
cancels nothing, never adopts an unknown order and never touches the ledger. A coin's checkpoint moves only in the same
database transaction that stores everything from a complete scan."""
import logging
import sqlite3
import time

import astra_intents as intents
from astra_exchange import ExchangeError

log = logging.getLogger("astra")
HOUR, DAY = 3_600_000, 86_400_000
OVERLAP = HOUR                      # each scan re-reads this much before the last checkpoint
FIRST_LOOKBACK = 30 * DAY
EVERY = 3600                        # seconds between automatic scans
RETRY_FILLS = 600                   # seconds before asking again for one order's missing fills
DUST_USDT = 6.0                     # a shortfall smaller than the exchange's minimum order is rounding left-over


def _insert(conn, env, symbol, e, trade_id):
    """One real exchange fill. Records without an exchange id are never invented one."""
    if not e.get("exec_id"):
        return 0
    return conn.execute(
        "INSERT OR IGNORE INTO exchange_fills(environment, exec_id, order_id, link_id, symbol, side, qty, price, fee, fee_coin, "
        "exec_time, trade_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (env, e["exec_id"], e.get("orderId") or e.get("order_id"), e.get("link", ""), symbol, e.get("side", ""), e["qty"],
         e["price"], e.get("fee", 0.0), e.get("fee_coin", ""), e.get("time", 0), trade_id)).rowcount


def recorded_orders(conn, symbol=None):
    """{order_id: {side, symbol, trade_id, qty, price}} for every order that a trade row refers to."""
    out = {}
    for column, side in (("entry_order_id", "Buy"), ("exit_order_id", "Sell")):
        sql = ("SELECT %s AS oid, MIN(symbol) AS symbol, MIN(id) AS tid, SUM(qty) AS qty, "
               "MAX(COALESCE(%s, 0)) AS price FROM trades WHERE %s IS NOT NULL" % (
                   column, "entry_price" if side == "Buy" else "exit_price", column))
        args = []
        if symbol:
            sql, args = sql + " AND symbol=?", [symbol]
        for r in conn.execute(sql + " GROUP BY " + column, args):
            out[r["oid"]] = {"side": side, "symbol": r["symbol"], "trade_id": r["tid"], "qty": r["qty"], "price": r["price"]}
    return out


def fill_state(conn, env, order_id, want):
    """'complete', 'summary' (an older made-up summary row exists) or 'missing'."""
    rows = conn.execute("SELECT exec_id, qty FROM exchange_fills WHERE environment=? AND order_id=?", (env, order_id)).fetchall()
    if any(r["exec_id"].endswith("-summary") for r in rows):
        return "summary"
    short = want["qty"] - sum(r["qty"] for r in rows)
    return "complete" if rows and (short <= want["qty"] * 0.001 or short * want["price"] < DUST_USDT) else "missing"


class Recovery:
    def __init__(self, bot, clock=time.time):
        self.bot, self.conn, self.clock, self.last_run = bot, bot.conn, clock, 0.0
        self.asked = {}                  # order id -> when its fills were last requested

    @property
    def client(self):
        return getattr(self.bot.broker, "client", None)

    def available(self):
        return self.client is not None and hasattr(self.client, "execution_history")

    def checkpoint(self, symbol):
        r = self.conn.execute("SELECT scanned_to FROM recovery_checkpoint WHERE environment=? AND symbol=?",
                              (self.bot.env, symbol)).fetchone()
        return r[0] if r else None

    def symbols(self):
        seen = [r[0] for r in self.conn.execute("SELECT DISTINCT symbol FROM trades")]
        waiting = [p["symbol"] for p in intents.pending(self.conn, self.bot.env)]
        return list(dict.fromkeys(["BTC/USDT", "ETH/USDT"] + self.bot.watchlist() + seen + waiting))

    def _known_links(self):
        out = {r[0]: "a saved order still being confirmed" for r in
               self.conn.execute("SELECT link FROM order_intents WHERE status='pending'")}
        out.update({r[0]: "a resting stop or target" for r in self.conn.execute("SELECT link FROM protection WHERE status='live'")})
        for r in self.conn.execute("SELECT data FROM demotest WHERE status IN ('buying','protecting','resting','cancelling','selling','attention')"):
            for part in (r[0] or "").split('"'):
                if part.startswith("astra-t-"):
                    out[part] = "an open demo test"
        return out

    def _store(self, symbol, order_id, category, detail):
        now = self.clock()
        self.conn.execute(
            "INSERT INTO recovery_orders(environment, order_id, symbol, category, detail, updated) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(environment, order_id) DO UPDATE SET category=excluded.category, detail=excluded.detail, "
            "updated=excluded.updated", (self.bot.env, order_id, symbol, category, detail, now))

    def scan(self, symbol):
        """Fetch everything first (any failure raises and changes nothing), then store it all in one transaction."""
        env, now = self.bot.env, int(self.clock() * 1000)
        before = self.checkpoint(symbol)
        start = before - OVERLAP if before else now - FIRST_LOOKBACK
        found = self.client.execution_history(symbol, start, now)
        orders = {}
        for e in found:
            orders.setdefault(e.get("orderId") or "", []).append(e)
        known, links = recorded_orders(self.conn, symbol), self._known_links()
        with self.conn:
            for order_id, fills in orders.items():
                if not order_id:
                    for e in fills:
                        self._store(symbol, "noid:" + e.get("exec_id", "?"), "unresolved", "a fill without an order id")
                    continue
                want = known.get(order_id)
                if want:
                    state = fill_state(self.conn, env, order_id, want)
                    if state == "missing":
                        added = sum(_insert(self.conn, env, symbol, e, want["trade_id"]) for e in fills)
                        if fill_state(self.conn, env, order_id, want) == "complete":
                            self._store(symbol, order_id, "recovered" if added else "already", "%s, %d fill(s) added" % (want["side"], added))
                        else:
                            self._store(symbol, order_id, "pending", "%s recorded; some fills not yet available" % want["side"])
                    else:
                        self._store(symbol, order_id, "already", want["side"] + (", fills held as a summary only" if state == "summary" else ""))
                elif self.conn.execute("SELECT 1 FROM exchange_fills WHERE environment=? AND order_id=?", (env, order_id)).fetchone():
                    self._store(symbol, order_id, "already", "fills stored")
                elif fills[0].get("link") in links:
                    self._store(symbol, order_id, "pending", links[fills[0]["link"]])
                else:
                    origin = "made by Astra but in none of its records" if fills[0].get("link", "").startswith("astra-") else "not placed by Astra"
                    self._store(symbol, order_id, "unresolved", "%s %s %.8g, %s. NOT adopted." % (
                        fills[0].get("side", "?"), symbol, sum(e["qty"] for e in fills), origin))
            self.conn.execute("INSERT OR REPLACE INTO recovery_checkpoint(environment, symbol, scanned_to) VALUES(?,?,?)",
                              (env, symbol, now))
        return len(found)

    def backfill(self, limit=5):
        """Orders that have a trade row but lack fills (a crash, or slow fill details), whatever their age in the scan."""
        env, done = self.bot.env, 0
        for order_id, want in recorded_orders(self.conn).items():
            if done >= limit:
                break
            if order_id.startswith("sim-") or fill_state(self.conn, env, order_id, want) != "missing" \
                    or self.clock() - self.asked.get(order_id, 0) < RETRY_FILLS:
                continue
            self.asked[order_id] = self.clock()
            done += 1
            fills = self.client.executions(want["symbol"], order_id)
            with self.conn:
                added = sum(_insert(self.conn, env, want["symbol"], dict(e, orderId=order_id, side=want["side"]), want["trade_id"])
                            for e in fills)
                if fill_state(self.conn, env, order_id, want) == "complete":
                    self._store(want["symbol"], order_id, "recovered", "%s, %d fill(s) added" % (want["side"], added))
                else:
                    self._store(want["symbol"], order_id, "pending", "%s recorded; fills not yet available, retrying" % want["side"])

    def settle(self):
        """Re-judge older pending and unresolved entries, which a later scan window no longer covers."""
        env, known = self.bot.env, recorded_orders(self.conn)
        rows = self.conn.execute("SELECT order_id, symbol, category FROM recovery_orders WHERE environment=? AND category IN "
                                 "('pending','unresolved')", (env,)).fetchall()
        with self.conn:
            for r in rows:
                want = known.get(r["order_id"])
                if want and fill_state(self.conn, env, r["order_id"], want) != "missing":
                    self._store(r["symbol"], r["order_id"], "recovered" if r["category"] == "pending" else "already",
                                want["side"] + " now recorded")

    def run(self):
        """A full pass. Returns the report text."""
        if not self.available():
            return "Recovery needs Bybit demo mode."
        self.last_run = self.clock()
        failed, fills = [], 0
        for symbol in self.symbols():
            try:
                fills += self.scan(symbol)
            except (ExchangeError, sqlite3.Error) as exc:
                failed.append("%s: %s" % (symbol.split("/")[0], str(exc)[:80]))
        try:
            self.backfill(limit=50)
            self.settle()
        except (ExchangeError, sqlite3.Error) as exc:
            failed.append("fill details: %s" % str(exc)[:80])
        return self.report(fills, failed)

    def report(self, fills=0, failed=()):
        env = self.bot.env
        lines = ["🔁 Recovery report (%s UTC)" % time.strftime("%d %b %H:%M", time.gmtime(self.clock())),
                 "Scanned %d coins, %d fills read." % (len(self.symbols()), fills)]
        if failed:
            lines.append("❌ SCAN INCOMPLETE, checkpoint not moved for: " + "; ".join(failed))
        waiting = ["%s %s %s: saved order not confirmed yet" % (p["side"], p["symbol"], (p["order_id"] or "no order id")[-10:])
                   for p in intents.pending(self.conn, env)]
        for key, title in (("recovered", "Recovered"), ("already", "Already recorded"), ("pending", "Pending"), ("unresolved", "Unresolved")):
            rows = self.conn.execute("SELECT * FROM recovery_orders WHERE environment=? AND category=? ORDER BY updated DESC",
                                     (env, key)).fetchall()
            extra = waiting if key == "pending" else []
            lines.append("%s: %d" % (title, len(rows) + len(extra)))
            if key != "already":
                lines += ["  %s %s: %s" % (r["symbol"].split("/")[0], r["order_id"][-10:], r["detail"]) for r in rows[:8]] + \
                         ["  " + w for w in extra[:8]]
        return "\n".join(lines)[-3900:]

    def tick(self):
        if self.available() and self.clock() - self.last_run >= EVERY:
            self.run()
