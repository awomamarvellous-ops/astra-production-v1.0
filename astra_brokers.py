"""Layer 6: execution. SimBroker = Astra's own simulation. DemoBroker = Bybit demo account.
Both expose the same methods, so strategies and risk rules never know which one is in use."""
import logging
import time
from datetime import datetime, timezone
from decimal import Decimal

import astra_accounting
import astra_intents as intents
from astra_protect import Protector
import astra_ledger as led
from astra_data import record_order
from astra_db import get_state, set_state
from astra_exchange import BybitAPIError, ExchangeError, new_link_id
from astra_strategies import Signal

log = logging.getLogger("astra")

START_CASH = 10000.0
FEE = 0.001
SLIP = 0.0005


CONFIRM_TRIES = 18
FILL_TOLERANCE = 0.999
ENTRIES_OFF = "strategy entries are switched off (unvalidated strategies)"
TERMINAL = ("Filled", "PartiallyFilledCanceled", "Cancelled", "Rejected", "Deactivated")


class FillUncertain(ExchangeError):
    """An order reached the exchange but its fill could not be confirmed (yet). The bot records it as pending and keeps
    checking, so nothing is lost."""

    def __init__(self, message, order_id=None, link=None):
        super().__init__(message)
        self.order_id, self.link = order_id, link
        self.trade_id = None
        self.reason = ""


def floor_to_step(value, step):
    d, s = Decimal(str(value)), Decimal(str(step))
    return (d // s) * s if s > 0 else d


def fmt_decimal(d):
    return format(d.normalize(), "f")


class BrokerBase:
    allow_strategy_entries = True         # the bot sets this from Settings.strategy_entries
    environment = "base"

    def __init__(self, conn, strategy_version):
        self.conn = conn
        self.version = strategy_version
        self.last_error = ""

    def _insert_trade(self, signal, signal_id, qty, entry_price, fee, order_id=None):
        cur = self.conn.execute(
            "INSERT INTO trades(signal_id, symbol, environment, strategy_version, strategy, side, qty, "
            "entry_price, stop_loss, take_profit, expected_entry, fees, slippage, entry_order_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (signal_id, signal.symbol, self.environment, self.version,
             getattr(signal, "strategy", "trend_momentum"), "buy", qty, entry_price,
             signal.stop_loss, signal.take_profit, signal.entry, fee, (entry_price - signal.entry) * qty, order_id))
        self.conn.commit()
        return cur.lastrowid

    def _finalize_close(self, t, fill, fee_close, reason, proceeds=None, order_id=None):
        qty = t["qty"]
        proceeds = fill * qty if proceeds is None else proceeds
        total_fees = t["fees"] + fee_close
        pnl = proceeds - fee_close - (t["entry_price"] * qty + t["fees"])
        risk_amount = qty * (t["entry_price"] - t["stop_loss"])
        r_mult = pnl / risk_amount if risk_amount > 0 else 0.0
        self.conn.execute(
            "UPDATE trades SET exit_price=?, closed_at=datetime('now'), exit_reason=?, fees=?, pnl=?, "
            "r_multiple=?, status='closed', exit_order_id=? WHERE id=?",
            (fill, reason, total_fees, pnl, r_mult, order_id, t["id"]))
        self.conn.commit()
        return pnl

    def open_trades(self):
        return self.conn.execute(
            "SELECT * FROM trades WHERE status='open' AND environment=?", (self.environment,)).fetchall()

    def check_exits(self, symbol, candle):
        """Close trades whose stop or target was touched. If both touched, assume the stop hit first."""
        closed = []
        for t in [r for r in self.open_trades() if r["symbol"] == symbol]:
            if candle["low"] <= t["stop_loss"]:
                closed.append((t["id"], self.close_trade(t["id"], t["stop_loss"], "stop_loss"), "stop_loss"))
            elif candle["high"] >= t["take_profit"]:
                closed.append((t["id"], self.close_trade(t["id"], t["take_profit"], "take_profit"), "take_profit"))
        return closed


class SimBroker(BrokerBase):
    environment = "simulation"
    label = "simulation on live prices"

    def __init__(self, conn, strategy_version):
        super().__init__(conn, strategy_version)
        if get_state(conn, "sim_cash") is None:
            set_state(conn, "sim_cash", repr(START_CASH))
        if not led.has_opening(conn, self.environment):
            holdings = {"USDT": (self.cash(), self.cash())}
            for t in self.open_trades():
                base = t["symbol"].split("/")[0]
                q, v = holdings.get(base, (0.0, 0.0))
                holdings[base] = (q + t["qty"], v + t["qty"] * t["entry_price"])
            led.post_opening(conn, self.environment, holdings)

    def start_equity(self):
        return START_CASH

    def cash(self):
        return float(get_state(self.conn, "sim_cash"))

    def _set_cash(self, value):
        set_state(self.conn, "sim_cash", repr(value))

    def open_position(self, signal, qty, signal_id=None):
        if not self.allow_strategy_entries and signal.strategy != "test":
            self.last_error = ENTRIES_OFF
            return None
        if qty <= 0:
            self.last_error = "position size is zero"
            return None
        fill = signal.entry * (1 + SLIP)
        fee = fill * qty * FEE
        cost = fill * qty + fee
        if cost > self.cash():
            self.last_error = "not enough cash"
            return None
        tid = self._insert_trade(signal, signal_id, qty, fill, fee)
        self._set_cash(self.cash() - cost)
        astra_accounting.record_fills(self.conn, self.environment, signal.symbol, "Buy", "sim-%d" % tid, "",
                                      [{"qty": qty, "price": fill, "fee": fee, "fee_coin": "USDT", "exec_id": "sim-%d-buy" % tid}], tid)
        led.post_buy(self.conn, self.environment, signal.symbol, qty, fill, 0.0, fee, trade_id=tid)
        record_order(self.conn, self.environment, signal.symbol, "Buy", getattr(signal, "strategy", ""), qty,
                     signal.entry, qty, fill, fee, 0, "filled", trade_id=tid)
        return tid

    def close_trade(self, trade_id, price, reason):
        t = self.conn.execute(
            "SELECT * FROM trades WHERE id=? AND status='open' AND environment=?",
            (trade_id, self.environment)).fetchone()
        if t is None:
            return None
        fill = price if reason == "take_profit" else price * (1 - SLIP)
        fee = fill * t["qty"] * FEE
        pnl = self._finalize_close(t, fill, fee, reason)
        self._set_cash(self.cash() + fill * t["qty"] - fee)
        astra_accounting.record_fills(self.conn, self.environment, t["symbol"], "Sell", "sim-%d" % t["id"], "",
                                      [{"qty": t["qty"], "price": fill, "fee": fee, "fee_coin": "USDT",
                                        "exec_id": "sim-%d-sell" % t["id"]}], t["id"])
        led.post_sell(self.conn, self.environment, t["symbol"], t["qty"], fill, 0.0, fee, trade_id=t["id"])
        record_order(self.conn, self.environment, t["symbol"], "Sell", t["strategy"], t["qty"], price, t["qty"],
                     fill, fee, 0, "filled", trade_id=t["id"], note=reason)
        return pnl

    def equity(self, prices):
        total = self.cash()
        for t in self.open_trades():
            total += t["qty"] * prices.get(t["symbol"], t["entry_price"])
        return total


class DemoBroker(BrokerBase):
    environment = "exchange_demo"
    label = "Bybit demo account"

    def __init__(self, conn, strategy_version, client, sleep=time.sleep, guard=None, book=None,
                 max_spread_pct=0.30, max_slippage_pct=0.30):
        super().__init__(conn, strategy_version)
        self.book, self.max_spread_pct, self.max_slippage_pct = book, max_spread_pct, max_slippage_pct
        self.client = client
        self.sleep = sleep
        self.guard = guard
        self.require_accounting = False          # the bot switches this on once the ledger can be trusted
        self.protector = Protector(self)
        if get_state(conn, "demo_start_equity") is None:
            try:
                set_state(conn, "demo_start_equity", repr(client.total_equity()))
            except ExchangeError as exc:
                log.warning("Could not read starting demo equity yet: %s", exc)

    def start_equity(self):
        """Balance the demo account started with. An empty account (0) is not a usable baseline,
        so the first time funds are present, that balance becomes the baseline."""
        value = get_state(self.conn, "demo_start_equity")
        if value is None or float(value) <= 0:
            try:
                current = self.client.total_equity()
            except ExchangeError:
                return float(value) if value is not None and float(value) > 0 else START_CASH
            if current > 0:
                set_state(self.conn, "demo_start_equity", repr(current))
                return current
            return START_CASH
        return float(value)

    def cash(self):
        return self.client.coin_balance("USDT")

    def equity(self, prices):
        value = self.client.total_equity()               # raises ExchangeError: never guess equity without the cash
        if value <= 0 and self.open_trades():
            raise ExchangeError("Bybit returned no equity although trades are open")
        return value

    def liquidity_problem(self, symbol, usd):
        """Why a market BUY of this size should not be sent, or ''. Entries only: exits are never blocked."""
        if self.book is None:
            return ""
        try:
            b = self.book(symbol, usd)
        except ExchangeError as exc:
            return "order book could not be read (%s)" % exc
        if not b["complete"]:
            return "order book too thin for a $%.0f order" % usd
        if b["spread_pct"] > self.max_spread_pct:
            return "spread %.2f%% is above the %.2f%% limit" % (b["spread_pct"], self.max_spread_pct)
        if b["slippage_pct"] > self.max_slippage_pct:
            return "estimated slippage %.2f%% is above the %.2f%% limit" % (b["slippage_pct"], self.max_slippage_pct)
        return ""

    def order_dead(self, symbol, order_id):
        """True only when Bybit says the order is finished and nothing was executed."""
        if not hasattr(self.client, "order_summary"):
            return False
        try:
            s = self.client.order_summary(symbol, order_id)
        except ExchangeError:
            return False
        return bool(s) and s.get("status") in TERMINAL and s["qty"] <= 0

    def _place_and_confirm(self, symbol, side, qty_str, **context):
        """Place a market order and wait for its fills. Returns (order_id, executions)."""
        if intents.has_pending(self.conn, self.environment, symbol):
            raise ExchangeError("an earlier %s order is still unresolved; not sending another" % symbol)
        link = new_link_id()
        intents.begin(self.conn, self.environment, link, symbol, side, float(qty_str), **context)
        try:
            order_id = self.client.market_order(symbol, side, qty_str, link)
        except BybitAPIError as exc:                  # Bybit answered and refused: nothing was placed
            intents.fail(self.conn, link, str(exc))
            raise
        except ExchangeError as exc:  # network trouble: did the order go through?
            try:
                order_id = self.client.find_order(symbol, link)
            except ExchangeError:
                raise FillUncertain("order may have been placed but could not be checked: %s" % exc, None, link)
            if order_id is None:                      # not visible yet is NOT proof that it was never placed
                raise FillUncertain("the connection failed and Bybit does not show the order yet: %s" % exc, None, link)
        intents.set_order(self.conn, link, order_id)
        for i in range(CONFIRM_TRIES):                        # about 40 seconds, backing off: Bybit's fill list can lag
            execs = self.confirm_order(symbol, side, order_id, use_summary=i >= 3, expected=float(qty_str))
            if execs:
                return order_id, execs
            self.sleep(min(0.8 + 0.25 * i, 3.0))
        raise FillUncertain("order %s was placed but its fill could not be confirmed yet" % order_id, order_id, link)

    def confirm_order(self, symbol, side, order_id, use_summary=True, expected=None):
        """The COMPLETE fills of one order, or [] if they cannot be established yet. A fill list that covers only part of
        the order is not accepted until Bybit says the order is finished and the list matches what it executed."""
        base, quote = symbol.split("/")
        try:
            execs = self.client.executions(symbol, order_id)
        except ExchangeError:
            execs = []
        got = sum(e["qty"] for e in execs)
        if execs and expected and got >= expected * FILL_TOLERANCE:
            return execs
        if not hasattr(self.client, "order_summary"):
            return execs if not expected else []
        if not use_summary:
            return []
        try:
            s = self.client.order_summary(symbol, order_id)
        except ExchangeError:
            return []
        if not s or s.get("status") not in TERMINAL or s["qty"] <= 0:
            return []
        if execs and got >= s["qty"] * FILL_TOLERANCE:
            return execs
        if s["avg"] <= 0:
            return []
        return [{"qty": s["qty"], "price": s["avg"], "fee": s["fee"], "fee_coin": base if side == "Buy" else quote,
                 "exec_id": "%s-summary" % order_id, "time": int(time.time() * 1000)}]

    def open_position(self, signal, qty, signal_id=None):
        if not self.allow_strategy_entries and signal.strategy != "test":
            self.last_error = ENTRIES_OFF
            return None
        base, quote = signal.symbol.split("/")
        if self.require_accounting and not led.has_opening(self.conn, self.environment):
            self.last_error = "accounting is not ready yet (no opening balance recorded)"
            return None
        if self.guard is not None:
            ok, why = self.guard.can_open()
            if not ok:
                self.last_error = why
                return None
        try:
            rules = self.client.instrument_rules(signal.symbol)
            q = floor_to_step(qty, rules["step"])
            if float(q) < rules["min_qty"] or float(q) * signal.entry < rules["min_amt"]:
                self.last_error = "order below the exchange minimum size"
                return None
            started = time.time()
            why = self.liquidity_problem(signal.symbol, float(q) * signal.entry)
            if why:
                self.last_error = why
                return None
            order_id, execs = self._place_and_confirm(signal.symbol, "Buy", fmt_decimal(q), expected=signal.entry,
                                                      signal_id=signal_id, signal=signal)
            latency = int((time.time() - started) * 1000)
        except FillUncertain as exc:
            record_order(self.conn, self.environment, signal.symbol, "Buy", getattr(signal, "strategy", ""), float(q),
                         signal.entry, 0.0, 0.0, 0.0, 0, "uncertain", note=str(exc))
            raise
        except ExchangeError as exc:
            self.last_error = str(exc)
            record_order(self.conn, self.environment, signal.symbol, "Buy", getattr(signal, "strategy", ""), qty,
                         signal.entry, 0.0, 0.0, 0.0, 0, "rejected", note=str(exc))
            return None
        return self._record_buy(signal, signal_id, float(q), order_id, execs, latency)

    def _record_buy(self, signal, signal_id, requested_qty, order_id, execs, latency=0, post_ledger=True):
        base, quote = signal.symbol.split("/")
        got = sum(e["qty"] for e in execs)
        avg = sum(e["qty"] * e["price"] for e in execs) / got
        fee_base = sum(e["fee"] for e in execs if e["fee_coin"] == base)
        fee_quote = sum(e["fee"] for e in execs if e["fee_coin"] != base)
        net_qty = got - fee_base
        fee_value = fee_base * avg + fee_quote
        tid = self._insert_trade(signal, signal_id, net_qty, avg, fee_value, order_id)
        astra_accounting.record_fills(self.conn, self.environment, signal.symbol, "Buy", order_id, "", execs, tid)
        if post_ledger:
            led.post_buy(self.conn, self.environment, signal.symbol, got, avg, fee_base, fee_quote, trade_id=tid, order_id=order_id)
        record_order(self.conn, self.environment, signal.symbol, "Buy", getattr(signal, "strategy", ""), requested_qty,
                     signal.entry, got, avg, fee_value, latency, "filled" if got >= requested_qty * 0.99 else "partial",
                     trade_id=tid, order_id=order_id)
        intents.done(self.conn, order_id, avg, got, latency)
        return tid

    def confirm_buy(self, signal, signal_id, order_id, requested_qty):
        """Late confirmation of a buy that was placed earlier. Never records the same order twice."""
        existing = self.conn.execute("SELECT id FROM trades WHERE entry_order_id=?", (order_id,)).fetchone()
        if existing:
            return existing["id"]
        execs = self.confirm_order(signal.symbol, "Buy", order_id, expected=requested_qty)
        return self._record_buy(signal, signal_id, requested_qty, order_id, execs) if execs else None

    def adopt_buy(self, cand, signal_id=None, post_ledger=False):
        """Takes over a buy Astra placed earlier but never recorded, using the levels Astra had chosen for it."""
        sig = Signal(cand["symbol"], "1h", 0.0, cand["price"], cand["stop"], cand["target"], 2.0, "adopted",
                     "adopted: " + cand["source"], True, "", cand["strategy"])
        execs = [{"qty": cand["qty_gross"], "price": cand["price"], "fee": cand["fee"], "fee_coin": cand["fee_coin"],
                  "exec_id": cand.get("exec_id") or "%s-adopted" % cand["order_id"], "time": cand["time_ms"]}]
        tid = self._record_buy(sig, signal_id, cand["qty_gross"], cand["order_id"], execs, post_ledger=post_ledger)
        stamp = datetime.fromtimestamp(cand["time_ms"] / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE trades SET opened_at=? WHERE id=?", (stamp, tid))
        self.conn.commit()
        return tid

    def close_trade(self, trade_id, price, reason):
        t = self.conn.execute(
            "SELECT * FROM trades WHERE id=? AND status='open' AND environment=?",
            (trade_id, self.environment)).fetchone()
        if t is None:
            return None
        base, quote = t["symbol"].split("/")
        if self.guard is not None:
            ok, why = self.guard.can_close()
            if not ok:
                raise ExchangeError(why)
        rules = self.client.instrument_rules(t["symbol"])
        q = floor_to_step(t["qty"], rules["step"])
        if float(q) < rules["min_qty"]:
            raise ExchangeError("remaining %s amount is below the exchange minimum; close it in the Bybit app" % base)
        if not self.protector.release(t):
            raise ExchangeError("Bybit's own stop or target for %s may already be selling; Astra will record it, not sell again" % base)
        started = time.time()
        try:
            order_id, execs = self._place_and_confirm(t["symbol"], "Sell", fmt_decimal(q), expected=price,
                                                      trade_id=t["id"], reason=reason)
        except FillUncertain as exc:
            exc.trade_id, exc.reason = t["id"], reason
            raise
        return self._record_sell(t, price, reason, order_id, execs, int((time.time() - started) * 1000), float(q))

    def _still_sellable(self, symbol, qty, price):
        """Is what is left a real position, or only rounding dust below the exchange minimum?"""
        if qty <= 0:
            return False
        try:
            rules = self.client.instrument_rules(symbol)
        except ExchangeError:
            return True                                  # unknown: keep it open rather than lose track of coins
        q = float(floor_to_step(qty, rules["step"]))
        return q > 0 and q >= rules["min_qty"] and q * price >= rules["min_amt"]

    def _record_partial(self, t, sold, avg, fee_close, reason, order_id):
        """Books only the sold part as its own closed row and leaves the rest open with its stop and target."""
        share = sold / t["qty"]
        entry_fee = t["fees"] * share
        pnl = sold * avg - fee_close - (t["entry_price"] * sold + entry_fee)
        risk = sold * (t["entry_price"] - t["stop_loss"])
        with self.conn:                                  # both rows change together or not at all
            self.conn.execute(
                "INSERT INTO trades(signal_id, symbol, environment, strategy_version, strategy, side, qty, entry_price, "
                "stop_loss, take_profit, expected_entry, opened_at, exit_price, closed_at, exit_reason, fees, slippage, pnl, "
                "r_multiple, status, entry_order_id, exit_order_id, parent_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'),"
                "?,?,?,?,?,'closed',?,?,?)",
                (t["signal_id"], t["symbol"], t["environment"], t["strategy_version"], t["strategy"], t["side"], sold,
                 t["entry_price"], t["stop_loss"], t["take_profit"], t["expected_entry"], t["opened_at"], avg, reason,
                 entry_fee + fee_close, t["slippage"] * share, pnl, pnl / risk if risk > 0 else 0.0,
                 t["entry_order_id"], order_id, t["id"]))
            self.conn.execute("UPDATE trades SET qty=?, fees=?, slippage=? WHERE id=?",
                              (t["qty"] - sold, t["fees"] - entry_fee, t["slippage"] * (1 - share), t["id"]))
        return pnl

    def confirm_sell(self, trade_id, order_id, reason):
        t = self.conn.execute("SELECT * FROM trades WHERE id=? AND status='open' AND environment=?",
                              (trade_id, self.environment)).fetchone()
        if t is None or self.conn.execute("SELECT 1 FROM trades WHERE exit_order_id=?", (order_id,)).fetchone():
            return None
        execs = self.confirm_order(t["symbol"], "Sell", order_id, expected=t["qty"])
        return self._record_sell(t, t["entry_price"], reason, order_id, execs, 0, t["qty"]) if execs else None

    def _record_sell(self, t, price, reason, order_id, execs, latency, requested_qty):
        base, quote = t["symbol"].split("/")
        q = requested_qty
        sold = sum(e["qty"] for e in execs)
        avg = sum(e["qty"] * e["price"] for e in execs) / sold
        fee = sum(e["fee"] for e in execs if e["fee_coin"] != base) + \
            sum(e["fee"] for e in execs if e["fee_coin"] == base) * avg
        record_order(self.conn, self.environment, t["symbol"], "Sell", t["strategy"], float(q), price, sold, avg, fee,
                     latency, "filled" if sold >= float(q) * 0.99 else "partial", trade_id=t["id"], order_id=order_id, note=reason)
        left = t["qty"] - sold
        if self._still_sellable(t["symbol"], left, avg):
            pnl = self._record_partial(t, sold, avg, fee, reason, order_id)
        else:
            pnl = self._finalize_close(t, avg, fee, reason, proceeds=sold * avg, order_id=order_id)
        astra_accounting.record_fills(self.conn, self.environment, t["symbol"], "Sell", order_id, "", execs, t["id"])
        led.post_sell(self.conn, self.environment, t["symbol"], sold, avg,
                      sum(e["fee"] for e in execs if e["fee_coin"] == base),
                      sum(e["fee"] for e in execs if e["fee_coin"] != base), trade_id=t["id"], order_id=order_id)
        intents.done(self.conn, order_id, avg, sold, latency)
        return pnl
