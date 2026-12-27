"""Phase A step 2: a confirmed, strictly limited execution test on Bybit DEMO SPOT.

Nothing here buys except `confirm`, which needs a one-use button. Each session rests ONE order on Bybit (a stop or a
target, never both). Test trades are kept in environment 'demo_test', so ordinary protection, backup selling, limits and
reports never touch them. A result counts only when it was observed on Bybit."""
import json
import logging
import math
import secrets
import time

from astra_config import VERSION
from astra_db import get_state, set_state
from astra_exchange import BybitAPIError, ExchangeError
from astra_protect import round_down, DEAD
from astra_strategies import Signal

log = logging.getLogger("astra")
SYMBOLS = ("BTC/USDT", "ETH/USDT")
MAX_USDT, DAY_SESSIONS, DAY_USDT, MAX_ORDERS = 20.0, 4, 80.0, 4
PREFIX = "astra-t-"
NEAR = 0.002                        # the order rests 0.2% from the price
OPEN_STATES = ("awaiting", "buying", "protecting", "resting", "cancelling", "selling", "attention")


def round_up(value, step):
    down = float(round_down(value, step))
    return round_down(down + float(step) * 1.0001, step) if value - down > float(step) * 1e-6 else round_down(value, step)


class DemoTest:
    def __init__(self, bot, clock=time.time):
        self.bot, self.conn, self.broker, self.clock = bot, bot.conn, bot.broker, clock
        self.client = getattr(bot.broker, "client", None)
        for row in self.all("awaiting"):                     # a restart cancels a waiting confirmation
            self.save(row, "expired", "restart before confirmation")
        for row in self.all(*OPEN_STATES):
            self.note(row, "bot restarted while the session was %s" % row["status"])

    # ----- storage -----
    def all(self, *states):
        marks = ",".join("?" * len(states))
        return [dict(r) for r in self.conn.execute("SELECT * FROM demotest WHERE status IN (%s) ORDER BY id" % marks, states)]

    def active(self):
        rows = self.all(*OPEN_STATES)
        return rows[0] if rows else None

    def save(self, row, status=None, why=None, **fields):
        if status:
            fields["status"] = status
        data = json.loads(row.get("data") or "{}")
        for k in list(fields):
            if k not in ("status", "token", "trade_id", "link", "data"):
                data[k] = fields.pop(k)
        fields["data"] = json.dumps(data)
        with self.conn:
            self.conn.execute("UPDATE demotest SET %s WHERE id=?" % ",".join(k + "=?" for k in fields),
                              list(fields.values()) + [row["id"]])
        row.update(fields)
        if why:
            self.note(row, why)

    def note(self, row, text):
        with self.conn:
            self.conn.execute("INSERT INTO demotest_events(session, at, text) VALUES(?,?,?)", (row["id"], self.clock(), text[:300]))

    def get(self, row, key, default=None):
        return json.loads(row.get("data") or "{}").get(key, default)

    def alert(self, row, text):
        self.note(row, "ALERT " + text)
        self.bot.say("⚠️ DEMO TEST #%d %s: %s" % (row["id"], row["symbol"], text))

    # ----- guards -----
    def unavailable(self):
        if self.broker.environment != "exchange_demo" or self.client is None or not hasattr(self.client, "trigger_order"):
            return "Demo tests need ASTRA_ENV=exchange_demo (Bybit demo)."
        if not self.bot.guard.verify():
            return "Demo account not verified: %s" % self.bot.guard.detail
        ok, why = self.bot.guard.can_open()
        return "" if ok else why

    def request(self, kind, symbol):
        """Show what would happen and offer the one-use confirmation. Sends nothing to Bybit."""
        why = self.unavailable()
        if why:
            return why
        if symbol not in SYMBOLS:
            return "Only BTC or ETH can be tested."
        if self.bot.halted():
            return "Emergency stop is on: no test buys."
        if self.active():
            return "Test #%d is still open. See /demotest." % self.active()["id"]
        if any(t["symbol"] == symbol for t in self.broker.open_trades()):
            return "%s has an open position. Test the other coin." % symbol
        today = [r for r in self.all("passed", "failed", "attention") if r["created"] > self.clock() - 86400]
        if len(today) >= DAY_SESSIONS or len(today) * MAX_USDT + MAX_USDT > DAY_USDT:
            return "Daily limit reached (%d sessions, $%.0f)." % (DAY_SESSIONS, DAY_USDT)
        try:
            found = self.recover(symbol)
            if found:
                return found
            if self.client.open_orders(symbol) or self.client.open_triggers(symbol):
                return "Bybit already has a resting order in %s. Test the other coin or clear it first." % symbol
            rules, price = self.client.instrument_rules(symbol), self.bot.market.get_price(symbol)
            qty = round_down(MAX_USDT * 0.99 / price, rules["step"])
            sellable = float(round_down(float(qty) * 0.999, rules["step"]))
            if sellable < rules["min_qty"] or sellable * price * 0.97 < rules["min_amt"]:
                return "Bybit's minimum for %s does not fit inside $%.0f." % (symbol, MAX_USDT)
            if self.client.coin_balance("USDT") < MAX_USDT:
                return "Less than $%.0f free USDT." % MAX_USDT
        except ExchangeError as exc:
            return "Could not check Bybit: %s" % exc
        token = secrets.token_hex(6)
        with self.conn:
            cur = self.conn.execute("INSERT INTO demotest(symbol, kind, status, token, created, data) VALUES(?,?,'awaiting',?,?,?)",
                                    (symbol, kind, token, self.clock(), json.dumps({"version": VERSION})))
        self.bot.say("🧪 Demo Spot test #%d\nBuy about $%.2f of %s (%s), then rest ONE %s order 0.2%% %s the price on Bybit.\n"
                     "%s\nThe button works once, for 60 seconds." % (
                         cur.lastrowid, float(qty) * price, symbol, qty, kind, "below" if kind == "stop" else "above",
                         "There is no target order; ASTRA will not sell by itself." if kind == "stop" else
                         "There is NO stop: at most about $20 of demo money is exposed."),
                     [[{"text": "✅ Yes, buy and test", "callback_data": "yes:demobuy:%s" % token}]])

    # ----- the only buy -----
    def confirm(self, token):
        with self.conn:                                      # consuming the token is one atomic step
            changed = self.conn.execute("UPDATE demotest SET status='buying', token='' WHERE token=? AND token!='' AND "
                                        "status='awaiting' AND created>?", (token, self.clock() - 60)).rowcount
        if not changed:
            return "That confirmation is no longer valid. Nothing was bought."
        row = self.all("buying")[0]
        why = self.unavailable() or ("emergency stop is on" if self.bot.halted() else "")
        if why:
            self.save(row, "expired", why)
            return "Nothing was bought: %s" % why
        try:
            symbol, coin = row["symbol"], row["symbol"].split("/")[0]
            rules, price = self.client.instrument_rules(symbol), self.bot.market.get_price(symbol)
            qty = round_down(MAX_USDT * 0.99 / price, rules["step"])
            link = PREFIX + "%d-buy-%s" % (row["id"], secrets.token_hex(4))
            self.save(row, buy_link=link, before=self.client.coin_balance(coin), asked=float(qty), orders=1,
                      sent=self.clock(), why="buy intent saved before sending (%s)" % link)
        except ExchangeError as exc:
            self.save(row, "expired", "could not prepare: %s" % exc)
            return "Nothing was bought: %s" % exc
        try:
            self.client.market_order(row["symbol"], "Buy", qty, link)
        except BybitAPIError as exc:
            self.save(row, "failed", "Bybit refused the buy: %s" % exc)
            return "Bybit refused the buy. Nothing was bought."
        except ExchangeError as exc:
            self.note(row, "no reply to the buy (%s); looking it up, never resending" % exc)
        self.tick()

    # ----- progress: lookups, one protective order, recording. Never buys. -----
    def tick(self):
        row = self.active()
        if not row or row["status"] == "awaiting":
            if row and self.clock() - row["created"] > 60:
                self.save(row, "expired", "not confirmed in time")
            return
        try:
            getattr(self, "_" + row["status"], lambda r: None)(row)
        except ExchangeError as exc:
            self.note(row, "could not reach Bybit: %s" % exc)

    def _buying(self, row):
        order_id = self.client.find_order(row["symbol"], self.get(row, "buy_link"))
        if not order_id:
            checks = self.get(row, "checks", 0) + 1
            self.save(row, checks=checks)
            if checks >= 5 and self.clock() - self.get(row, "sent") > 600:
                self.save(row, "failed", "buy never appeared on Bybit after 5 checks over 10 minutes")
            return
        execs = self.broker.confirm_order(row["symbol"], "Buy", order_id, expected=self.get(row, "asked"))
        if not execs:
            return
        symbol, coin = row["symbol"], row["symbol"].split("/")[0]
        rules = self.client.instrument_rules(symbol)
        gross = sum(e["qty"] for e in execs)
        avg = sum(e["qty"] * e["price"] for e in execs) / gross
        net = gross - sum(e["fee"] for e in execs if e["fee_coin"] == coin)
        gained = self.client.coin_balance(coin) - self.get(row, "before")
        sig = Signal(symbol, "1h", 0.0, avg, avg * 0.97, avg * 1.03, 1.0, "test", "demo test", True, "", "demotest")
        tid = self.broker._record_buy(sig, None, self.get(row, "asked"), order_id, execs)
        with self.conn:
            self.conn.execute("UPDATE trades SET environment='demo_test' WHERE id=?", (tid,))
        self.save(row, "protecting", "bought on Bybit: order %s, net %.8g, wallet +%.8g" % (order_id, net, gained),
                  trade_id=tid, buy_order=order_id, net=net, sold=0.0, price=avg,
                  fills=[[e["exec_id"], e["qty"], e["price"], e["fee"], e["fee_coin"]] for e in execs])
        if abs(gained - net) > float(rules["step"]):
            self.save(row, "attention")
            return self.alert(row, "the wallet rose by %.8g but the fills say %.8g. No order placed. Check Bybit, then "
                                   "/demotest cleanup." % (gained, net))
        self._protecting(row)

    def _remaining(self, row):
        return self.get(row, "net") - self.get(row, "sold")

    def _protecting(self, row):
        symbol, kind, link = row["symbol"], row["kind"], self.get(row, "trigger_link")
        rules = self.client.instrument_rules(symbol)
        if link:
            info = self.client.order_by_link(symbol, link)
            want_qty, want = self.get(row, "qty"), self.get(row, "trigger")
            if info and info["status"] == "Untriggered" and info.get("side") == "Sell" \
                    and abs(info.get("order_qty", 0) - want_qty) < 1e-9 and abs(info.get("trigger", 0) - want) < 1e-9:
                self.save(row, "resting", "VERIFIED on Bybit: %s order %s Untriggered, qty %.8g at %.8g" % (
                    kind, info["orderId"], want_qty, want), trigger_order=info["orderId"])
                return self.bot.say("🧪 Test #%d: %s order verified on Bybit at %.8g. Now waiting for the price." % (row["id"], kind, want))
            if info and info["status"] in ("Filled", "PartiallyFilledCanceled") and info["qty"] > 0:
                return self.save(row, "resting")
            if self.clock() - self.get(row, "placed") > 30:
                self.save(row, "attention")
                self.alert(row, "UNPROTECTED: the %s order could not be verified (%s). Send /demotest cleanup." % (
                    kind, info["status"] if info else "not found"))
            return
        qty = round_down(self._remaining(row), rules["step"])
        price = self.bot.market.get_price(symbol)
        trigger = (round_down(self.get(row, "price") * (1 - NEAR), rules.get("tick") or "0.00000001") if kind == "stop" else
                   round_up(self.get(row, "price") * (1 + NEAR), rules.get("tick") or "0.00000001"))
        past = price <= float(trigger) if kind == "stop" else price >= float(trigger)
        if past or float(qty) < rules["min_qty"] or float(qty) * float(trigger) < rules["min_amt"] \
                or self.get(row, "orders") >= MAX_ORDERS - 1:
            self.save(row, "attention")
            return self.alert(row, "UNPROTECTED: cannot place the %s (%s). Send /demotest cleanup." % (
                kind, "price already past the level" if past else "too small, or order limit reached"))
        link = PREFIX + "%d-%s-%s" % (row["id"], kind, secrets.token_hex(4))
        self.save(row, trigger_link=link, link=link, qty=float(qty), trigger=float(trigger), placed=self.clock(),
                  orders=self.get(row, "orders") + 1, why="%s intent saved before sending (%s)" % (kind, link))
        try:
            self.client.trigger_order(symbol, qty, trigger, link)
        except BybitAPIError as exc:
            self.save(row, "attention")
            return self.alert(row, "UNPROTECTED: Bybit refused the %s order (%s). Send /demotest cleanup." % (kind, exc))
        except ExchangeError as exc:
            self.note(row, "no reply to the %s order (%s); looking it up" % (kind, exc))
        self._protecting(row)

    def _record_fills(self, row, info, reason):
        execs = self.broker.confirm_order(row["symbol"], "Sell", info["orderId"], expected=info["qty"])
        if not execs:
            return None
        t = self.conn.execute("SELECT * FROM trades WHERE id=?", (row["trade_id"],)).fetchone()
        sold = sum(e["qty"] for e in execs)
        self.broker._record_sell(t, self.get(row, "trigger") or self.get(row, "price"), reason, info["orderId"], execs, 0, sold)
        self.save(row, sold=self.get(row, "sold") + sold,
                  fills=self.get(row, "fills") + [[e["exec_id"], e["qty"], e["price"], e["fee"], e["fee_coin"]] for e in execs],
                  why="SOLD on Bybit (%s): order %s, qty %.8g" % (reason, info["orderId"], sold))
        if self.get(row, "sold") > self.get(row, "net") + 1e-9:
            self.alert(row, "sold MORE than the test bought. Check Bybit now.")
        return sold

    def _resting(self, row):
        info = self.client.order_by_link(row["symbol"], self.get(row, "trigger_link"))
        if info is None:
            return
        if info["status"] == "Filled" or (info["status"] in DEAD and info["qty"] > 0):
            if self._record_fills(row, info, "demo_" + row["kind"]) is None:
                return
            rules = self.client.instrument_rules(row["symbol"])
            left = float(round_down(self._remaining(row), rules["step"]))
            if left >= rules["min_qty"] and left * self.get(row, "price") >= rules["min_amt"]:
                if self.get(row, "reprotected"):
                    self.save(row, "attention")
                    return self.alert(row, "%.8g still held after a second partial fill. Send /demotest cleanup." % left)
                self.save(row, "protecting", "partial fill: re-protecting %.8g once" % left, trigger_link="", reprotected=True)
                return
            alerted = self.conn.execute("SELECT 1 FROM demotest_events WHERE session=? AND text LIKE 'ALERT%'", (row["id"],)).fetchone()
            return self._finish(row, "observed %s fill on Bybit" % row["kind"], not alerted)
        if info["status"] in DEAD:
            self.save(row, "attention")
            self.alert(row, "UNPROTECTED: Bybit shows the %s order %s. Send /demotest cleanup." % (row["kind"], info["status"]))

    def _attention(self, row):
        """Flagged for the owner, but if the resting order turns out to fill, it is still recorded."""
        link = self.get(row, "trigger_link")
        info = self.client.order_by_link(row["symbol"], link) if link else None
        if info and info["status"] == "Filled":
            self.save(row, "resting")

    def recover(self, symbol):
        """Test coins Bybit shows that this database does not know about (lost disk). Looks at the last 24 hours only."""
        known = json.dumps([r["data"] for r in map(dict, self.conn.execute("SELECT data FROM demotest"))])
        lost = [e for e in self.client.recent_executions(symbol)
                if e["link"].startswith(PREFIX) and e["link"] not in known]
        coin = symbol.split("/")[0]
        net = sum(e["qty"] - (e.get("fee", 0) if e.get("fee_coin") == coin else 0) for e in lost if e["side"] == "Buy")
        sold = sum(e["qty"] for e in lost if e["side"] == "Sell")
        step = float(self.client.instrument_rules(symbol)["step"])
        if net - sold < step:
            return ""
        buys = [e for e in lost if e["side"] == "Buy"]
        order_id = buys[0]["orderId"]
        execs = [{"exec_id": e["exec_id"], "order_id": order_id, "qty": e["qty"], "price": e["price"], "fee": e.get("fee", 0),
                  "fee_coin": e.get("fee_coin", ""), "time": e["time"]} for e in buys]
        avg = sum(e["qty"] * e["price"] for e in execs) / sum(e["qty"] for e in execs)
        old = self.conn.execute("SELECT id FROM trades WHERE entry_order_id=?", (order_id,)).fetchone()
        tid = old["id"] if old else self.broker._record_buy(
            Signal(symbol, "1h", 0.0, avg, avg * 0.97, avg * 1.03, 1.0, "test", "demo test", True, "", "demotest"),
            None, net, order_id, execs)
        with self.conn:
            self.conn.execute("UPDATE trades SET environment='demo_test' WHERE id=?", (tid,))
            self.conn.execute("INSERT INTO demotest(symbol, kind, status, token, trade_id, created, data) "
                              "VALUES(?,'recovered','attention','',?,?,?)", (symbol, tid, self.clock(), json.dumps(
                                  {"net": net, "sold": sold, "price": avg, "before": self.client.coin_balance(coin) - (net - sold),
                                   "orders": 1, "fills": [], "buy_link": buys[0]["link"]})))
        return "Found %.8g %s from an earlier test that this database had lost. Nothing was sold. Send /demotest cleanup." % (
            net - sold, coin)

    def _finish(self, row, how, passed):
        coin = row["symbol"].split("/")[0]
        if self.client.open_triggers(row["symbol"]):
            return self.note(row, "waiting: Bybit still lists a resting order")
        extra = self.client.coin_balance(coin) - self.get(row, "before")
        dust = max(self._remaining(row), 0.0)
        step = float(self.client.instrument_rules(row["symbol"])["step"])
        balanced = abs(extra - dust) <= step
        self.save(row, "passed" if passed and balanced else "failed",
                  "%s; wallet %+.8g vs expected dust %.8g" % (how, extra, dust), ended=self.clock())
        with self.conn:
            self.conn.execute("UPDATE trades SET status='closed' WHERE id=? AND status='open'", (row["trade_id"],))
        self.bot.say(self.report(row["id"]))
        self.bot.backup_now("demo test finished")

    # ----- cleanup (second confirmation) -----
    def ask_cleanup(self):
        row = self.active()
        if not row or row["status"] not in ("resting", "attention", "protecting"):
            return "No test needs cleanup."
        if not row["trade_id"]:
            return "The buy is still being looked up; try again shortly."
        token = secrets.token_hex(6)
        self.save(row, token=token, asked_cleanup=self.clock())
        self.bot.say("Cancel the resting test order and SELL the %.8g %s this test still holds? The button works once, for "
                     "60 seconds." % (self._remaining(row), row["symbol"]),
                     [[{"text": "✅ Yes, clean up", "callback_data": "yes:democlean:%s" % token}]])

    def confirm_cleanup(self, token):
        row = self.active()
        if not row or not token or row["token"] != token or self.clock() - self.get(row, "asked_cleanup", 0) > 60:
            return "That confirmation is no longer valid. Nothing was sold."
        self.save(row, "cancelling", "cleanup confirmed", token="")
        self.tick()

    def _cancelling(self, row):
        link = self.get(row, "trigger_link")
        if link:
            info = self.client.order_by_link(row["symbol"], link)
            if info and info["status"] == "Untriggered":
                try:
                    self.client.cancel_trigger(row["symbol"], link)
                except BybitAPIError as exc:
                    self.note(row, "cancel refused: %s" % exc)
                info = self.client.order_by_link(row["symbol"], link)
            if info and info["qty"] > 0 and info["status"] in ("Filled", "PartiallyFilledCanceled"):
                return self.save(row, "resting", "order filled before the cancel: recording it, not selling")
            if info is None or info["status"] not in DEAD:
                return self.note(row, "cancel not confirmed yet (%s)" % (info["status"] if info else "not found"))
            self.note(row, "CANCEL confirmed by Bybit: %s" % info["status"])
        rules = self.client.instrument_rules(row["symbol"])
        coin = row["symbol"].split("/")[0]
        qty = round_down(self._remaining(row), rules["step"])
        if float(qty) <= 0:
            return self._finish(row, "nothing left to sell", False)
        if self.client.coin_balance(coin) + 1e-9 < self.get(row, "before") + float(qty):
            self.save(row, "attention")
            return self.alert(row, "the wallet no longer holds the test coins on top of your earlier balance. Nothing sold.")
        if self.get(row, "orders") >= MAX_ORDERS:
            self.save(row, "attention")
            return self.alert(row, "order limit reached. Sell by hand in the Bybit app.")
        sell = PREFIX + "%d-exit-%s" % (row["id"], secrets.token_hex(4))
        self.save(row, "selling", "cleanup sell intent saved (%s)" % sell, exit_link=sell, orders=self.get(row, "orders") + 1,
                  sent=self.clock())
        try:
            self.client.market_order(row["symbol"], "Sell", qty, sell)
        except BybitAPIError as exc:
            self.save(row, "attention")
            return self.alert(row, "Bybit refused the cleanup sell: %s" % exc)
        except ExchangeError as exc:
            self.note(row, "no reply to the cleanup sell (%s); looking it up" % exc)
        self._selling(row)

    def _selling(self, row):
        info = self.client.order_by_link(row["symbol"], self.get(row, "exit_link"))
        if info and info["qty"] > 0 and info["status"] in ("Filled", "PartiallyFilledCanceled"):
            if self._record_fills(row, info, "demo_cleanup") is not None:
                self._finish(row, "cancel and cleanup sell observed on Bybit (the %s level was not tested)" % row["kind"], False)
        elif self.clock() - self.get(row, "sent") > 600:
            self.save(row, "attention")
            self.alert(row, "the cleanup sell cannot be confirmed. Check Bybit.")

    # ----- reports -----
    def report(self, sid=None):
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM demotest WHERE status!='expired' ORDER BY id DESC LIMIT 5")]
        if sid:
            rows = [r for r in rows if r["id"] == sid]
        if not rows:
            return ("🧪 No demo tests yet.\n/demotest stop ETH - buy up to $20, rest a stop\n/demotest target ETH - rest a target\n"
                    "/demotest cleanup - cancel and sell what a test holds")
        out = []
        for r in rows:
            verdict = {"passed": "PASSED (observed on Bybit)", "failed": "NOT PASSED"}.get(r["status"], r["status"].upper())
            out.append("🧪 Test #%d %s %s: %s" % (r["id"], r["kind"], r["symbol"], verdict))
            for e in self.conn.execute("SELECT at, text FROM demotest_events WHERE session=? ORDER BY at, rowid", (r["id"],)):
                out.append("  %s %s" % (time.strftime("%H:%M:%S", time.gmtime(e["at"])), e["text"]))
            for f in self.get(r, "fills", []):
                out.append("  fill %s: %.8g @ %.8g, fee %.8g %s" % tuple(f))
        out.append("Simulated cases (lost reply, network loss, partial fill) are never counted here.")
        return "\n".join(out)[-3800:]

    def command(self, a):
        words = [w.lower() for w in a]
        if not words or words[0] == "report":
            return self.report()
        if words[0] == "cleanup":
            return self.ask_cleanup()
        if words[0] in ("stop", "target") and len(words) == 2:
            coin = words[1].upper().replace("/USDT", "").replace("USDT", "")
            return self.request(words[0], coin + "/USDT")
        return "Use /demotest stop ETH, /demotest target ETH, /demotest cleanup or /demotest report."
