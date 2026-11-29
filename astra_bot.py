"""Layer 8: the Telegram control panel and the trading loop."""
import logging
import time
import traceback
from datetime import datetime, timezone

from astra_brokers import FillUncertain
from astra_config import VERSION
from astra_db import get_state, set_state
from astra_exchange import ExchangeError
from astra_risk import can_open, position_size
from astra_safety import is_owner
from astra_strategies import STRATEGIES, Signal

log = logging.getLogger("astra")

SCAN_EVERY = 60
SNAPSHOT_EVERY = 3600

HELP = (
    "ASTRA commands\n"
    "/status - balance, open trades, P&L\n"
    "/auto on | /auto off - automatic trading\n"
    "/mode - show manual or auto\n"
    "/watchlist - coins being watched\n"
    "/watch add SOL | /watch remove SOL\n"
    "/signals - latest decisions with reasons\n"
    "/positions - open trades\n"
    "/close SOL - close a trade now\n"
    "/report - win rate, profit factor, drawdown\n"
    "/strategies - strategy results\n"
    "/strategy off breakout - turn a strategy on or off\n"
    "/backup - save the database to this chat now\n"
    "/fund 10000 - add demo USDT (Bybit demo mode only)\n"
    "/stop - emergency stop (no new orders)\n"
    "/resume - allow new orders again"
)


def _money(x):
    return ("+" if x >= 0 else "-") + "$%.2f" % abs(x)


def _norm(coin):
    coin = coin.upper().strip()
    return coin if "/" in coin else coin + "/USDT"


class Bot:
    def __init__(self, settings, conn, api, market, broker, backup):
        self.s, self.conn, self.api, self.market = settings, conn, api, market
        self.broker, self.backup = broker, backup
        self.env = broker.environment
        self.offset = 0
        self.last_scan = 0.0
        if get_state(conn, "mode") is None:
            set_state(conn, "mode", settings.trading.mode)
        if get_state(conn, "watchlist") is None:
            set_state(conn, "watchlist", ",".join(settings.watchlist))

    # ---------- helpers ----------
    def mode(self):
        return get_state(self.conn, "mode", "manual")

    def watchlist(self):
        return [x for x in get_state(self.conn, "watchlist", "").split(",") if x]

    def halted(self):
        return get_state(self.conn, "halted", "0") == "1"

    def say(self, text, buttons=None):
        params = {"chat_id": self.s.owner_id, "text": text}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [buttons]}
        try:
            self.api.call("sendMessage", **params)
        except ExchangeError as exc:
            log.warning("could not send message: %s", exc)

    def live_prices(self, symbols):
        prices = {}
        for sym in symbols:
            try:
                prices[sym] = self.market.get_price(sym)
            except ExchangeError:
                pass
        return prices

    def equity(self):
        trades = self.broker.open_trades()
        return self.broker.equity(self.live_prices([t["symbol"] for t in trades]))

    def alert_and_halt(self, text):
        set_state(self.conn, "halted", "1")
        self.say("ALERT: " + text + "\nNew orders are stopped. Check the Bybit app, then send /resume.")

    def backup_now(self, reason):
        self.backup.backup(self.conn, reason)

    def record_signal(self, sig, status, reason=""):
        cur = self.conn.execute(
            "INSERT INTO signals(symbol, timeframe, strategy_version, strategy, score, entry, stop_loss, "
            "take_profit, risk_reward, market_regime, reasoning, status, reject_reason) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sig.symbol, sig.timeframe, self.s.strategy.version, sig.strategy, sig.score, sig.entry,
             sig.stop_loss, sig.take_profit, sig.risk_reward, sig.regime, sig.reasoning, status, reason))
        self.conn.commit()
        return cur.lastrowid

    def set_signal_status(self, sid, status, reason=""):
        self.conn.execute("UPDATE signals SET status=?, reject_reason=? WHERE id=?", (status, reason, sid))
        self.conn.commit()

    # ---------- incoming ----------
    def poll(self):
        try:
            updates = self.api.call("getUpdates", http_timeout=30, offset=self.offset, timeout=20)
        except ExchangeError as exc:
            log.warning("%s", exc)
            time.sleep(5)
            updates = []
        for u in updates:
            self.offset = u["update_id"] + 1
            try:
                self.handle_update(u)
            except Exception:
                log.error("command failed:\n%s", traceback.format_exc())
                self.say("Something went wrong handling that command. It was logged.")
        self.tick()

    def handle_update(self, u):
        if "callback_query" in u:
            cq = u["callback_query"]
            if not is_owner(self.s, cq.get("from", {}).get("id")):
                return
            try:
                self.api.call("answerCallbackQuery", callback_query_id=cq["id"])
            except ExchangeError:
                pass
            self.on_button(cq.get("data", ""))
        elif "message" in u:
            m = u["message"]
            if not is_owner(self.s, m.get("from", {}).get("id")):
                return
            text = (m.get("text") or "").strip()
            if text.startswith("/"):
                self.on_command(text)

    def on_command(self, text):
        parts = text.split()
        cmd, args = parts[0].split("@")[0].lower(), parts[1:]
        table = {
            "/start": lambda a: HELP, "/help": lambda a: HELP,
            "/status": self.cmd_status, "/auto": self.cmd_auto, "/mode": self.cmd_mode,
            "/watchlist": self.cmd_watchlist, "/watch": self.cmd_watch,
            "/signals": self.cmd_signals, "/positions": self.cmd_positions,
            "/close": self.cmd_close, "/report": self.cmd_report,
            "/strategies": self.cmd_strategies, "/strategy": self.cmd_strategy,
            "/backup": self.cmd_backup, "/fund": self.cmd_fund,
            "/stop": self.cmd_stop, "/resume": self.cmd_resume,
        }
        fn = table.get(cmd)
        self.say(fn(args) if fn else "Unknown command. Send /help")

    # ---------- commands ----------
    def cmd_status(self, a):
        trades = self.broker.open_trades()
        eq = self.equity()
        closed = self.conn.execute(
            "SELECT COALESCE(SUM(pnl),0) AS p, COUNT(*) AS n FROM trades WHERE status='closed' AND environment=?",
            (self.env,)).fetchone()
        backup = "off" if not self.backup.enabled else (
            "ok %s UTC" % time.strftime("%H:%M", time.gmtime(self.backup.last_ok)) if self.backup.last_ok
            else "not yet (%s)" % (self.backup.last_error or "waiting"))
        start = self.broker.start_equity()
        return ("ASTRA v%s - %s\nEquity: $%.2f (%s vs start)\nOpen trades: %d\n"
                "Closed trades: %d, net %s\nMode: %s | Backup: %s%s") % (
            VERSION, self.broker.label, eq, _money(eq - start), len(trades), closed["n"], _money(closed["p"]),
            self.mode().upper(), backup,
            "\nEMERGENCY STOP ACTIVE - send /resume" if self.halted() else "")

    def cmd_auto(self, a):
        if not a or a[0].lower() not in ("on", "off"):
            return "Use /auto on or /auto off"
        set_state(self.conn, "mode", "auto" if a[0].lower() == "on" else "manual")
        return "Automatic trading is now %s." % ("ON" if self.mode() == "auto" else "OFF (manual approval)")

    def cmd_mode(self, a):
        return "Mode: %s" % self.mode().upper()

    def cmd_watchlist(self, a):
        return "Watching: " + (", ".join(self.watchlist()) or "nothing")

    def cmd_watch(self, a):
        if len(a) < 2 or a[0].lower() not in ("add", "remove"):
            return "Use /watch add SOL or /watch remove SOL"
        sym, wl = _norm(a[1]), self.watchlist()
        if a[0].lower() == "add":
            try:
                self.market.get_price(sym)
            except ExchangeError as exc:
                return "Could not add %s: %s" % (sym, exc)
            if sym not in wl:
                wl.append(sym)
        else:
            wl = [x for x in wl if x != sym]
        set_state(self.conn, "watchlist", ",".join(wl))
        return "Watching: " + (", ".join(wl) or "nothing")

    def cmd_signals(self, a):
        rows = self.conn.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 10").fetchall()
        if not rows:
            return "No decisions yet. Astra checks each coin when a new 1-hour candle closes."
        out = []
        for r in rows:
            why = r["reasoning"] if r["status"] in ("pending", "executed") else r["reject_reason"]
            out.append("%s %s %s score %.0f [%s] %s" % (
                r["created_at"][5:16], r["symbol"], r["strategy"] or "", r["score"], r["status"], why))
        return "\n".join(out)

    def cmd_positions(self, a):
        trades = self.broker.open_trades()
        if not trades:
            return "No open trades."
        prices = self.live_prices([t["symbol"] for t in trades])
        out = []
        for t in trades:
            p = prices.get(t["symbol"], t["entry_price"])
            out.append("%s [%s] qty %.6g entry %.6g now %.6g (%s)\nstop %.6g target %.6g" % (
                t["symbol"], t["strategy"], t["qty"], t["entry_price"], p,
                _money((p - t["entry_price"]) * t["qty"]), t["stop_loss"], t["take_profit"]))
        return "\n\n".join(out)

    def cmd_close(self, a):
        if not a:
            return "Use /close SOL"
        sym = _norm(a[0])
        row = next((t for t in self.broker.open_trades() if t["symbol"] == sym), None)
        if not row:
            return "No open trade for %s." % sym
        try:
            price = self.market.get_price(sym)
            pnl = self.broker.close_trade(row["id"], price, "manual")
        except FillUncertain as exc:
            self.alert_and_halt(str(exc))
            return "Close not confirmed."
        except ExchangeError as exc:
            return "Could not close %s: %s" % (sym, exc)
        self.backup_now("trade closed")
        return "Closed %s. Result: %s" % (sym, _money(pnl))

    def cmd_stop(self, a):
        set_state(self.conn, "halted", "1")
        return "EMERGENCY STOP: no new orders. Open trades keep their stop-loss and target. /resume to restart."

    def cmd_resume(self, a):
        set_state(self.conn, "halted", "0")
        return "New orders allowed again."

    def cmd_backup(self, a):
        if not self.backup.enabled:
            return "Backups are switched off."
        return "Backup sent and pinned in this chat." if self.backup.backup(self.conn, "manual") \
            else "Backup failed: %s" % self.backup.last_error

    def cmd_fund(self, a):
        client = getattr(self.broker, "client", None)
        if client is None:
            return "/fund only works in Bybit demo mode."
        try:
            amount = float(a[0]) if a else 10000.0
            if not (0 < amount <= 1000000):
                raise ValueError
        except ValueError:
            return "Use /fund 10000"
        try:
            client.apply_funds("USDT", int(amount) if amount == int(amount) else amount)
        except ExchangeError as exc:
            return "Could not add funds: %s" % exc
        return "Requested %s demo USDT. (Bybit allows this once per minute.)" % amount

    def cmd_strategies(self, a):
        out = []
        for name in STRATEGIES:
            on = get_state(self.conn, "strat_" + name, "1") == "1"
            r = self.conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(pnl),0) AS p, COALESCE(SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),0) AS w "
                "FROM trades WHERE status='closed' AND environment=? AND COALESCE(strategy,'trend_momentum')=?",
                (self.env, name)).fetchone()
            out.append("%s [%s] closed %d, wins %d, net %s" % (name, "ON" if on else "OFF", r["n"], r["w"], _money(r["p"])))
        return "\n".join(out) + "\nTurn one off with /strategy off NAME"

    def cmd_strategy(self, a):
        if len(a) < 2 or a[0].lower() not in ("on", "off") or a[1].lower() not in STRATEGIES:
            return "Use /strategy on NAME or /strategy off NAME. Names: " + ", ".join(STRATEGIES)
        set_state(self.conn, "strat_" + a[1].lower(), "1" if a[0].lower() == "on" else "0")
        return "%s is now %s." % (a[1].lower(), a[0].upper())

    def cmd_report(self, a):
        rows = self.conn.execute(
            "SELECT * FROM trades WHERE status='closed' AND environment=? ORDER BY closed_at, id", (self.env,)).fetchall()
        if not rows:
            return "No closed trades yet, so there is nothing to measure."
        wins = [r["pnl"] for r in rows if r["pnl"] > 0]
        gross_loss = -sum(r["pnl"] for r in rows if r["pnl"] <= 0)
        pf = ("%.2f" % (sum(wins) / gross_loss)) if gross_loss > 0 else "n/a (no losses)"
        eq = peak = self.broker.start_equity()
        max_dd = 0.0
        for r in rows:
            eq += r["pnl"]
            peak = max(peak, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak > 0 else 0.0)
        return ("Report (%d closed trades, %s)\nWin rate: %.0f%%\nProfit factor: %s\nNet P&L: %s\n"
                "Average R: %.2f\nMax drawdown: %.2f%%\nFees paid: $%.2f") % (
            len(rows), self.broker.label, len(wins) / len(rows) * 100, pf, _money(sum(r["pnl"] for r in rows)),
            sum(r["r_multiple"] for r in rows) / len(rows), max_dd, sum(r["fees"] for r in rows))

    # ---------- buttons ----------
    def on_button(self, data):
        action, _, sid = data.partition(":")
        row = self.conn.execute("SELECT * FROM signals WHERE id=?", (sid,)).fetchone() if sid.isdigit() else None
        if row is None or row["status"] != "pending":
            return self.say("That signal is no longer pending.")
        if action == "no":
            self.set_signal_status(row["id"], "rejected", "rejected by you")
            return self.say("Rejected %s." % row["symbol"])
        sig = Signal(row["symbol"], row["timeframe"], row["score"], row["entry"], row["stop_loss"],
                     row["take_profit"], row["risk_reward"], row["market_regime"], row["reasoning"], True,
                     "", row["strategy"] or "trend_momentum")
        try:
            price = self.market.get_price(sig.symbol)
        except ExchangeError as exc:
            return self.say("Could not check the price, try again: %s" % exc)
        if abs(price - sig.entry) / sig.entry > 0.01:
            self.set_signal_status(row["id"], "expired", "price moved more than 1%")
            return self.say("%s signal expired: price moved more than 1%%." % sig.symbol)
        self.execute(row["id"], sig)

    # ---------- trading loop ----------
    def execute(self, sid, sig):
        eq = self.equity()
        ok, why = can_open(self.conn, self.s, eq, sig.symbol, self.env)
        if not ok:
            self.set_signal_status(sid, "rejected", why)
            return self.say("Skipped %s: %s." % (sig.symbol, why))
        qty = position_size(eq, sig.entry, sig.stop_loss, self.s.risk.risk_per_trade_pct)
        try:
            tid = self.broker.open_position(sig, qty, sid)
        except FillUncertain as exc:
            self.set_signal_status(sid, "rejected", "fill not confirmed")
            return self.alert_and_halt("%s %s" % (sig.symbol, exc))
        if tid is None:
            reason = self.broker.last_error or "order not placed"
            self.set_signal_status(sid, "rejected", reason)
            return self.say("Skipped %s: %s." % (sig.symbol, reason))
        self.set_signal_status(sid, "executed")
        t = self.conn.execute("SELECT qty, entry_price FROM trades WHERE id=?", (tid,)).fetchone()
        self.say("TRADE OPENED %s [%s]\nQty %.6g at %.6g\nStop %.6g | Target %.6g\nScore %.0f: %s" % (
            sig.symbol, sig.strategy, t["qty"], t["entry_price"], sig.stop_loss, sig.take_profit, sig.score, sig.reasoning))
        self.backup_now("trade opened")

    def tick(self):
        if time.time() - self.last_scan < SCAN_EVERY:
            return
        self.last_scan = time.time()
        for sym in self.watchlist():
            try:
                self.check_exits(sym)
                if not self.halted():
                    self.scan(sym)
            except FillUncertain as exc:
                self.alert_and_halt("%s %s" % (sym, exc))
            except ExchangeError as exc:
                log.warning("scan problem %s: %s", sym, exc)
                break
            except Exception:
                log.error("scan failed:\n%s", traceback.format_exc())
        self.snapshot()
        if self.backup.due():
            self.backup_now("scheduled")

    def check_exits(self, sym):
        row = next((t for t in self.broker.open_trades() if t["symbol"] == sym), None)
        if not row:
            return
        opened_ms = datetime.strptime(row["opened_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc).timestamp() * 1000
        price = self.market.get_price(sym)
        candles = [c for c in self.market.get_candles(sym, "15m", 6) if c["time"] >= opened_ms]
        for c in candles + [{"low": price, "high": price}]:
            done = self.broker.check_exits(sym, c)
            for _, pnl, reason in done:
                self.say("TRADE CLOSED %s by %s: %s" % (sym, reason.replace("_", " "), _money(pnl)))
            if done:
                self.backup_now("trade closed")
                return

    def scan(self, sym):
        recent = self.market.get_candles(sym, "1h", 3)
        if len(recent) < 2:
            return
        closed_time = str(recent[-2]["time"])          # the last FINISHED candle
        key = "last_candle_" + sym
        if get_state(self.conn, key) == closed_time:
            return
        c1 = self.market.get_candles(sym, "1h", 250)[:-1]
        c4 = self.market.get_candles(sym, "4h", 250)[:-1]
        if not c1:
            return
        set_state(self.conn, key, str(c1[-1]["time"]))
        results = []
        for sname, fn in STRATEGIES.items():
            if get_state(self.conn, "strat_" + sname, "1") != "1":
                continue
            try:
                results.append(fn(sym, c1, c4, self.s.strategy))
            except Exception:
                log.error("strategy %s failed:\n%s", sname, traceback.format_exc())
        accepted = [r for r in results if r.accepted]
        if not accepted:
            for r in results:
                self.record_signal(r, "rejected", r.reject_reason)
            return
        sig = max(accepted, key=lambda r: r.score)
        for r in results:
            if r is not sig:
                self.record_signal(r, "rejected", r.reject_reason or "a stronger signal was chosen")
        shift = self.market.get_price(sym) - sig.entry
        sig.entry += shift
        sig.stop_loss += shift
        sig.take_profit += shift
        ok, why = can_open(self.conn, self.s, self.equity(), sym, self.env)
        if not ok:
            self.record_signal(sig, "rejected", why)
            return
        sid = self.record_signal(sig, "pending")
        if self.mode() == "auto":
            self.execute(sid, sig)
        else:
            self.say("SIGNAL %s [%s] score %.0f\nEntry %.6g | Stop %.6g | Target %.6g (R:R %.1f)\n%s" % (
                sym, sig.strategy, sig.score, sig.entry, sig.stop_loss, sig.take_profit, sig.risk_reward, sig.reasoning),
                [{"text": "Approve", "callback_data": "ok:%d" % sid},
                 {"text": "Reject", "callback_data": "no:%d" % sid}])

    def snapshot(self):
        last = float(get_state(self.conn, "last_snapshot", "0"))
        if time.time() - last < SNAPSHOT_EVERY:
            return
        trades = self.broker.open_trades()
        self.conn.execute("INSERT INTO equity_snapshots(equity, open_trades) VALUES(?,?)",
                          (self.equity(), len(trades)))
        self.conn.commit()
        set_state(self.conn, "last_snapshot", str(time.time()))
