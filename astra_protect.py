"""Stop-loss and take-profit orders resting ON BYBIT (demo, spot, sell only).

Each open trade gets two spot conditional orders (orderFilter=StopOrder): they do not lock the coins until triggered, so both
can rest for the full quantity. When one fills, Astra records the sale and cancels the other. Astra keeps watching the price
as a second line, but never sells while a Bybit order that could also sell is still live."""
import logging
import time
import uuid
from decimal import Decimal, ROUND_DOWN

import astra_intents as intents
from astra_db import get_state
from astra_exchange import BybitAPIError, ExchangeError

log = logging.getLogger("astra")
PREFIX = "astra-p-"
KINDS = (("stop", "stop_loss", "stop_loss"), ("target", "take_profit", "take_profit"))    # kind, trade column, exit reason
DEAD = ("Cancelled", "Rejected", "Deactivated", "PartiallyFilledCanceled")
RETRY_AFTER = 600
CANCELLING = "cancel requested"      # accepted by Bybit but not yet confirmed: the order may still sell


def round_down(value, step):
    d = Decimal(str(step))
    return format((Decimal(str(value)) / d).to_integral_value(rounding=ROUND_DOWN) * d, "f")


class Protector:
    def __init__(self, broker, clock=time.time):
        self.broker, self.conn, self.client, self.clock = broker, broker.conn, broker.client, clock
        self.swept = set()

    def supported(self):
        return all(hasattr(self.client, n) for n in ("trigger_order", "order_by_link", "cancel_trigger", "open_triggers"))

    def enabled(self):
        return self.supported() and get_state(self.conn, "exchange_stops", "on") == "on"

    def rows(self, trade_id=None, status="live"):
        sql, args = "SELECT * FROM protection WHERE status=? AND environment=?", [status, self.broker.environment]
        if trade_id is not None:
            sql, args = sql + " AND trade_id=?", args + [trade_id]
        return self.conn.execute(sql + " ORDER BY id", args).fetchall()

    def covered(self, trade_id):
        """True when Bybit has accepted a live STOP for this trade."""
        return any(r["kind"] == "stop" and r["order_id"] and r["note"] != CANCELLING for r in self.rows(trade_id))

    def _mark(self, row_id, status, note="", order_id=None):
        with self.conn:
            self.conn.execute("UPDATE protection SET status=?, note=?, order_id=COALESCE(?, order_id), updated=? WHERE id=?",
                              (status, note[:200], order_id, self.clock(), row_id))

    def _cancel(self, row):
        """True only when it is CERTAIN this order can no longer sell anything."""
        try:
            self.client.cancel_trigger(row["symbol"], row["link"])
            info = self.client.order_by_link(row["symbol"], row["link"])      # accepted is not the same as cancelled
            if info and info["status"] in DEAD and info["qty"] <= 0:
                self._mark(row["id"], "cancelled", info["status"])
                return True
            self._mark(row["id"], "live", CANCELLING)
            return False
        except ExchangeError as exc:
            try:
                info = self.client.order_by_link(row["symbol"], row["link"])
            except ExchangeError:
                return False
            if info is None and isinstance(exc, BybitAPIError):
                self._mark(row["id"], "cancelled", "not on Bybit")
                return True
            if info and info["status"] in DEAD and info["qty"] <= 0:
                self._mark(row["id"], "cancelled", info["status"])
                return True
            return False

    def release(self, trade):
        """Called before Astra sells by itself. False means a Bybit order may already be selling: do not sell."""
        safe = True
        for row in self.rows(trade["id"]):
            safe = self._cancel(row) and safe
        return safe

    def _sweep(self, symbol):
        """Once per start: cancel Astra trigger orders Bybit holds that this database does not know (e.g. after a restore)."""
        if symbol in self.swept:
            return
        known = {r[0] for r in self.conn.execute("SELECT link FROM protection WHERE status='live'")}
        for o in self.client.open_triggers(symbol):
            if o["link"].startswith(PREFIX) and o["link"] not in known:
                self.client.cancel_trigger(symbol, o["link"])
        self.swept.add(symbol)

    def sync(self, price_of=None):
        """Bring Bybit and the database into line. Returns (sales [(trade, pnl, reason)], problems [(symbol, text)])."""
        sales, problems = [], []
        if not self.supported():
            return sales, problems
        open_ids = {t["id"]: t for t in self.broker.open_trades()}
        for row in self.rows():
            if not self.conn.execute("SELECT 1 FROM protection WHERE id=? AND status='live'", (row["id"],)).fetchone():
                continue                                          # cancelled a moment ago by its sibling's fill
            try:
                if row["trade_id"] not in open_ids:               # trade already closed: the leftover order must go
                    if not self._cancel(row):
                        info = self.client.order_by_link(row["symbol"], row["link"])
                        if info and info["qty"] > 0:
                            self._mark(row["id"], "sold_after_close", info["status"])
                            problems.append((row["symbol"], "a leftover %s order SOLD %.6g after the position was already closed. "
                                             "Check the Bybit app and /reconcile" % (row["kind"], info["qty"])))
                    continue
                sale = self._check(open_ids[row["trade_id"]], row)
                if sale:
                    sales.append(sale)
                    open_ids = {t["id"]: t for t in self.broker.open_trades()}
            except ExchangeError as exc:
                problems.append((row["symbol"], "could not check Bybit's %s order: %s" % (row["kind"], exc)))
        if not self.enabled():
            for row in self.rows():
                self._cancel(row)
            return sales, problems
        waiting = {p["trade_id"] for p in intents.pending(self.conn, self.broker.environment)}
        for t in open_ids.values():
            if t["id"] in waiting or intents.has_pending(self.conn, self.broker.environment, t["symbol"]):
                continue                                          # a sell of ours is unresolved: add nothing that sells
            try:
                self._sweep(t["symbol"])
                self._ensure(t, price_of)
            except ExchangeError as exc:
                problems.append((t["symbol"], "could not place the stop/target on Bybit: %s" % exc))
        return sales, problems

    def _check(self, t, row):
        info = self.client.order_by_link(row["symbol"], row["link"])
        if info is None:
            if not row["order_id"] and self.clock() - row["created"] > 60:
                self._mark(row["id"], "failed", "never appeared on Bybit")
            return None
        if not row["order_id"]:
            self._mark(row["id"], "live", order_id=info["orderId"])
        if info["status"] == "Filled" or (info["status"] in DEAD and info["qty"] > 0):
            execs = self.broker.confirm_order(row["symbol"], "Sell", info["orderId"], expected=info["qty"])
            if not execs:
                return None                                       # fills not visible yet; look again next round
            reason = dict((k, r) for k, _, r in KINDS)[row["kind"]]
            pnl = self.broker._record_sell(t, row["trigger"], reason, info["orderId"], execs, 0, float(row["qty"]))
            self._mark(row["id"], "filled", info["status"])
            for other in self.rows(t["id"]):
                self._cancel(other)
            return (t, pnl, reason)
        if info["status"] in DEAD:
            status = "cancelled" if row["note"] == CANCELLING else "failed"
            self._mark(row["id"], status, "Bybit: " + info["status"])
        return None

    def _ensure(self, t, price_of):
        rules = self.client.instrument_rules(t["symbol"])
        qty = round_down(t["qty"], rules["step"])
        if float(qty) <= 0 or float(qty) < rules["min_qty"]:
            raise ExchangeError("the position is below Bybit's minimum order size")
        for r in self.rows(t["id"]):
            if r["note"] == CANCELLING and not self._cancel(r):
                return                                            # never add an order while an old one may still sell
        price = price_of(t["symbol"]) if price_of else None
        for kind, column, _ in KINDS:
            trigger = round_down(t[column], rules.get("tick") or "0.00000001")
            have = [r for r in self.rows(t["id"]) if r["kind"] == kind]
            if have and abs(float(have[0]["qty"]) - float(qty)) < 1e-12 and abs(have[0]["trigger"] - float(trigger)) < 1e-12:
                continue
            if have and not self._cancel(have[0]):
                continue
            if price is not None and (price <= float(trigger) if kind == "stop" else price >= float(trigger)):
                continue                                          # already past the level: Astra's own check sells now
            last = self.conn.execute("SELECT updated FROM protection WHERE trade_id=? AND kind=? AND status='failed' "
                                     "ORDER BY id DESC LIMIT 1", (t["id"], kind)).fetchone()
            if last and self.clock() - last[0] < RETRY_AFTER:
                continue
            link = PREFIX + uuid.uuid4().hex[:20]
            with self.conn:                                       # written down BEFORE it is sent
                cur = self.conn.execute(
                    "INSERT INTO protection(trade_id, environment, symbol, kind, link, trigger, qty, status, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,'live',?,?)", (t["id"], self.broker.environment, t["symbol"], kind, link,
                                                         float(trigger), float(qty), self.clock(), self.clock()))
            try:
                order_id = self.client.trigger_order(t["symbol"], qty, trigger, link)
            except BybitAPIError as exc:                          # refused: nothing rests on Bybit
                self._mark(cur.lastrowid, "failed", str(exc))
                raise
            self._mark(cur.lastrowid, "live", order_id=order_id)  # a timeout instead leaves it to be looked up next round

    def describe(self):
        lines = ["🛡 Protection on Bybit: %s" % ("ON" if self.enabled() else "OFF")]
        trades = self.broker.open_trades()
        for t in trades:
            parts = []
            for kind, column, _ in KINDS:
                live = [r for r in self.rows(t["id"]) if r["kind"] == kind and r["order_id"]]
                if live:
                    try:
                        info = self.client.order_by_link(t["symbol"], live[0]["link"])
                        state = info["status"] if info else "not found"
                    except ExchangeError:
                        state = "unreadable"
                    mark = "⏳ cancel not confirmed" if live[0]["note"] == CANCELLING else "✅"
                    parts.append("%s %.6g %s (%s)" % (kind, live[0]["trigger"], mark, state))
                else:
                    bad = self.conn.execute("SELECT note FROM protection WHERE trade_id=? AND kind=? AND status='failed' "
                                            "ORDER BY id DESC LIMIT 1", (t["id"], kind)).fetchone()
                    parts.append("%s %.6g ⚠️ NOT on Bybit%s" % (kind, t[column], " - " + bad[0] if bad else ""))
            lines.append("%s: %s" % (t["symbol"], " | ".join(parts)))
        if not trades:
            lines.append("No open positions.")
        lines.append("Astra also watches prices as a backup. /protect off removes the Bybit orders.")
        return "\n".join(lines)
