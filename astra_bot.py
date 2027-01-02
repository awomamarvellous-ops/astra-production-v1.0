"""Layer 8: the Telegram control panel, the trading loop, alerts and safety monitors."""
import json
import secrets
import astra_b2check
import astra_intents as intents
import astra_ml
import astra_monitor
import logging
import os
import threading
import re
import time
import traceback
from datetime import datetime, timezone

import astra_accounting
import astra_adopt
import astra_charts
import astra_research
import astra_universe
import astra_ledger as led
from astra_brokers import FillUncertain, ENTRIES_OFF
from astra_config import VERSION
from astra_data import record_decision, record_model_version, record_portfolio, record_risk_event, resolve_outcomes
from astra_db import get_state, set_state
from astra_exchange import ExchangeError
from astra_export import build_export
from astra_features import compute_features
from astra_health import STARTED, beat
from astra_insights import insights_report, regime_report, rejection_report, resolved_count
from astra_reconcile import reconcile
from astra_risk import can_open, fit_size, open_exposure, open_risk, position_size, too_correlated
from astra_safety import is_owner
from astra_stats import format_stats, strategy_stats
from astra_strategies import STRATEGIES as _RAW_STRATEGIES, Signal
import astra_assistant
import astra_books
import astra_commands
import astra_manifest
from astra_demotest import DemoTest
from astra_recovery import Recovery
import astra_knowledge
import astra_gate

STRATEGIES = astra_gate.gate_all(_RAW_STRATEGIES)        # every live signal passes the regime gate first
from astra_ui import bar, menu_buttons, nav_buttons, keyboard, confirm_buttons, BUTTONS

log = logging.getLogger("astra")
BACKUP_SELL_AFTER = 90           # seconds Bybit's own order gets before Astra sells instead

SCAN_EVERY = 60
SNAPSHOT_EVERY = 3600
VERIFY_EVERY = 1800
RECONCILE_EVERY = 300
CONNECTION_ALERT_TICKS = 3
OUTCOMES_EVERY = 600

HELP = (
    "ASTRA - send /menu for the button dashboard\n"
    "/status /positions /signals /risk /drawdown\n"
    "/performance (or /report) - overall results\n"
    "/strategies - per-strategy results\n"
    "/regime (or /intelligence) - what the market is doing now\n"
    "/rejected - what rejected signals would have done\n"
    "/insights - patterns found in the recorded decisions\n"
    "/chart equity | drawdown | strategies\n"
    "/export - download every recorded decision as a zip\n"
    "/health /models /verify /reconcile /confirmaccount\n"
    "/auto on|off  /mode  /watchlist  /watch add SOL\n"
    "/strategy off breakout  /close SOL\n"
    "/account /equity /balances /pnl /fees /ledger /audit /funnel /accept\n"
    "/tradable - how much Astra can trade right now\n"
    "/llm - test the AI model connection and show the exact error (/llm models lists the models your key can use)\n"
    "/ask <question> - ask Astra anything about itself in plain words (you can also just type). Read-only.\n"
    "/gate - show or change which market regimes Astra may trade in (/gate uptrend, /gate off)\n"
    "/data export - send the stored candles as a zip for offline research\n"
    "/data load 180 - download free hourly history from Bybit (/data shows what is stored)\n"
    "/backtest 120 - replay every strategy on that history with real fees and slippage\n"
    "/bybitcheck - test the candle download from Bybit (public data only, no orders)\n"
    "/screen - best Bybit spot markets by turnover and spread (Bybit data only)\n"
    "/shadow add HYPE | remove | list - watch a coin without ever trading it\n"
    "/portfolio [days|all|FROM TO] - backtest the whole account under the live limits\n"
    "/conditions [COIN] - detailed market conditions and why (description only)\n"
    "/code [words] - search Astra's own code (read-only)\n"
    "/protect [on|off] - stop-loss and take-profit resting on Bybit (off asks to confirm)\n"
    "/demotest [stop|target ETH|cleanup] - confirmed $20 execution test on Bybit demo\n"
    "/recovery - compare Bybit history with Astra's records (read-only on the exchange)\n"
    "/books - read-only reconciliation with Bybit (changes nothing)\n"
    "/ml - machine learning scores and their track record (advice only)\n"
    "/exits - what other exit methods would do with open trades (changes nothing)\n"
    "/research [csv|on|off] - signal-only forward test, no orders\n"
    "/coin LINK 4000 - order-book depth and slippage for a $ order\n"
    "/execution - fills, slippage, fees and rejects\n"
    "/incidents - restarts, stops, mismatches and other events\n"
    "/baseline - show or correct the 'started with' amount\n"
    "/adopt - take over coins Astra bought but never recorded (/adopt confirm)\n"
    "/history DOGE - Bybit's own record of fills for a coin (who bought it, and is it recorded)\n"
    "/backup  /backupcheck (verify the backup restores)  /fund 10000\n"
    "/stop (or /kill) - emergency stop   /resume"
)


def _money(x):
    return ("+" if x >= 0 else "-") + "$%.2f" % abs(x)


def _norm(coin):
    coin = coin.upper().strip()
    return coin if "/" in coin else coin + "/USDT"


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Bot:
    def __init__(self, settings, conn, api, market, broker, backup, guard=None):
        self.s, self.conn, self.api, self.market = settings, conn, api, market
        self.broker, self.backup, self.guard = broker, backup, guard
        set_state(conn, "protect_off_token", "")          # a restart cancels any waiting confirmation
        self.demotest = DemoTest(self)
        self.recovery = Recovery(self)
        broker.allow_strategy_entries = settings.strategy_entries
        if not settings.strategy_entries:          # old buy prompts must not stay tappable
            conn.execute("UPDATE signals SET status='expired', reject_reason='strategy entries switched off' WHERE status='pending'")
            conn.commit()
        self.research = None          # Stage 6 signal-only monitor; set by main.py
        self.env = broker.environment
        self.offset = 0
        self.started = time.time()        # trading commands sent before this are never run
        self.last_scan = 0.0
        self.last_verify = 0.0
        self.last_reconcile = 0.0
        self.last_issue_sig = ()
        self.fail_ticks = 0
        self.conn_alerted = False
        self.last_outcomes = 0.0
        if get_state(conn, "last_daily_audit") is None:
            set_state(conn, "last_daily_audit", _today())
        self._btc = None
        self._limited = {}
        record_model_version(conn, settings)
        if get_state(conn, "mode") is None:
            set_state(conn, "mode", settings.trading.mode)
        astra_gate.set_allowed(get_state(conn, "regime_gate", "uptrend"))
        if get_state(conn, "watchlist") is None:
            set_state(conn, "watchlist", ",".join(settings.watchlist))
        if get_state(conn, "reconcile_since") is None:
            set_state(conn, "reconcile_since", int(time.time() * 1000))
        if guard is not None and hasattr(broker, "require_accounting"):
            broker.require_accounting = True
        self.init_accounting()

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
            rows = buttons if isinstance(buttons[0], list) else [buttons]       # one row, or several rows
            params["reply_markup"] = {"inline_keyboard": rows}
        try:
            self.api.call("sendMessage", **params)
        except ExchangeError as exc:
            log.warning("could not send message: %s", exc)

    def shadow_list(self):
        return [x for x in get_state(self.conn, "shadow", "").split(",") if x]

    def receipt(self, sid, sig, passed, note, qty=None, free=None, eq=None, scaled=False):
        """A saved record of why an order was allowed or refused: who proposed it, the numbers, the limits, the data source."""
        try:
            r = self.s.risk
            detail = {"app_version": VERSION, "strategy_version": self.s.strategy.version, "score": sig.score, "entry": sig.entry,
                      "stop": sig.stop_loss, "target": sig.take_profit, "qty": qty, "notional": qty * sig.entry if qty else None,
                      "free_cash": free, "equity": eq, "scaled_to_cash": scaled, "reasoning": sig.reasoning, "note": note,
                      "limits": {"risk_per_trade_pct": r.risk_per_trade_pct, "max_open_risk_pct": r.max_open_risk_pct,
                                 "daily_loss_limit_pct": r.daily_loss_limit_pct, "max_exposure_pct": r.max_exposure_pct}}
            self.conn.execute("INSERT INTO decision_receipts(environment, signal_id, symbol, strategy, passed, price_source, detail) "
                              "VALUES(?,?,?,?,?,?,?)", (self.env, sid, sig.symbol, sig.strategy, 1 if passed else 0,
                                                       getattr(self.market, "source", "n/a"), json.dumps(detail)))
            self.conn.commit()
        except Exception:
            log.error("could not save receipt:\n%s", traceback.format_exc())

    def risk_event(self, kind, detail, symbol=None):
        try:
            record_risk_event(self.conn, self.env, kind, detail, symbol)
        except Exception:
            log.error("could not record risk event:\n%s", traceback.format_exc())

    def edit(self, message_id, text, buttons):
        if message_id is None:
            return self.say(text, buttons)
        try:
            self.api.call("editMessageText", chat_id=self.s.owner_id, message_id=message_id, text=text,
                          reply_markup={"inline_keyboard": buttons})
        except ExchangeError as exc:
            if "not modified" not in str(exc):
                self.say(text, buttons)

    def btc_closes(self, key):
        if self._btc and self._btc[0] == key:
            return self._btc[1]
        try:
            candles = self.market.get_candles("BTC/USDT", "1h", 250)[:-1]
        except ExchangeError:
            return None
        closes = [c["close"] for c in candles]
        self._btc = (key, closes)
        return closes

    def say_limited(self, key, text, every=3600):
        """Sends a repetitive notice at most once per hour (the facts are still recorded every time)."""
        if time.time() - self._limited.get(key, 0) >= every:
            self._limited[key] = time.time()
            self.say(text)

    def asset_prices(self, assets):
        prices = {}
        for a in assets:
            if a in led.STABLES or a in prices:
                continue
            try:
                prices[a] = self.market.get_price(a + "/USDT")
            except ExchangeError:
                pass
        return prices

    def wallet_view(self):
        """(wallet quantities, USD price per asset) for whichever account is active."""
        wallet = self.broker.client.wallet_balances() if self.guard is not None else led.balances(self.conn, self.env)
        return wallet, self.asset_prices([a for a, q in wallet.items() if q > 1e-12])

    def init_accounting(self):
        """The ledger starts from what the account actually holds. Until then, no orders go to the exchange."""
        if self.guard is None or led.has_opening(self.conn, self.env):
            return True
        try:
            wallet, prices = self.wallet_view()
            astra_accounting.ensure_opening(self.conn, self.env, wallet, prices)
            return True
        except ExchangeError as exc:
            log.warning("accounting not ready yet: %s", exc)
            return False

    def notify_once(self, key, text):
        if get_state(self.conn, "notified_" + key) == "1":
            return
        set_state(self.conn, "notified_" + key, "1")
        self.say(text)

    def clear_notice(self, key):
        if get_state(self.conn, "notified_" + key) == "1":
            set_state(self.conn, "notified_" + key, "0")
            return True
        return False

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

    def pending(self):
        """Orders sent (or about to be sent) whose outcome is not recorded yet. Read from the database, so it survives a crash."""
        return intents.pending(self.conn, self.env)

    def handle_uncertain(self, exc, symbol, sig=None, sid=None, qty=None):
        """The order may be on the exchange. It is already saved as an intent; stop new entries until it is settled."""
        self.backup_now("unconfirmed order")
        self.alert_and_halt("%s: %s. Astra keeps checking Bybit and will record it by itself; trading resumes automatically "
                            "once it is settled." % (symbol, exc), reason="pending_fill")

    def import_old_pending(self):
        """Orders that v1.7.0 or earlier left unconfirmed become intents."""
        old = json.loads(get_state(self.conn, "pending_orders", "[]") or "[]")
        for p in old:
            link = "old-" + p["order_id"]
            sig = None
            if p["kind"] == "buy":
                sig = Signal(p["symbol"], "1h", p["score"], p["entry"], p["stop"], p["target"], 2.0, p.get("regime", ""),
                             p.get("reasoning", ""), True, "", p.get("strategy", "trend_momentum"))
            t = self.conn.execute("SELECT qty FROM trades WHERE id=?", (p.get("trade_id"),)).fetchone()
            intents.begin(self.conn, self.env, link, p["symbol"], "Buy" if sig else "Sell", p.get("qty") or (t["qty"] if t else 0),
                          trade_id=p.get("trade_id"), signal_id=p.get("sid"), reason=p.get("reason", ""), signal=sig)
            intents.set_order(self.conn, link, p["order_id"])
        if old:
            set_state(self.conn, "pending_orders", "[]")

    def startup_recovery(self):
        """Settle saved orders, then compare with Bybit and say what was found."""
        if not self.recovery.available():
            return
        try:
            self.recover_pending()
            self.say(self.recovery.run())
        except Exception:
            log.error("startup recovery failed:\n%s", traceback.format_exc())
            self.say("⚠️ The startup recovery check FAILED to run. Send /recovery to try again.")

    def cmd_recovery(self, a):
        self.recover_pending()
        return self.recovery.run()

    def recover_pending(self):
        try:
            if self.recovery.client is not None:
                self.recovery.backfill()
        except ExchangeError as exc:
            log.warning("fill backfill: %s", exc)
        self.import_old_pending()
        items = self.pending()
        if not items:
            return
        for p in items:
            symbol, link, order_id = p["symbol"], p["link"], p["order_id"]
            try:
                if not order_id:
                    order_id = self.broker.client.find_order(symbol, link)
                    if order_id:
                        intents.set_order(self.conn, link, order_id)
                    else:
                        intents.looked(self.conn, link)
                        if p["lookups"] >= 4 and p["age"] >= 600:
                            intents.fail(self.conn, link, "not found on Bybit after repeated checks")
                            self.say("The %s %s order never appeared on Bybit, so Astra treats it as not placed. "
                                     "Please confirm in the Bybit app." % (symbol, p["side"]))
                        continue
                if self.broker.order_dead(symbol, order_id):
                    intents.fail(self.conn, link, "finished with nothing executed")
                    self.say("The %s %s order finished without filling." % (symbol, p["side"]))
                    continue
                if p["side"] == "Buy":
                    sig = Signal(**json.loads(p["signal_json"]))
                    tid = self.broker.confirm_buy(sig, p["signal_id"], order_id, p["qty"])
                    if tid:
                        intents.done(self.conn, order_id, self.conn.execute(
                            "SELECT entry_price FROM trades WHERE id=?", (tid,)).fetchone()[0], p["qty"])
                        if p["signal_id"]:
                            self.set_signal_status(p["signal_id"], "executed")
                        t = self.conn.execute("SELECT * FROM trades WHERE id=?", (tid,)).fetchone()
                        self.say("RECOVERED: the %s buy was confirmed late and is now recorded.\nQty %.6g at %.6g | Stop %.6g | Target %.6g"
                                 % (symbol, t["qty"], t["entry_price"], t["stop_loss"], t["take_profit"]))
                        self.backup_now("trade recovered")
                else:
                    pnl = self.broker.confirm_sell(p["trade_id"], order_id, p["reason"])
                    if pnl is not None:
                        self.say("RECOVERED (confirmed late): " + self.sell_message(p["trade_id"], symbol, p["reason"].replace("_", " "), pnl))
                        self.check_daily_limit()
                        self.backup_now("trade recovered")
                    elif self.conn.execute("SELECT 1 FROM trades WHERE exit_order_id=?", (order_id,)).fetchone():
                        intents.done(self.conn, order_id, None, p["qty"])
            except ExchangeError as exc:
                log.warning("pending order not confirmed yet: %s", exc)
        keep = self.pending()
        for p in keep:
            if p["age"] > 7200:
                self.notify_once("stuck_%s" % p["link"], "Still cannot confirm the %s %s order after 2 hours. Check the Bybit app, "
                                                              "then send /adopt." % (p["symbol"], p["side"]))
        if keep and not self.halted():                  # found after a restart
            self.alert_and_halt("An order from before a restart is not settled yet.", reason="pending_fill")
        if not keep and get_state(self.conn, "halt_reason") == "pending_fill":
            set_state(self.conn, "halted", "0")
            set_state(self.conn, "halt_reason", "")
            self.say("Trading resumed: the unconfirmed order is now settled.")

    def alert_and_halt(self, text, reason=""):
        if not (reason == "pending_fill" and self.halted()):
            set_state(self.conn, "halt_reason", reason)
        if not self.halted():
            set_state(self.conn, "stop_seq", str(int(get_state(self.conn, "stop_seq", "0")) + 1))
        self.risk_event("emergency_stop", text)
        set_state(self.conn, "halted", "1")
        self.backup_now("emergency stop")
        self.say("ALERT: " + text + "\nEMERGENCY STOP: new orders are stopped. Check the Bybit app, then send /resume.")

    def backup_now(self, reason):
        self.backup.backup(self.conn, reason)

    def record_signal(self, sig, status, reason="", decision_id=None):
        cur = self.conn.execute(
            "INSERT INTO signals(symbol, timeframe, strategy_version, strategy, score, entry, stop_loss, "
            "take_profit, risk_reward, market_regime, reasoning, status, reject_reason, decision_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sig.symbol, sig.timeframe, self.s.strategy.version, sig.strategy, sig.score, sig.entry,
             sig.stop_loss, sig.take_profit, sig.risk_reward, sig.regime, sig.reasoning, status, reason, decision_id))
        self.conn.commit()
        return cur.lastrowid

    def set_signal_status(self, sid, status, reason=""):
        self.conn.execute("UPDATE signals SET status=?, reject_reason=? WHERE id=?", (status, reason, sid))
        self.conn.commit()

    def realised_today(self):
        return self.conn.execute(
            "SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed' AND environment=? "
            "AND date(closed_at)=date('now')", (self.env,)).fetchone()[0]

    def check_daily_limit(self, eq=None):
        try:
            eq = self.equity() if eq is None else eq
        except ExchangeError as exc:
            log.warning("daily limit not checked: %s", exc)
            return
        limit = eq * self.s.risk.daily_loss_limit_pct / 100.0
        if self.realised_today() <= -limit:
            self.risk_event("daily_loss_limit", "realised %.2f" % self.realised_today())
            self.notify_once("dailyloss_" + _today(),
                             "DAILY LOSS LIMIT REACHED (-%.1f%% of equity, -$%.2f). No new trades until tomorrow (UTC)."
                             % (self.s.risk.daily_loss_limit_pct, limit))

    def drawdown_info(self, eq):
        peak = max(float(get_state(self.conn, "peak_equity_" + self.env, "0") or 0), eq)
        return peak, ((peak - eq) / peak * 100.0 if peak > 0 else 0.0)

    def check_drawdown(self, eq=None):
        eq = self.equity() if eq is None else eq
        peak, dd = self.drawdown_info(eq)
        set_state(self.conn, "peak_equity_" + self.env, repr(peak))
        if dd >= self.s.risk.max_drawdown_pct and get_state(self.conn, "notified_maxdd") != "1":
            set_state(self.conn, "notified_maxdd", "1")
            self.risk_event("max_drawdown", "%.2f%% below peak" % dd)
            self.alert_and_halt("MAX DRAWDOWN: equity is %.1f%% below its peak (limit %.1f%%)." % (dd, self.s.risk.max_drawdown_pct))
        return dd

    def regime_line(self):
        d = self.conn.execute("SELECT * FROM decision_points WHERE symbol='BTC/USDT' ORDER BY candle_time DESC LIMIT 1").fetchone()
        return ("🧭 BTC: %s · %s volatility" % (d["regime"], d["volatility"])) if d else None

    def summary(self):
        trades = self.broker.open_trades()
        prices = self.live_prices([t["symbol"] for t in trades])
        eq = self.broker.equity(prices)
        unreal = sum((prices.get(t["symbol"], t["entry_price"]) - t["entry_price"]) * t["qty"] for t in trades) \
            - sum(t["fees"] for t in trades)
        closed = self.conn.execute(
            "SELECT COALESCE(SUM(pnl),0) AS p, COALESCE(SUM(fees),0) AS f FROM trades "
            "WHERE status='closed' AND environment=?", (self.env,)).fetchone()
        fees = closed["f"] + sum(t["fees"] for t in trades)
        baseline = self.broker.start_equity()
        deposits = float(get_state(self.conn, "demo_deposits", "0") or 0)
        change = eq - baseline - deposits
        return {"equity": eq, "baseline": baseline, "deposits": deposits, "change": change,
                "realised": closed["p"], "unrealised": unreal, "fees": fees, "other": change - closed["p"] - unreal,
                "open": len(trades), "risk": open_risk(self.conn, self.env)}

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
        beat()

    def emergency_stop(self, key):
        try:
            done = astra_commands.handled(self.conn, key)
        except Exception:
            done = False                       # cannot tell: stopping again is safe
        if done:
            return self.say("That STOP was already applied once. Emergency stop is %s now." % ("ON" if self.halted() else "OFF"))
        self.say(self.cmd_stop([]))
        try:
            astra_commands.mark(self.conn, key)
        except Exception:
            log.warning("could not record the handled STOP")

    def handle_update(self, u):
        if "callback_query" in u:
            cq = u["callback_query"]
            if not is_owner(self.s, cq.get("from", {}).get("id")):
                return
            try:
                self.api.call("answerCallbackQuery", callback_query_id=cq["id"])
            except ExchangeError:
                pass
            data, msg = cq.get("data", ""), cq.get("message") or {}
            if data == "m:stop":
                self.emergency_stop("stop:c:%s" % cq.get("id", u.get("update_id")))
                return self.send_menu(msg.get("message_id"))
            if astra_commands.is_trading_button(data):
                # Telegram does not say when a button was tapped, so the age of the message carrying it is used
                shown = msg.get("edit_date") or msg.get("date")
                keys = ["c:%s" % cq.get("id", u.get("update_id")), "b:%s:%s:%s" % (msg.get("message_id"), shown, data)]
                why = astra_commands.refuse(self.conn, keys, shown, self.started)
                if why:
                    return self.say("Not done: that button was not acted on because %s. Open /menu or send the command again." % why)
            self.on_button(data, msg.get("message_id"))
        elif "message" in u:
            m = u["message"]
            if not is_owner(self.s, m.get("from", {}).get("id")):
                return
            text = (m.get("text") or "").strip()
            command = "/" + BUTTONS[text] if text in BUTTONS else text
            kind = astra_commands.emergency(command) if command.startswith("/") else None
            if kind == "run":
                return self.emergency_stop("stop:m:%s:%s" % (u.get("update_id"), m.get("date")))
            if kind == "unclear":
                return self.say("NOT APPLIED: send /stop on its own to stop all new orders.")
            if command.startswith("/") and astra_commands.is_trading_command(command) and command != "/auto":
                keys = ["m:%s:%s" % (u.get("update_id"), m.get("date"))]
                why = astra_commands.refuse(self.conn, keys, m.get("date"), self.started)
                if why:
                    return self.say("NOT APPLIED: %s was ignored because %s. Send it again if you still want it."
                                    % (command.split()[0].upper(), why))
            if text in BUTTONS:
                self.on_tap(BUTTONS[text])
            elif text.startswith("/"):
                self.on_command(text)
            elif text:
                self.cmd_ask([text])

    def show_keyboard(self, text="Buttons are ready below the chat. Tap any one."):
        try:
            self.api.call("sendMessage", chat_id=self.s.owner_id, text=text, reply_markup=keyboard())
        except ExchangeError as exc:
            log.warning("could not show the buttons: %s", exc)

    def on_tap(self, action):
        """A persistent button. Anything that restarts or changes trading asks first; STOP acts at once."""
        if action == "more":
            return self.send_menu()
        if action == "stop":
            return self.say(self.cmd_stop([]))
        if action == "resume":
            return self.on_command("/resume")
        if action == "auto" and not self.s.strategy_entries:
            return self.say(self.cmd_auto([]))
        if action == "auto":
            now = "ON" if self.mode() == "auto" else "OFF"
            return self.say("Auto trading is %s." % now,
                            confirm_buttons("Turn auto OFF" if now == "ON" else "Turn auto ON", "m:auto"))
        return self.on_command("/" + action)

    def on_command(self, text):
        parts = text.split()
        cmd, args = parts[0].split("@")[0].lower(), parts[1:]
        if cmd in ("/menu", "/start"):
            self.show_keyboard()
            return self.send_menu()
        table = {
            "/help": lambda a: HELP, "/kill": lambda a: self.cmd_stop(a), "/performance": lambda a: self.cmd_report(a),
            "/intelligence": lambda a: self.cmd_regime(a), "/regime": self.cmd_regime, "/insights": self.cmd_insights,
            "/rejected": self.cmd_rejected, "/health": self.cmd_health, "/drawdown": self.cmd_drawdown,
            "/chart": self.cmd_chart, "/export": self.cmd_export, "/models": self.cmd_models,
            "/status": self.cmd_status, "/auto": self.cmd_auto, "/mode": self.cmd_mode,
            "/watchlist": self.cmd_watchlist, "/watch": self.cmd_watch,
            "/signals": self.cmd_signals, "/positions": self.cmd_positions,
            "/close": self.cmd_close, "/report": self.cmd_report,
            "/strategies": self.cmd_strategies, "/strategy": self.cmd_strategy,
            "/risk": self.cmd_risk, "/verify": self.cmd_verify, "/reconcile": self.cmd_reconcile,
            "/account": self.cmd_account, "/equity": self.cmd_equity, "/balances": self.cmd_balances, "/pnl": self.cmd_pnl,
            "/fees": self.cmd_fees, "/ledger": self.cmd_ledger, "/audit": self.cmd_audit, "/accept": self.cmd_accept,
            "/funnel": self.cmd_funnel, "/history": self.cmd_history, "/adopt": self.cmd_adopt,
            "/tradable": self.cmd_tradable, "/baseline": self.cmd_baseline,
            "/gate": self.cmd_gate, "/ask": self.cmd_ask, "/llm": self.cmd_llm, "/data": lambda a: astra_research.cmd_data(self, a), "/backtest": lambda a: astra_research.cmd_backtest(self, a),
            "/portfolio": lambda a: astra_research.cmd_portfolio(self, a),
            "/conditions": self.cmd_conditions, "/research": self.cmd_research, "/exits": self.cmd_exits, "/ml": self.cmd_ml, "/code": self.cmd_code, "/protect": self.cmd_protect, "/recovery": self.cmd_recovery, "/demotest": lambda a: self.demotest.command(a),
            "/bybitcheck": lambda a: astra_b2check.command(self),
            "/screen": self.cmd_screen, "/shadow": self.cmd_shadow, "/coin": self.cmd_coin,
            "/execution": self.cmd_execution, "/incidents": self.cmd_incidents,
            "/confirmaccount": self.cmd_confirmaccount,
            "/backup": self.cmd_backup, "/backupcheck": self.cmd_backupcheck, "/books": self.cmd_books, "/fund": self.cmd_fund, "/testtrade": self.cmd_testtrade,
            "/stop": self.cmd_stop, "/resume": self.cmd_resume,
        }
        fn = table.get(cmd)
        try:
            reply = fn(args) if fn else "Unknown command. Send /help"
        except ExchangeError as exc:
            reply = "Could not read from the exchange, please try again: %s" % exc
        if reply:
            self.say(reply)

    # ---------- commands ----------
    def cmd_status(self, a):
        s = self.summary()
        backup = "off" if not self.backup.enabled else (
            "ok %s UTC" % time.strftime("%H:%M", time.gmtime(self.backup.last_ok)) if self.backup.last_ok
            else "not yet")
        acct = (" · 🔐 %s" % self.guard.state) if self.guard else ""
        risk_pct = s["risk"] / s["equity"] * 100 if s["equity"] > 0 else 0.0
        pct = s["change"] / s["baseline"] * 100 if s["baseline"] > 0 else 0.0
        lines = ["%s ASTRA v%s · %s" % ("🔴" if self.halted() else "🟢", VERSION, self.broker.label),
                 "━━━━━━━━━━━━━━━━━━",
                 "🔒 Strategy buys: %s" % ("on" if self.s.strategy_entries else "OFF - no auto orders, no buy prompts"),
                 "🧪 Test buys: only by /demotest, confirmed, max $20 | 🛡 /protect",
                 "💰 Equity  $%.2f" % s["equity"],
                 "📈 Change  %s (%+.2f%%)" % (_money(s["change"]), pct),
                 "   ├ Realised (closed, after fees)  %s" % _money(s["realised"]),
                 "   ├ Unrealised (open trades, after entry fees)  %s" % _money(s["unrealised"])]
        if abs(s["other"]) >= 0.5:
            lines.append("   ├ Other, not from Astra's trades (see /equity)  %s" % _money(s["other"]))
        lines += ["   └ Fees paid  $%.2f" % s["fees"],
                  "🏁 Started with $%.2f%s" % (s["baseline"], (" (+$%.2f added later)" % s["deposits"]) if s["deposits"] else ""),
                  "🛡 Open risk  %s %.2f%% of %.1f%% max" % (bar(risk_pct / self.s.risk.max_open_risk_pct * 100), risk_pct,
                                                              self.s.risk.max_open_risk_pct),
                  "📊 Positions  %d of %d" % (s["open"], self.s.risk.maximum_open_trades)]
        tl = self.tradable_line()
        if tl:
            lines.append(tl)
        regime = self.regime_line()
        if regime:
            lines.append(regime)
        lines.append("⚙ Mode %s%s · 💾 Backup %s" % (self.mode().upper() if self.s.strategy_entries else "ENTRIES OFF", acct, backup))
        if self.halted():
            lines.append("⛔ EMERGENCY STOP ACTIVE - send /resume")
        return "\n".join(lines)

    def cmd_risk(self, a):
        r, eq = self.s.risk, self.equity()
        today, limit = self.realised_today(), eq * r.daily_loss_limit_pct / 100.0
        week = self.conn.execute("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed' AND environment=? "
                                 "AND closed_at >= datetime('now','-7 days')", (self.env,)).fetchone()[0]
        used = open_risk(self.conn, self.env)
        allowed = eq * r.max_open_risk_pct / 100.0
        n_open = len(self.broker.open_trades())
        _, dd = self.drawdown_info(eq)
        losses = 0
        for row in self.conn.execute("SELECT pnl FROM closed_positions WHERE environment=? "
                                     "ORDER BY closed_at DESC, id DESC LIMIT 20", (self.env,)):
            if row["pnl"] > 0:
                break
            losses += 1
        return ("🛡 Risk controls\n━━━━━━━━━━━━━━━━━━\n"
                "Per trade %.2f%% of equity · minimum reward:risk 1:%.1f · leverage %dx (spot, no borrowing)\n"
                "Positions  %s %d of %d\nCombined open risk  %s $%.2f of $%.2f allowed\n"
                "Today  %s (new trades stop at -$%.2f)\nWeek   %s (limit -%.1f%%)\n"
                "Loss streak  %d of %d (then a %.0fh pause)\nDrawdown  %s %.1f%% of %.0f%% kill-switch\n"
                "Emergency stop: %s") % (
            r.risk_per_trade_pct, self.s.strategy.min_risk_reward, r.leverage,
            bar(n_open / r.maximum_open_trades * 100), n_open, r.maximum_open_trades,
            bar(used / allowed * 100 if allowed > 0 else 0), used, allowed, _money(today), limit,
            _money(week), r.weekly_loss_limit_pct, losses, r.max_consecutive_losses, r.loss_pause_hours,
            bar(dd / r.max_drawdown_pct * 100), dd, r.max_drawdown_pct, "ON" if self.halted() else "off")

    def cmd_drawdown(self, a):
        eq = self.equity()
        peak, dd = self.drawdown_info(eq)
        worst = self.conn.execute("SELECT COALESCE(MAX(drawdown_pct),0) FROM portfolio_snapshots WHERE environment=?",
                                  (self.env,)).fetchone()[0]
        return ("📉 Drawdown\nNow %.2f%% below peak (peak $%.2f, equity $%.2f)\nWorst recorded %.2f%%\n"
                "Kill-switch at %.0f%%  %s") % (dd, peak, eq, max(worst, dd), self.s.risk.max_drawdown_pct,
                                                 bar(dd / self.s.risk.max_drawdown_pct * 100))

    def cmd_regime(self, a):
        return "🧭 Market regime (from closed candles)\n" + regime_report(self.conn, self.watchlist())

    def cmd_insights(self, a):
        return insights_report(self.conn)

    def cmd_rejected(self, a):
        return rejection_report(self.conn)

    def cmd_models(self, a):
        rows = self.conn.execute("SELECT version, created_at FROM model_versions ORDER BY created_at").fetchall()
        out = ["Strategy versions recorded (every decision is tagged with its version):"]
        for r in rows:
            n = self.conn.execute("SELECT COUNT(*) FROM signals WHERE strategy_version=?", (r["version"],)).fetchone()[0]
            out.append("- v%s since %s UTC: %d signals" % (r["version"], r["created_at"][:16], n))
        return "\n".join(out)

    def cmd_health(self, a):
        def age(ts):
            return "never" if not ts else "%dm ago" % ((time.time() - ts) / 60)
        db = lambda q: self.conn.execute(q).fetchone()[0]
        lines = ["🩺 ASTRA health", "Version %s · up %dh %dm" % (VERSION, (time.time() - STARTED) // 3600, (time.time() - STARTED) % 3600 // 60),
                 "Market data source: %s · last scan %s" % (getattr(self.market, "source", "?"), age(self.last_scan)),
                 "Market connection: %s" % ("LOST" if self.conn_alerted else "ok")]
        if self.guard:
            lines += ["Bybit account: %s (checked %s)" % (self.guard.state, age(self.last_verify)),
                      "Reconciliation: %s (ran %s)" % ("issues" if self.last_issue_sig else "clean", age(self.last_reconcile))]
        lines += ["Backup: %s" % (age(self.backup.last_ok) if self.backup.enabled else "off"),
                  "Recorded: %d decisions (%d judged, %d waiting), %d signals, %d orders, %d risk events" % (
                      db("SELECT COUNT(*) FROM decision_points"), resolved_count(self.conn),
                      db("SELECT COUNT(*) FROM signal_outcomes WHERE status='pending'"), db("SELECT COUNT(*) FROM signals"),
                      db("SELECT COUNT(*) FROM execution_orders"), db("SELECT COUNT(*) FROM risk_events")),
                  "Charts: %s" % ("available" if astra_charts.available() else "not installed")]
        return "\n".join(lines)

    def cmd_chart(self, a):
        kind = (a[0].lower() if a else "equity")
        builders = {"equity": lambda: astra_charts.equity_chart(self.conn, self.env),
                    "drawdown": lambda: astra_charts.drawdown_chart(self.conn, self.env),
                    "strategies": lambda: astra_charts.strategy_chart(self.conn, self.env, list(STRATEGIES))}
        if kind not in builders:
            return "Use /chart equity, /chart drawdown or /chart strategies"
        if not astra_charts.available():
            return "Charts need the Pillow package, which is not installed."
        png = builders[kind]()
        if png is None:
            return "Not enough data for that chart yet. It needs at least two hourly snapshots."
        try:
            self.api.send_photo(self.s.owner_id, "astra-%s.png" % kind, png, "ASTRA %s (%s)" % (kind, self.broker.label))
        except ExchangeError as exc:
            return "Could not send the chart: %s" % exc
        return None

    def cmd_export(self, a):
        try:
            name, data = build_export(self.conn)
            self.api.send_document(self.s.owner_id, name, data, "ASTRA data export - every decision, outcome, order and risk event")
        except ExchangeError as exc:
            return "Could not send the export: %s" % exc
        return "Export sent (%d KB). Read README.txt inside it: hypothetical outcomes and real trades are kept apart." % (len(data) // 1024 + 1)

    def tradable_now(self):
        """What Astra can actually put into a new trade right now: the smaller of free USDT and the exposure room."""
        try:
            free = self.broker.cash()
        except ExchangeError:
            return None
        eq = self.equity()
        room = eq * self.s.risk.max_exposure_pct / 100.0 - open_exposure(self.conn, self.env)
        return {"tradable": max(0.0, min(room, free * 0.99)), "free": free, "room": max(0.0, room)}

    def tradable_line(self):
        t = self.tradable_now()
        if t is None:
            return None
        why = "" if t["tradable"] >= t["free"] * 0.98 else " (limited by the %.0f%% exposure cap)" % self.s.risk.max_exposure_pct
        return "💵 Tradable now  $%.2f - free USDT $%.2f, exposure room $%.2f%s" % (t["tradable"], t["free"], t["room"], why)

    def cmd_screen(self, a):
        try:
            rows, seen = astra_universe.screen()
        except ExchangeError as exc:
            return "Could not read Bybit's market data: %s" % exc
        watched, shadow = set(self.watchlist()), set(self.shadow_list())
        out = ["🌐 Bybit spot, ranked by 24h turnover (USDT), spread under 0.10%%, from %d tradable USDT markets" % seen, ""]
        for r in rows:
            tag = "trading" if r["symbol"] in watched else "shadow" if r["symbol"] in shadow else "new"
            out.append("%-10s $%7.1fM  spread %.3f%%  [%s]" % (r["symbol"].split("/")[0], r["turnover"] / 1e6, r["spread_pct"], tag))
        out.append("\nThis is today's snapshot only. Add a candidate with /shadow add NAME, check its depth with /coin NAME, "
                   "and promote it to trading only after weeks of liquidity and signal data.")
        return "\n".join(out)

    def cmd_shadow(self, a):
        cur = self.shadow_list()
        if not a or a[0].lower() == "list":
            return "Shadow coins (watched and recorded, never traded): " + (", ".join(cur) or "none")
        if len(a) < 2 or a[0].lower() not in ("add", "remove"):
            return "Use /shadow add HYPE, /shadow remove HYPE or /shadow list"
        sym = _norm(a[1])
        if a[0].lower() == "add":
            if sym in self.watchlist():
                return "%s is already a trading coin." % sym
            try:
                ok, why = astra_universe.instrument_ok(sym)
            except ExchangeError as exc:
                return "Could not check %s on Bybit: %s" % (sym, exc)
            if not ok:
                return "Not added: " + why
            if sym not in cur:
                cur.append(sym)
        else:
            cur = [x for x in cur if x != sym]
        set_state(self.conn, "shadow", ",".join(cur))
        return "Shadow coins: " + (", ".join(cur) or "none")

    def cmd_coin(self, a):
        if not a:
            return "Use /coin LINK or /coin LINK 4000 (the order size in USDT)."
        sym = _norm(a[0])
        usd = float(a[1]) if len(a) > 1 and a[1].replace(".", "", 1).isdigit() else 4000.0
        try:
            b = astra_universe.book_slippage(sym, usd)
        except ExchangeError as exc:
            return "Could not read the order book for %s: %s" % (sym, exc)
        verdict = "fits easily" if b["complete"] and b["slippage_pct"] < 0.05 else \
            "costly: slippage is above 0.05%" if b["complete"] else "the book is too thin for this size"
        return ("📚 %s order book\nBest bid %.6g | best ask %.6g | spread %.3f%%\nA $%.0f market buy would average %.6g "
                "(slippage %.3f%%) and %s.\nAsk depth within 1%%: $%.0f\nA snapshot, not a promise: displayed depth can be cancelled." % (
                    sym, b["best_bid"], b["best_ask"], b["spread_pct"], usd, b["avg_price"], b["slippage_pct"], verdict, b["depth_1pct_usd"]))

    def cmd_ml(self, a):
        return astra_ml.report(self.conn, astra_monitor.FORWARD_START)

    def cmd_exits(self, a):
        return astra_monitor.exits_text(self.conn, self.env)

    def cmd_conditions(self, a):
        symbol = None
        if a:
            symbol = a[0].upper().replace("/USDT", "").replace("USDT", "") + "/USDT"
        return astra_monitor.regime_text(self.conn, symbol)

    def cmd_research(self, a):
        word = a[0].lower() if a else ""
        if word in ("on", "off"):
            set_state(self.conn, "research_monitor", word)
            return "Forward research monitor is %s. It never places orders." % word.upper()
        if word == "csv":
            self.api.send_document(self.s.owner_id, "research_signals.csv", astra_monitor.export_csv(self.conn),
                                   "Hypothetical signals, not trades")
            return "Sent."
        note = self.research.note if self.research else "monitor not running"
        state = get_state(self.conn, "research_monitor", "on")
        return astra_monitor.summary(self.conn, note) + "\nMonitor: %s. /research csv | on | off" % state.upper()

    def cmd_execution(self, a):
        rows = self.conn.execute("SELECT * FROM execution_orders WHERE environment=?", (self.env,)).fetchall()
        waiting = len(self.pending())
        if not rows:
            return "No orders recorded yet. Unresolved orders: %d" % waiting
        filled = [r for r in rows if r["status"] in ("filled", "partial")]
        slips = sorted(r["slippage_pct"] for r in filled if r["slippage_pct"] is not None)
        lat = [r["latency_ms"] for r in filled if r["latency_ms"]]
        notional = sum((r["filled_qty"] or 0) * (r["avg_price"] or 0) for r in filled)
        fees = sum(r["fee"] or 0 for r in filled)
        p95 = slips[int(0.95 * (len(slips) - 1))] if slips else 0.0
        count = lambda s: sum(1 for r in rows if r["status"] == s)
        return "Unresolved orders right now: %d\n" % waiting + ("⚙ Execution quality (%s)\nOrders %d: filled %d, partial %d, rejected %d, unconfirmed %d\n"
                "Slippage vs expected price: average %+.3f%%, 95th percentile %+.3f%%, worst %+.3f%% (positive = worse for you)\n"
                "Fees $%.2f on $%.0f traded (%.3f%%)\nAverage fill time %s") % (
            self.broker.label, len(rows), count("filled"), count("partial"), count("rejected"), count("uncertain"),
            sum(slips) / len(slips) if slips else 0.0, p95, max(slips) if slips else 0.0, fees, notional,
            fees / notional * 100 if notional else 0.0, ("%.1f s" % (sum(lat) / len(lat) / 1000)) if lat else "n/a")

    def cmd_incidents(self, a):
        rows = self.conn.execute("SELECT created_at, kind, symbol, detail FROM risk_events WHERE environment=? OR environment IS NULL "
                                 "ORDER BY id DESC LIMIT 15", (self.env,)).fetchall()
        if not rows:
            return "No incidents recorded."
        return "🧯 Latest incidents (newest first)\n" + "\n".join(
            "%s %s%s: %s" % (r["created_at"][5:16], r["kind"], (" " + r["symbol"]) if r["symbol"] else "", (r["detail"] or "")[:110]) for r in rows)

    def maybe_daily_audit(self):
        now = datetime.now(timezone.utc)
        if now.hour * 60 + now.minute < 5 or get_state(self.conn, "last_daily_audit") == _today():
            return
        set_state(self.conn, "last_daily_audit", _today())
        try:
            self.say(self.daily_audit_text())
        except Exception:
            log.error("daily audit failed:\n%s", traceback.format_exc())

    def daily_audit_text(self):
        q = lambda sql, *args: self.conn.execute(sql, args).fetchone()[0]
        day = "date('now','-1 day')"
        opened = q("SELECT COUNT(*) FROM trades WHERE environment=? AND date(opened_at)=" + day, self.env)
        closed = q("SELECT COUNT(*) FROM trades WHERE environment=? AND status='closed' AND date(closed_at)=" + day, self.env)
        pnl = q("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE environment=? AND status='closed' AND date(closed_at)=" + day, self.env)
        events = self.conn.execute("SELECT kind, COUNT(*) c FROM risk_events WHERE environment=? AND date(created_at)=" + day + " GROUP BY kind",
                                   (self.env,)).fetchall()
        n, bad = led.verify(self.conn, self.env)
        run = self.conn.execute("SELECT status, ts FROM reconciliation_runs WHERE environment=? ORDER BY id DESC LIMIT 1", (self.env,)).fetchone()
        s = self.summary()
        return ("📋 Daily audit - yesterday (UTC)\nEquity $%.2f | change since start %s | open trades %d\nOpened %d, closed %d, realised %s\n"
                "Risk events: %s\nLedger: %d transactions, %d unbalanced | last reconciliation: %s\nPending orders: %d\n"
                "Details: /account, /execution, /incidents") % (
            s["equity"], _money(s["change"]), s["open"], opened, closed, _money(pnl),
            ", ".join("%s x%d" % (e["kind"], e["c"]) for e in events) or "none", n, bad,
            ("%s (%s)" % (run["status"], run["ts"][5:16])) if run else "none yet", len(self.pending()))

    def cmd_code(self, a):
        if not a:
            return "Search Astra's own code, for example: /code partial sell"
        return astra_knowledge.search_code(" ".join(a))[:3500]

    def assistant_tools(self, question=""):
        names = {"status": "cmd_status", "account": "cmd_account", "pnl": "cmd_pnl", "fees": "cmd_fees", "risk": "cmd_risk",
                 "positions": "cmd_positions", "signals": "cmd_signals", "rejected": "cmd_rejected", "strategies": "cmd_strategies",
                 "report": "cmd_report", "execution": "cmd_execution", "incidents": "cmd_incidents", "regime": "cmd_regime",
                 "tradable": "cmd_tradable", "health": "cmd_health", "gate": "cmd_gate", "balances": "cmd_balances", "funnel": "cmd_funnel"}
        tools = {k: (lambda f=getattr(self, v): f([])) for k, v in names.items() if hasattr(self, v)}
        tools.update({"code": lambda: astra_knowledge.search_code(question, limit=2),
                      "docs": lambda: astra_knowledge.search_documents(question),
                      "settings": lambda: astra_knowledge.settings_text(self), "ml": lambda: self.cmd_ml([]),
                      "ops": lambda: astra_knowledge.operations_text(self)})
        return tools

    def cmd_ask(self, a):
        """Plain-language questions. Reports are read on this thread (they use the database); only the AI call runs in the background."""
        question = " ".join(a).strip()
        if not question:
            return "Ask me anything about Astra, for example: how is Astra doing, why no trades today, what is my risk, how much are fees."
        data = astra_assistant.gather(self.assistant_tools(question), question)
        local = ""
        if astra_assistant.providers_from_env(os.environ) and os.environ.get("ASTRA_LLM_SHARE_CODE") != "1":
            found = [t for n, t in data["parts"] if n == "code"]          # source stays on your own host
            data["parts"] = [(n, t) for n, t in data["parts"] if n != "code"]
            if found:
                local = "\n\nFrom the code (not sent to the AI):\n" + found[0][:1400]
                if not data["parts"] and not data["about"]:
                    return local.strip()
        history = list(getattr(self, "_chat", []))
        if not astra_assistant.providers_from_env(os.environ):
            return astra_assistant.compose(question, data, os.environ, history)

        def work():
            try:
                reply = astra_assistant.compose(question, data, os.environ, history)
            except Exception:
                reply = astra_assistant.raw_answer(data, "the assistant hit an error, so these are the raw numbers")
            self._chat = (history + [(question, reply[:300])])[-4:]
            self.say(reply + local)
        threading.Thread(target=work, daemon=True).start()
        return None

    def cmd_llm(self, a):
        want_models = bool(a) and a[0].lower() == "models"

        def work():
            try:
                self.say("🤖 AI model check\n" + astra_assistant.diagnose(os.environ, models=want_models))
            except Exception as exc:
                self.say("AI model check failed: %s" % type(exc).__name__)
        threading.Thread(target=work, daemon=True).start()
        return None

    def cmd_gate(self, a):
        if not a:
            return ("Regime gate: " + astra_gate.describe() + ".\nIt limits losses rather than creating profit: in the long backtest, "
                    "uptrend-only trades still averaged about -0.15R. Change with /gate uptrend,range or /gate off.")
        ok, err = astra_gate.set_allowed(" ".join(a))
        if not ok:
            return err
        set_state(self.conn, "regime_gate", " ".join(a).strip().lower())
        self.risk_event("regime_gate_changed", astra_gate.describe())
        return "Regime gate set: " + astra_gate.describe() + "."

    def cmd_tradable(self, a):
        line = self.tradable_line()
        return line or "Could not read the balance right now."

    def cmd_baseline(self, a):
        """The 'started with' amount every change is measured from. Set it if it was recorded late."""
        if getattr(self.broker, "client", None) is None:
            return "In simulation the starting balance is always $%.2f." % self.broker.start_equity()
        current = self.broker.start_equity()
        if not a:
            return ("Started with $%.2f. If it was recorded after trading had already begun, the 'unexplained' figure is inflated by the "
                    "difference. Set the true starting equity with /baseline 9991.10 (use the equity you saw right after funding)." % current)
        try:
            new = float(a[0])
            if not (1.0 <= new <= 10_000_000):
                raise ValueError
        except ValueError:
            return "Use /baseline 9991.10"
        set_state(self.conn, "demo_start_equity", repr(new))
        self.risk_event("baseline_changed", "from %.2f to %.2f by owner" % (current, new))
        return "Started-with changed from $%.2f to $%.2f and logged in /audit. Reports now measure from the new figure." % (current, new)

    def menu_text(self):
        s = self.summary()
        risk_pct = s["risk"] / s["equity"] * 100 if s["equity"] > 0 else 0.0
        lines = ["%s ASTRA v%s · %s" % ("🔴" if self.halted() else "🟢", VERSION, self.broker.label), "━━━━━━━━━━━━━━━━━━",
                 "💰 $%.2f · change %s · %d of %d positions" % (s["equity"], _money(s["change"]), s["open"], self.s.risk.maximum_open_trades),
                 "🛡 Open risk %s %.2f%%" % (bar(risk_pct / self.s.risk.max_open_risk_pct * 100), risk_pct)]
        tl = self.tradable_line()
        if tl:
            lines.append(tl)
        regime = self.regime_line()
        if regime:
            lines.append(regime)
        lines.append("⚙ Mode %s%s" % (self.mode().upper() if self.s.strategy_entries else "ENTRIES OFF",
                                     " · ⛔ STOPPED" if self.halted() else ""))
        return "\n".join(lines)

    def send_menu(self, message_id=None):
        self.edit(message_id, self.menu_text(), menu_buttons(self.mode() == "auto", self.halted()))

    def on_menu(self, view, message_id):
        views = {"status": self.cmd_status, "positions": self.cmd_positions, "signals": self.cmd_signals, "risk": self.cmd_risk,
                 "strategies": self.cmd_strategies, "regime": self.cmd_regime, "insights": self.cmd_insights,
                 "rejected": self.cmd_rejected, "health": self.cmd_health, "verify": self.cmd_verify,
                 "reconcile": self.cmd_reconcile, "drawdown": self.cmd_drawdown, "backup": self.cmd_backup,
                 "account": self.cmd_account, "equity": self.cmd_equity, "balances": self.cmd_balances, "pnl": self.cmd_pnl,
                 "fees": self.cmd_fees, "audit": self.cmd_audit, "funnel": self.cmd_funnel, "ml": self.cmd_ml,
                 "research": self.cmd_research}
        if view == "menu":
            return self.send_menu(message_id)
        if view in views:
            return self.edit(message_id, views[view]([]), nav_buttons(view))
        if view == "auto" and not self.s.strategy_entries:
            return self.say(self.cmd_auto([]))
        if view == "auto":
            self.cmd_auto(["off" if self.mode() == "auto" else "on"])
            return self.send_menu(message_id)
        if view == "stop":
            self.say(self.cmd_stop([]))
            return self.send_menu(message_id)
        if view == "resume":
            reply = self.cmd_resume([])
            return self.say(reply) if reply else None
        if view.startswith("chart_"):
            msg = self.cmd_chart([view[6:]])
            return self.say(msg) if msg else None
        if view == "export":
            return self.say(self.cmd_export([]))

    def cmd_auto(self, a):
        if not self.s.strategy_entries:
            return "Strategy buys are switched OFF (unvalidated strategies). Auto and manual approval are both inactive."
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
            out.append("%s [%s] qty %.6g entry %.6g now %.6g (%s)\nstop %.6g target %.6g | risk $%.2f" % (
                t["symbol"], t["strategy"], t["qty"], t["entry_price"], p,
                _money((p - t["entry_price"]) * t["qty"]), t["stop_loss"], t["take_profit"],
                t["qty"] * (t["entry_price"] - t["stop_loss"])))
        return "\n\n".join(out)

    def cmd_close(self, a):
        if not a:
            return "Use /close SOL"
        sym = _norm(a[0])
        row = next((t for t in self.broker.open_trades() if t["symbol"] == sym), None)
        if not row:
            return "No open trade for %s." % sym
        self.say("Sell %.6g %s now at market? This closes the position. The button works for 60 seconds." % (row["qty"], sym),
                 confirm_buttons("✅ Yes, sell %s" % sym.split("/")[0], "yes:close:%d" % row["id"]))

    def do_close(self, ref):
        row = next((t for t in self.broker.open_trades() if str(t["id"]) == ref), None)
        if not row:
            return "That position is no longer open. Nothing was sold."
        sym = row["symbol"]
        try:
            price = self.market.get_price(sym)
            pnl = self.broker.close_trade(row["id"], price, "manual")
        except FillUncertain as exc:
            self.handle_uncertain(exc, sym)
            return "Close not confirmed yet - Astra keeps checking."
        except ExchangeError as exc:
            return "Could not close %s: %s" % (sym, exc)
        self.check_daily_limit()
        self.backup_now("trade closed")
        return self.sell_message(row["id"], sym, "manual", pnl)

    def cmd_stop(self, a):
        set_state(self.conn, "halted", "1")
        self.risk_event("manual_stop", "emergency stop activated by owner")
        set_state(self.conn, "halt_reason", "manual")
        set_state(self.conn, "stop_seq", str(int(self.stop_number()) + 1))
        self.backup_now("emergency stop")
        return ("EMERGENCY STOP ACTIVATED: no new orders. Open trades keep their stop-loss and target "
                "and stay protected. /resume to restart.")

    def stop_number(self):
        return get_state(self.conn, "stop_seq", "0")

    def cmd_resume(self, a):
        if not self.halted():
            return "Astra is not stopped."
        self.say("Allow new orders again? The button works for 60 seconds.",
                 confirm_buttons("✅ Yes, resume", "yes:resume:%s" % self.stop_number()))

    def do_resume(self, ref):
        if ref != self.stop_number():
            return "NOT resumed: a newer stop arrived after that button was shown. Send /resume again if you still want to."
        set_state(self.conn, "halted", "0")
        set_state(self.conn, "halt_reason", "")
        set_state(self.conn, "backup_hold", "0")
        note = ""
        if get_state(self.conn, "notified_maxdd") == "1":          # you accept the drawdown: measure from here
            try:
                set_state(self.conn, "peak_equity_" + self.env, repr(self.equity()))
                note = " The drawdown reference was reset to the current equity."
            except ExchangeError:
                pass
            set_state(self.conn, "notified_maxdd", "0")
        self.backup_now("resumed")
        return "New orders allowed again." + note

    def cmd_books(self, a):
        client = getattr(self.broker, "client", None)
        if client is None or not hasattr(client, "execution_history"):
            return "/books needs Bybit demo mode."
        copy = astra_manifest.snapshot(self.conn)                  # a read of committed data; nothing is written
        live = self.conn.execute("PRAGMA database_list").fetchone()[2]

        def work():
            try:
                summary, full = astra_books.run(client, copy, live, self.env, self.market.get_price)
                self.say(summary)
                self.api.send_document(self.s.owner_id, "astra-books-%s.txt" % time.strftime("%Y%m%d-%H%M", time.gmtime()),
                                       full.encode(), "Read-only reconciliation")
            except Exception:
                log.error("books failed:\n%s", traceback.format_exc())
                self.say("/books FAILED to run. Nothing was changed. It was logged.")
        threading.Thread(target=work, daemon=True).start()
        return "Reading Bybit and a copy of the records. This can take a few minutes."

    def cmd_backupcheck(self, a):
        if not self.backup.enabled:
            return "Backups are switched off."

        def work():                    # temporary files only; the running database is never opened here
            try:
                self.say(astra_manifest.check_latest(self.api, self.s.owner_id))
            except Exception:
                log.error("backup check failed:\n%s", traceback.format_exc())
                self.say("Backup check FAILED to run. It was logged.")
        threading.Thread(target=work, daemon=True).start()
        return "Checking the pinned backup. The result follows."

    def cmd_backup(self, a):
        if not self.backup.enabled:
            return "Backups are switched off."
        if not self.backup.backup(self.conn, "manual"):
            return "Backup failed: %s" % self.backup.last_error
        warn = self.backup.last_error
        return "Backup sent and pinned in this chat.%s Verify it with /backupcheck." % (" WARNING: %s." % warn if warn else "")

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
        if float(get_state(self.conn, "demo_start_equity", "0") or 0) > 0:      # not part of trading performance
            set_state(self.conn, "demo_deposits", float(get_state(self.conn, "demo_deposits", "0") or 0) + amount)
        return "Requested %s demo USDT. (Bybit allows this once per minute.)" % amount

    def cmd_verify(self, a):
        if self.guard is None:
            return "Simulation mode: there is no exchange account to verify."
        ok = self.run_verify(force_message=False)
        return ("Account check: %s\n%s\nAstra only talks to Bybit's demo server, and orders need a successful check in the last "
                "10 minutes.") % ("PASSED" if ok else "FAILED (" + self.guard.state + ")", self.guard.detail)

    def cmd_confirmaccount(self, a):
        if self.guard is None or not self.guard.pending_uid:
            return "Nothing to confirm."
        ok = self.guard.accept_new_account()
        return "New account accepted. Check: %s. Send /resume when ready." % ("passed" if ok else "failed - " + self.guard.detail)

    def cmd_reconcile(self, a):
        if self.guard is None:
            return "Simulation mode: Astra's records are the only copy, so there is nothing to compare."
        return self.run_reconcile(auto=False)

    def cmd_testtrade(self, a):
        return ("/testtrade is DISABLED for safety. It places no orders. A confirmed, limited test runner is still "
                "awaiting your approval.")

    # ---------- accounting ----------
    def _books(self):
        wallet, prices = self.wallet_view()
        sym_prices = {t["symbol"]: prices[t["symbol"].split("/")[0]] for t in self.broker.open_trades()
                      if t["symbol"].split("/")[0] in prices}
        exchange_equity = self.broker.equity(sym_prices)
        deposits = float(get_state(self.conn, "demo_deposits", "0") or 0)
        return astra_accounting.breakdown(self.conn, self.env, wallet, prices, exchange_equity,
                                          self.broker.start_equity(), deposits), wallet

    def cmd_equity(self, a):
        b, _ = self._books()
        warn = "  ⚠ check this" if abs(b["unexplained"]) > 1.0 else ""
        lines = ["📒 Equity breakdown (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━",
                 "Started with  $%.2f%s" % (b["baseline"], (" (+$%.2f added later)" % b["deposits"]) if b["deposits"] else ""),
                 "Realised (closed trades, after fees)  %s" % _money(b["realised"]),
                 "Unrealised (open trades, after entry fees)  %s" % _money(b["unrealised"]),
                 "Other changes  %s" % _money(b["other"]),
                 "   ├ Bybit's valuation vs Astra's price list  %s" % _money(b["price_source"]),
                 "   ├ Price moves on coins Astra is not trading (approx.)  %s" % _money(b["untracked_move"]),
                 "   └ Still unexplained  %s%s" % (_money(b["unexplained"]), warn),
                 "Equity now (Bybit)  $%.2f" % b["exchange_equity"],
                 "Rebuilt from balances x prices  $%.2f" % b["reconstructed"]]
        if b["missing_prices"]:
            lines.append("No price found for: %s (left out of the rebuilt figure)" % ", ".join(b["missing_prices"]))
        return "\n".join(lines)

    def cmd_balances(self, a):
        b, wallet = self._books()
        ledger = led.balances(self.conn, self.env)
        lines = ["💼 Balances (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━"]
        for r in b["rows"][:12]:
            l = ledger.get(r["asset"], 0.0)
            ok = abs(r["qty"] - l) <= max(1e-9, 1e-5 * max(abs(r["qty"]), abs(l)))
            price = ("$%.6g" % r["price"]) if r["price"] is not None else "no price"
            value = ("$%.2f" % r["value"]) if r["value"] is not None else "?"
            lines.append("%s  %.6g x %s = %s%s" % (r["asset"], r["qty"], price, value, "" if ok else "  ⚠ ledger says %.6g" % l))
            if r["tracked"]:
                lines.append("   └ %.6g of it belongs to open Astra trades" % r["tracked"])
        if len(b["rows"]) > 12:
            lines.append("...and %d smaller balances" % (len(b["rows"]) - 12))
        lines.append("Total (balances x prices)  $%.2f | Bybit equity $%.2f" % (b["reconstructed"], b["exchange_equity"]))
        return "\n".join(lines)

    def cmd_pnl(self, a):
        trades = self.broker.open_trades()
        prices = self.asset_prices([t["symbol"].split("/")[0] for t in trades])
        base = self.broker.start_equity()
        lines = ["🧾 Profit and loss (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━", "Realised, closed trades (after fees):"]
        total = 0.0
        for name in STRATEGIES:
            s = strategy_stats(self.conn, self.env, name, base)
            total += s["net"]
            lines.append("  %s: %d trades, %s" % (name, s["n"], _money(s["net"])))
        lines.append("  Total realised  %s" % _money(total))
        lines.append("Unrealised, open trades:")
        un = 0.0
        for t in trades:
            p = prices.get(t["symbol"].split("/")[0], t["entry_price"])
            net = (p - t["entry_price"]) * t["qty"] - t["fees"]
            un += net
            lines.append("  %s [%s]: %s (entry fee $%.2f included)" % (t["symbol"], t["strategy"], _money(net), t["fees"]))
        if not trades:
            lines.append("  none")
        lines.append("  Total unrealised  %s" % _money(un))
        return "\n".join(lines)

    def cmd_fees(self, a):
        rows = self.conn.execute(
            "SELECT COALESCE(strategy,'trend_momentum') AS s, COUNT(*) AS n, COALESCE(SUM(fees),0) AS f, "
            "COALESCE(SUM(CASE WHEN pnl>0 THEN pnl ELSE 0 END),0) AS gw FROM trades WHERE environment=? GROUP BY s", (self.env,)).fetchall()
        total = sum(r["f"] for r in rows)
        n = sum(r["n"] for r in rows)
        gross_win = sum(r["gw"] for r in rows)
        ledger_fees = self.conn.execute("SELECT COALESCE(SUM(usd_value),0) FROM ledger_entries WHERE environment=? AND asset='FEES'",
                                        (self.env,)).fetchone()[0]
        lines = ["💸 Fees (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━",
                 "Total paid on %d trades: $%.2f (about $%.2f per trade)" % (n, total, total / n if n else 0.0)]
        if gross_win > 0:
            lines.append("That is %.0f%% of the gross profit from winning trades." % (total / gross_win * 100))
        for r in rows:
            lines.append("  %s: %d trades, $%.2f" % (r["s"], r["n"], r["f"]))
        lines.append("Ledger fees since it began: $%.2f" % ledger_fees)
        return "\n".join(lines)

    def cmd_ledger(self, a):
        n = int(a[0]) if a and a[0].isdigit() else 8
        txs = led.recent_transactions(self.conn, self.env, min(n, 20))
        if not txs:
            return "The ledger is empty."
        out = ["📚 Ledger - latest transactions (%s)" % self.broker.label]
        for rows in txs:
            moves = ", ".join("%s %+.6g" % (r["asset"], r["qty"]) for r in rows if r["asset"] not in led.PSEUDO and r["qty"])
            fee = sum(r["usd_value"] for r in rows if r["asset"] == "FEES")
            out.append("%s %s %s: %s%s" % (rows[0]["ts"][5:16], rows[0]["event"].upper(), rows[0]["note"] or "", moves,
                                           (" | fee $%.4f" % fee) if fee else ""))
        return "\n".join(out)

    def cmd_audit(self, a):
        n, bad = led.verify(self.conn, self.env)
        fills = self.conn.execute("SELECT COUNT(*) FROM exchange_fills WHERE environment=?", (self.env,)).fetchone()[0]
        lines = ["🔍 Audit trail (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━",
                 "Ledger: %d transactions, %d unbalanced %s" % (n, bad, "✅" if bad == 0 else "⛔"),
                 "Fills stored: %d (each exchange execution is stored once)" % fills, "Latest reconciliations:"]
        runs = self.conn.execute("SELECT * FROM reconciliation_runs WHERE environment=? ORDER BY id DESC LIMIT 5", (self.env,)).fetchall()
        for r in runs:
            lines.append("  %s %s (%d critical, %d warnings)" % (r["ts"][5:16], r["status"].upper(), r["critical"], r["warnings"]))
        if not runs:
            lines.append("  none yet")
        lines.append("Accepted adjustments:")
        adj = self.conn.execute("SELECT * FROM account_adjustments WHERE environment=? ORDER BY id DESC LIMIT 5", (self.env,)).fetchall()
        for r in adj:
            lines.append("  %s %s %+.6g (~$%.2f): %s" % (r["ts"][5:16], r["asset"], r["qty"], r["usd_value"], r["reason"]))
        if not adj:
            lines.append("  none")
        return "\n".join(lines)

    def cmd_accept(self, a):
        if self.guard is None:
            return "Simulation mode: the ledger is Astra's own, so there is nothing to accept."
        wallet, prices = self.wallet_view()
        diffs = led.unexplained(self.conn, self.env, wallet, prices)
        if not diffs:
            return "Nothing to accept: the ledger already matches the wallet."
        if not a or a[0].lower() != "confirm":
            lines = ["The wallet and the ledger disagree on:"]
            for asset, d in sorted(diffs.items()):
                p = astra_accounting.price_of(asset, prices)
                lines.append("  %s %+.6g%s" % (asset, d, (" (about $%.2f)" % (d * p)) if p else ""))
            lines.append("If these were your own trades or transfers, send /accept confirm and a short reason. "
                         "Astra never changes its records by itself.")
            return "\n".join(lines)
        reason = " ".join(a[1:]) or "accepted by owner"
        last = self.conn.execute("SELECT MAX(id) FROM reconciliation_runs").fetchone()[0]
        for asset, d in sorted(diffs.items()):
            p = astra_accounting.price_of(asset, prices)
            usd = d * p if p else 0.0
            tx = led.post_adjustment(self.conn, self.env, asset, d, usd, reason)
            self.conn.execute("INSERT INTO account_adjustments(environment, asset, qty, usd_value, reason, tx_id, run_id) VALUES(?,?,?,?,?,?,?)",
                              (self.env, asset, d, usd, reason, tx, last))
            self.risk_event("adjustment_accepted", "%s %+.6g (%s)" % (asset, d, reason))
        self.conn.commit()
        return "Recorded %d audited adjustment(s): %s. They appear in /audit." % (len(diffs), reason)

    def cmd_history(self, a):
        """Bybit's own fills for one coin, each marked as Astra's or not, and recorded or not. The ground truth for
        'where did this coin come from?'."""
        client = getattr(self.broker, "client", None)
        if client is None:
            return "/history reads Bybit's record of fills, so it only works in Bybit demo mode."
        if not a:
            return "Use /history DOGE (or /history DOGE 5 for the last 5 days, up to 7)."
        sym, days = _norm(a[0]), 3
        if len(a) > 1 and a[1].isdigit():
            days = max(1, min(7, int(a[1])))
        try:
            rows = client.recent_executions(sym, hours=days * 24)
            held = client.wallet_balances().get(sym.split("/")[0], 0.0)
        except ExchangeError as exc:
            return "Could not read Bybit's history: %s" % exc
        if not rows:
            return ("Bybit shows no fills for %s in the last %d days (wallet holds %.6g). Older orders are in the Bybit app: "
                    "Demo > Orders > Order history." % (sym, days, held))
        orders = astra_adopt.group_orders(rows)
        tot = {("astra", "Buy"): 0.0, ("astra", "Sell"): 0.0, ("other", "Buy"): 0.0, ("other", "Sell"): 0.0}
        lines = ["🔎 Bybit orders for %s, last %d days (newest first)" % (sym, days)]
        for g in orders:
            mine = g["link"].startswith("astra-")
            tot[("astra" if mine else "other", g["side"])] += g["qty"]
            if len(lines) <= 15:
                stamp = datetime.fromtimestamp(g["time_ms"] / 1000, timezone.utc).strftime("%m-%d %H:%M")
                lines.append("%s %s %.6g @ %.6g - %s - %s" % (
                    stamp, g["side"].upper(), g["qty"], g["price"], "placed by Astra" if mine else "NOT placed by Astra",
                    "recorded in Astra's database" if astra_adopt.is_recorded(self.conn, sym, g) else "NOT in Astra's database"))
        if len(orders) > 15:
            lines.append("... and %d older orders" % (len(orders) - 15))
        lines.append("Astra bought %.6g, sold %.6g. Other orders bought %.6g, sold %.6g. Wallet holds %.6g now." % (
            tot[("astra", "Buy")], tot[("astra", "Sell")], tot[("other", "Buy")], tot[("other", "Sell")], held))
        return "\n".join(lines)

    def cmd_adopt(self, a):
        """Takes over coins that Astra itself bought but never recorded, so Astra manages and exits them."""
        client = getattr(self.broker, "client", None)
        if client is None:
            return "/adopt only works in Bybit demo mode."
        confirm = bool(a) and a[0].lower() == "confirm"
        try:
            wallet = client.wallet_balances()
            tracked = {}
            for t in self.broker.open_trades():
                base = t["symbol"].split("/")[0]
                tracked[base] = tracked.get(base, 0.0) + t["qty"]
            symbols = list(dict.fromkeys(self.watchlist() + [c + "/USDT" for c, q in wallet.items()
                                                              if c not in astra_adopt.STABLES and q > 0]))
            prices = self.live_prices(symbols)
            cands, notes = astra_adopt.find_candidates(self.conn, client, symbols, wallet, tracked, prices)
        except ExchangeError as exc:
            return "Could not read Bybit: %s" % exc
        if not cands:
            return "Nothing to adopt: every coin in the wallet is either an open Astra trade or not explained by an Astra buy." + \
                   ("".join("\n- " + n for n in notes))
        if not confirm:
            out = ["🧩 Astra bought these but never recorded them, and still holds them:"]
            for c in cands:
                stamp = datetime.fromtimestamp(c["time_ms"] / 1000, timezone.utc).strftime("%m-%d %H:%M")
                line = "%s: bought %.6g at %.6g on %s UTC (%.6g held). Levels from %s: stop %.6g, target %.6g." % (
                    c["symbol"], c["qty_gross"], c["price"], stamp, c["net_qty"], c["source"], c["stop"], c["target"])
                now = c.get("now")
                if now and now <= c["stop"]:
                    line += " Price now %.6g is BELOW the stop, so adopting sells it straight away (about %s)." % (
                        now, _money((now - c["price"]) * c["net_qty"]))
                elif now:
                    line += " Price now %.6g (%s)." % (now, _money((now - c["price"]) * c["net_qty"]))
                out.append(line)
            out += [("Not adopted: " + n) for n in notes]
            out.append("Send /adopt confirm to adopt them. Astra then protects them like any trade.")
            return "\n\n".join(out)
        done = []
        for c in cands:
            if self.conn.execute("SELECT 1 FROM trades WHERE entry_order_id=?", (c["order_id"],)).fetchone():
                continue
            base = c["symbol"].split("/")[0]
            missing = led.balances(self.conn, self.env).get(base, 0.0) < wallet.get(base, 0.0) - c["net_qty"] * 0.5
            tid = self.broker.adopt_buy(c, c["signal_id"], post_ledger=missing)
            if c["signal_id"]:
                self.set_signal_status(c["signal_id"], "executed")
            self.risk_event("adopted_trade", "%s order %s" % (c["symbol"], c["order_id"]), c["symbol"])
            done.append("%s as trade #%d (stop %.6g, target %.6g)" % (c["symbol"], tid, c["stop"], c["target"]))
        self.backup_now("adopted")
        return "Adopted: " + "; ".join(done) + ". Astra will now manage the exits." if done else "Already adopted."

    def cmd_funnel(self, a):
        q = lambda sql, *args: self.conn.execute(sql, args).fetchone()[0]
        return ("🧮 From decisions to trades\n━━━━━━━━━━━━━━━━━━\n"
                "Market decisions (one per coin per hour): %d\n"
                "   judged later with a hypothetical outcome: %d, still waiting: %d\n"
                "Strategy verdicts on those decisions: %d (rejected %d, executed %d, pending %d)\n"
                "Real trades (%s): %d (open %d, closed %d)\n"
                "Judged decisions are hypothetical and are NOT trades.") % (
            q("SELECT COUNT(*) FROM decision_points"), q("SELECT COUNT(*) FROM signal_outcomes WHERE status='resolved'"),
            q("SELECT COUNT(*) FROM signal_outcomes WHERE status='pending'"), q("SELECT COUNT(*) FROM signals"),
            q("SELECT COUNT(*) FROM signals WHERE status IN ('rejected','expired')"), q("SELECT COUNT(*) FROM signals WHERE status='executed'"),
            q("SELECT COUNT(*) FROM signals WHERE status='pending'"), self.broker.label,
            q("SELECT COUNT(*) FROM trades WHERE environment=?", self.env), q("SELECT COUNT(*) FROM trades WHERE environment=? AND status='open'", self.env),
            q("SELECT COUNT(*) FROM trades WHERE environment=? AND status='closed'", self.env))

    def cmd_account(self, a):
        b, wallet = self._books()
        n, bad = led.verify(self.conn, self.env)
        run = self.conn.execute("SELECT * FROM reconciliation_runs WHERE environment=? ORDER BY id DESC LIMIT 1", (self.env,)).fetchone()
        diffs = led.unexplained(self.conn, self.env, wallet, self.asset_prices(list(wallet))) if led.has_opening(self.conn, self.env) else {}
        real = [r for r in b["rows"] if (r.get("value") or 0) >= 1.0]
        dust = [r for r in b["rows"] if (r.get("value") or 0) < 1.0]
        held = "%d (%s)" % (len(real), ", ".join(r["asset"] for r in real))
        if dust:
            held += "; plus %d dust coin(s) worth $%.2f in total" % (len(dust), sum(r.get("value") or 0 for r in dust))
        lines = ["💼 Account summary (%s)" % self.broker.label, "━━━━━━━━━━━━━━━━━━",
                 "Equity $%.2f | started $%.2f | change %s" % (b["exchange_equity"], b["baseline"], _money(b["change"]))]
        tl = self.tradable_line()
        if tl:
            lines.append(tl)
        lines += ["Assets held: %s" % held, "Open trades: %d" % len(self.broker.open_trades()),
                  "Ledger: %d transactions, %d unbalanced %s" % (n, bad, "✅" if bad == 0 else "⛔"),
                  "Wallet vs ledger: %s" % ("all explained ✅" if not diffs else "%d difference(s), see /accept" % len(diffs)),
                  "Last reconciliation: %s" % (("%s (%s)" % (run["status"], run["ts"][5:16])) if run else "none yet"),
                  "Still unexplained in equity: %s" % _money(b["unexplained"])]
        if abs(b["unexplained"]) >= 20:
            lines.append("That is large. The usual cause is a 'started with' figure recorded after trading began: if you know the true "
                         "starting equity, send /baseline <amount>. Part of it can also be Bybit valuing USDT slightly below $1.")
        return "\n".join(lines)

    def cmd_strategies(self, a):
        base = self.broker.start_equity()
        out = []
        for name in STRATEGIES:
            on = get_state(self.conn, "strat_" + name, "1") == "1"
            out.append(format_stats("%s [%s]" % (name, "ON" if on else "OFF"),
                                    strategy_stats(self.conn, self.env, name, base)))
        return "\n\n".join(out) + "\n\nTurn one off with /strategy off NAME"

    def cmd_strategy(self, a):
        if len(a) < 2 or a[0].lower() not in ("on", "off") or a[1].lower() not in STRATEGIES:
            return "Use /strategy on NAME or /strategy off NAME. Names: " + ", ".join(STRATEGIES)
        set_state(self.conn, "strat_" + a[1].lower(), "1" if a[0].lower() == "on" else "0")
        return "%s is now %s." % (a[1].lower(), a[0].upper())

    def cmd_report(self, a):
        s = strategy_stats(self.conn, self.env, None, self.broker.start_equity())
        return format_stats("ALL STRATEGIES (%s)" % self.broker.label, s)

    # ---------- safety monitors ----------
    def run_verify(self, force_message=True):
        self.last_verify = time.time()
        ok = self.guard.verify()
        if ok:
            if self.clear_notice("bybit_unreachable") or self.clear_notice("account_problem"):
                self.say("Bybit demo account verified again (%s)." % self.guard.detail)
        elif self.guard.state == "unreachable":
            self.risk_event("bybit_unreachable", self.guard.detail)
            self.notify_once("bybit_unreachable", "API CONNECTION LOST: %s. No new orders until the account can be verified."
                             % self.guard.detail)
        elif force_message and get_state(self.conn, "notified_account_problem") != "1":
            set_state(self.conn, "notified_account_problem", "1")
            self.risk_event("account_check_failed", self.guard.detail)
            self.alert_and_halt("account verification failed: %s" % self.guard.detail)
        return ok

    def run_reconcile(self, auto=True):
        self.last_reconcile = time.time()
        self.protect()                      # record anything Bybit sold before comparing
        symbols = list(dict.fromkeys(self.watchlist() + [t["symbol"] for t in self.broker.open_trades()]))
        try:
            issues, checked = reconcile(self.conn, self.broker.client, self.env, symbols, self.live_prices(symbols))
        except ExchangeError as exc:
            return "Could not reconcile: %s" % exc
        crit = [i.text for i in issues if i.level == "CRITICAL"]
        warn = [i.text for i in issues if i.level == "WARNING"]
        sig = tuple(sorted(re.sub(r"[\d.]+", "#", t) for t in crit + warn))      # ignore changing amounts
        if auto and sig != self.last_issue_sig:
            if crit:
                self.risk_event("reconcile_mismatch", "; ".join(crit))
                self.alert_and_halt("reconciliation mismatch between Astra and Bybit:\n- " + "\n- ".join(crit + warn))
            elif warn:
                self.say("Reconciliation notice:\n- " + "\n- ".join(warn))
            elif self.last_issue_sig:
                self.say("Reconciliation is clean again. Send /resume if trading is still stopped.")
        self.last_issue_sig = sig
        self.conn.execute("INSERT INTO reconciliation_runs(environment, status, critical, warnings, summary, issues) VALUES(?,?,?,?,?,?)",
                          (self.env, "critical" if crit else "warnings" if warn else "clean", len(crit), len(warn), checked,
                           "\n".join(crit + warn)))
        self.conn.commit()
        if not issues:
            return "Reconciliation CLEAN. Checked %s." % checked
        return "Reconciliation found %d issue(s):\n- %s\nChecked %s." % (
            len(issues), "\n- ".join("%s: %s" % (i.level, i.text) for i in issues), checked)

    def track_connection(self, failed):
        self.fail_ticks = self.fail_ticks + 1 if failed else 0
        if self.fail_ticks >= CONNECTION_ALERT_TICKS and not self.conn_alerted:
            self.conn_alerted = True
            self.risk_event("connection_lost", "no market data for %d ticks" % self.fail_ticks)
            self.say("API CONNECTION LOST: no market data for about %d minutes. Astra cannot open new trades until it "
                     "returns." % self.fail_ticks)
        elif not failed and self.conn_alerted:
            self.conn_alerted = False
            self.say("Connection restored - market data is flowing again.")

    # ---------- buttons ----------
    def on_button(self, data, message_id=None):
        if data.startswith("m:"):
            return self.on_menu(data[2:], message_id)
        action, _, sid = data.partition(":")
        if action == "yes":
            what, _, ref = sid.partition(":")
            if what == "resume":
                return self.say(self.do_resume(ref))
            if what in ("demobuy", "democlean"):
                reply = (self.demotest.confirm if what == "demobuy" else self.demotest.confirm_cleanup)(ref)
                return self.say(reply) if reply else None
            if what == "protect_off":
                return self.say(self.do_protect_off(ref))
            if what == "close":
                return self.say(self.do_close(ref))
            return
        if action != "no" and not self.s.strategy_entries:
            return self.say("Strategy buys are switched off. Nothing was ordered.")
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
        if not self.s.strategy_entries:
            return self.set_signal_status(sid, "rejected", ENTRIES_OFF)
        try:
            eq = self.equity()
        except ExchangeError as exc:
            self.set_signal_status(sid, "rejected", "could not read equity")
            return self.say_limited("equityread", "Skipped %s: could not read the account balance (%s)." % (sig.symbol, exc))
        qty = position_size(eq, sig.entry, sig.stop_loss, self.s.risk.risk_per_trade_pct,
                            fee_rate=0.001 if self.s.risk.fee_aware_sizing else 0.0)
        try:
            free = self.broker.cash()
        except ExchangeError as exc:
            self.set_signal_status(sid, "rejected", "could not read free cash")
            return self.say_limited("cashread", "Skipped %s: could not read the free balance (%s)." % (sig.symbol, exc))
        qty, fit = fit_size(self.conn, self.s, eq, free, sig.entry, qty, self.env)
        if qty <= 0:
            self.receipt(sid, sig, False, fit, free=free, eq=eq)
            self.set_signal_status(sid, "rejected", fit)
            self.risk_event("insufficient_cash", fit, sig.symbol)
            return self.say_limited("nocash", "Skipped %s: %s. Further cash-related skips are recorded but not repeated for the "
                                              "next hour." % (sig.symbol, fit))
        ok, why = can_open(self.conn, self.s, eq, sig.symbol, self.env, new_risk=qty * (sig.entry - sig.stop_loss))
        if not ok:
            self.receipt(sid, sig, False, why, qty=qty, free=free, eq=eq)
            self.set_signal_status(sid, "rejected", why)
            self.risk_event("trade_blocked", why, sig.symbol)
            if "daily loss" in why:
                self.check_daily_limit(eq)
            return self.say("Skipped %s: %s." % (sig.symbol, why))
        self.receipt(sid, sig, True, "all pre-trade checks passed", qty=qty, free=free, eq=eq, scaled=bool(fit))
        self.say("ORDER SUBMITTED: BUY about %.6g %s at market [%s] (%s)%s" % (
            qty, sig.symbol.split("/")[0], sig.strategy, self.broker.label, (" - " + fit) if fit else ""))
        try:
            tid = self.broker.open_position(sig, qty, sid)
        except FillUncertain as exc:
            self.set_signal_status(sid, "rejected", "fill not confirmed")
            return self.handle_uncertain(exc, sig.symbol, sig=sig, sid=sid, qty=qty)
        if tid is None:
            reason = (self.broker.last_error or "order not placed").rstrip(".")
            self.set_signal_status(sid, "rejected", reason)
            if "nsufficient" in reason or "not enough cash" in reason:
                self.risk_event("insufficient_cash", reason, sig.symbol)
                return self.say_limited("nocash", "Skipped %s: the exchange says the free balance is too low (%s). Further cash-related "
                                                  "skips are recorded but not repeated for the next hour." % (sig.symbol, reason))
            return self.say("ORDER NOT PLACED for %s: %s." % (sig.symbol, reason))
        self.set_signal_status(sid, "executed")
        t = self.conn.execute("SELECT * FROM trades WHERE id=?", (tid,)).fetchone()
        self.protect()                  # put the stop and target on Bybit straight away
        protector = getattr(self.broker, "protector", None)
        where = ("Stop-loss and take-profit are resting on Bybit (check with /protect)."
                 if protector is not None and protector.covered(tid) else
                 "Stop-loss and take-profit are watched by Astra; they are NOT orders on the exchange.")
        self.say("ORDER FILLED: %s [%s]\nQty %.6g at %.6g (fees $%.4f)\nStop-loss ARMED at %.6g | Take-profit ARMED at %.6g\n%s\n"
                 "Planned loss at the stop $%.2f before fees; about $%.2f with fees. "
                 "It can be larger if the price jumps past the stop.\nScore %.0f: %s" % (
                     sig.symbol, sig.strategy, t["qty"], t["entry_price"], t["fees"], sig.stop_loss, sig.take_profit, where,
                     t["qty"] * (t["entry_price"] - t["stop_loss"]),
                     t["qty"] * (t["entry_price"] - t["stop_loss"]) + 0.001 * t["qty"] * (t["entry_price"] + t["stop_loss"]),
                     sig.score, sig.reasoning))
        self.backup_now("trade opened")

    def tick(self):
        if time.time() - self.last_scan < SCAN_EVERY:
            return
        self.last_scan = time.time()
        failed = False
        try:
            self.recover_pending()
        except Exception:
            log.error("pending recovery failed:\n%s", traceback.format_exc())
        wl = self.watchlist()
        # 1) protect every open position first, watched or not; one coin's failure never blocks another
        self.protect()
        try:
            self.demotest.tick()             # progress a confirmed test; never buys
        except Exception:
            log.error("demo test failed:\n%s", traceback.format_exc())
        try:
            self.recovery.tick()             # records only; hourly
        except Exception:
            log.error("recovery failed:\n%s", traceback.format_exc())
        for sym in list(dict.fromkeys(t["symbol"] for t in self.broker.open_trades())):
            try:
                self.check_exits(sym)
            except FillUncertain as exc:
                self.handle_uncertain(exc, sym)
            except Exception as exc:
                log.error("exit check failed %s:\n%s", sym, traceback.format_exc())
                self.risk_event("exit_failed", str(exc)[:200], sym)
                self.say_limited("exit_" + sym, "WARNING: could not check or close %s: %s. The position may be unprotected; "
                                                "check the Bybit app." % (sym, str(exc)[:150]), every=900)
        # 2) then look for new opportunities
        for sym, shadow in [(s, False) for s in wl] + [(s, True) for s in self.shadow_list() if s not in wl]:
            try:
                if shadow:
                    self.scan(sym, shadow=True)               # records decisions and signals, never places an order
                    continue
                if not self.halted():
                    self.scan(sym)
            except FillUncertain as exc:
                self.handle_uncertain(exc, sym)
            except ExchangeError as exc:
                log.warning("scan problem %s: %s", sym, exc)
                failed = True
                continue
            except Exception:
                log.error("scan failed:\n%s", traceback.format_exc())
        self.track_connection(failed)
        if self.guard is not None and not led.has_opening(self.conn, self.env):
            self.init_accounting()
        if not failed:
            try:
                self.check_drawdown()
            except ExchangeError:
                pass
        if time.time() - self.last_outcomes >= OUTCOMES_EVERY:
            self.last_outcomes = time.time()
            try:
                resolve_outcomes(self.conn, self.market)
            except Exception:
                log.error("outcome labelling failed:\n%s", traceback.format_exc())
        if self.guard is not None:
            if time.time() - self.last_verify >= VERIFY_EVERY:
                self.run_verify()
            if time.time() - self.last_reconcile >= RECONCILE_EVERY and self.guard.state != "unreachable":
                self.run_reconcile(auto=True)
        try:
            self.snapshot()
            self.maybe_daily_audit()
        except ExchangeError as exc:
            log.warning("snapshot or audit skipped: %s", exc)
        if self.research is not None:                 # last, so research can never delay position protection
            try:
                self.research.step(self)
            except Exception:
                log.error("research monitor failed:\n%s", traceback.format_exc())
        if self.backup.due():
            self.backup_now("scheduled")

    def sell_message(self, trade_id, sym, how, pnl):
        t = self.conn.execute("SELECT qty, status FROM trades WHERE id=?", (trade_id,)).fetchone()
        if t and t["status"] == "open":
            return "PARTIAL SELL %s by %s: %s on the sold part. %.6g is STILL OPEN and still protected." % (
                sym, how, _money(pnl), t["qty"])
        return "TRADE CLOSED %s by %s: %s" % (sym, how, _money(pnl))

    def protect(self):
        """Keep the stop and target resting on Bybit, and record anything Bybit has sold by itself."""
        protector = getattr(self.broker, "protector", None)
        if protector is None:
            return
        try:
            sales, problems = protector.sync(self.market.get_price)
        except Exception as exc:
            log.error("protection sync failed:\n%s", traceback.format_exc())
            sales, problems = [], [("all coins", str(exc)[:150])]
        for t, pnl, reason in sales:
            self.say(self.sell_message(t["id"], t["symbol"], reason.replace("_", " ") + " order on Bybit", pnl))
        if sales:
            self.check_daily_limit()
            self.backup_now("trade closed")
        for symbol, text in problems:
            self.risk_event("protection", text[:200], symbol)
            self.say_limited("protect_" + symbol, "WARNING %s: %s. Astra is still watching the price itself." % (symbol, text[:200]),
                             every=3600)

    def cmd_protect(self, a):
        protector = getattr(self.broker, "protector", None)
        if protector is None or not protector.supported():
            return "Bybit stop and target orders need Bybit demo mode. In simulation Astra only watches prices."
        word = a[0].lower() if a else ""
        if word == "off":
            if not protector.enabled():
                return "Exchange protection is already OFF."
            count = len(self.broker.open_trades())
            token = secrets.token_hex(6)
            set_state(self.conn, "protect_off_token", "%s:%d" % (token, count))
            self.say("⚠️ REMOVE PROTECTION ON BYBIT?\n%d open position(s) will lose their exchange-side stop-loss and take-profit, "
                     "and new positions will get none. Only Astra's own price watching remains, which stops if the host "
                     "sleeps or fails.\nThe button works once, for 60 seconds." % count,
                     confirm_buttons("⚠️ Yes, remove from %d" % count, "yes:protect_off:%s" % token))
            return None
        if word == "on":
            set_state(self.conn, "exchange_stops", "on")
            set_state(self.conn, "protect_off_token", "")
            self.backup_now("protection on")
        self.protect()
        return protector.describe()

    def do_protect_off(self, ref):
        token, _, count = get_state(self.conn, "protect_off_token", "").partition(":")
        protector = getattr(self.broker, "protector", None)
        if not token or ref != token or protector is None:
            return "NOT done: that button is no longer valid. Protection is unchanged."
        set_state(self.conn, "protect_off_token", "")                    # one use only
        if int(count) != len(self.broker.open_trades()):
            return "NOT done: the number of open positions changed. Send /protect off again to see the new warning."
        set_state(self.conn, "exchange_stops", "off")
        self.risk_event("protection_off", "owner removed exchange protection from %s position(s)" % count)
        self.protect()
        self.backup_now("protection off")
        left = len(protector.rows())
        return ("Exchange protection is OFF." + (" %d order(s) NOT yet confirmed cancelled; Astra keeps checking. "
                "Check the Bybit app." % left if left else " All orders confirmed cancelled.") + " /protect on restores it.")

    def check_exits(self, sym):
        waiting = {p["trade_id"] for p in self.pending() if p["side"] == "Sell"}
        row = next((t for t in self.broker.open_trades() if t["symbol"] == sym and t["id"] not in waiting), None)
        if not row:
            return
        protector = getattr(self.broker, "protector", None)
        if protector is not None and protector.covered(row["id"]):
            # Bybit holds the stop. Step in only if the price has stayed beyond a level and Bybit has not acted.
            price = self.market.get_price(sym)
            key = "breach_%d" % row["id"]
            if row["stop_loss"] < price < row["take_profit"]:
                set_state(self.conn, key, "0")
                return
            since = float(get_state(self.conn, key, "0"))
            if not since:
                set_state(self.conn, key, str(time.time()))
                return
            if time.time() - since < BACKUP_SELL_AFTER:
                return
            self.say_limited("backup_" + sym, "%s passed its level and Bybit's order has not acted; Astra is closing it." % sym)
            for tid, pnl, reason in self.broker.check_exits(sym, {"low": price, "high": price}):
                self.say(self.sell_message(tid, sym, reason.replace("_", " "), pnl))
                self.check_daily_limit()
                self.backup_now("trade closed")
            return
        opened_ms = datetime.strptime(row["opened_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc).timestamp() * 1000
        price = self.market.get_price(sym)
        candles = [c for c in self.market.get_candles(sym, "15m", 6) if c["time"] >= opened_ms]
        for c in candles + [{"low": price, "high": price}]:
            done = self.broker.check_exits(sym, c)
            for tid, pnl, reason in done:
                self.say(self.sell_message(tid, sym, reason.replace("_", " "), pnl))
            if done:
                self.check_daily_limit()
                self.backup_now("trade closed")
                return

    def correlation_problem(self, sym, c1):
        if self.s.risk.max_correlation <= 0:
            return ""
        held = [t["symbol"] for t in self.broker.open_trades() if t["symbol"] != sym]
        try:
            closes = [[c["close"] for c in self.market.get_candles(s, "1h", 170)[:-1]] for s in held]
        except ExchangeError as exc:
            return "correlation could not be checked (%s)" % exc
        return too_correlated(self.s.risk, [c["close"] for c in c1[-169:]], closes)

    def scan(self, sym, shadow=False):
        recent = self.market.get_candles(sym, "1h", 3)
        if len(recent) < 2:
            return
        last_open = recent[-2]["time"]
        if last_open > 1e12:                                 # real exchange timestamps (milliseconds)
            age_min = (time.time() * 1000 - (last_open + 3_600_000)) / 60000.0
            if age_min > 95:                                 # the newest finished 1h candle should be under ~35 minutes old
                self.risk_event("stale_data", "%s: newest closed candle is %.0f minutes old" % (sym, age_min), sym)
                return self.say_limited("stale", "Market data for %s looks stale (newest closed candle is %.0f minutes old). "
                                                         "Astra will not trade on stale data (one notice an hour; every case is in /incidents)." % (sym, age_min))
        closed_time = str(recent[-2]["time"])          # the last FINISHED candle
        key = "last_candle_" + sym
        if get_state(self.conn, key) == closed_time:
            return
        c1 = self.market.get_candles(sym, "1h", 250)[:-1]
        c4 = self.market.get_candles(sym, "4h", 250)[:-1]
        if not c1:
            return
        set_state(self.conn, key, str(c1[-1]["time"]))
        did = None
        try:
            feats = compute_features(c1, c4, self.btc_closes(closed_time) if sym != "BTC/USDT" else None,
                                     is_btc=(sym == "BTC/USDT"))
            if feats:
                did = record_decision(self.conn, sym, c1[-1]["time"], feats, self.s.strategy.version)
        except Exception:
            log.error("could not record decision for %s:\n%s", sym, traceback.format_exc())
        results = []
        for sname, fn in STRATEGIES.items():
            if get_state(self.conn, "strat_" + sname, "1") != "1":
                continue
            try:
                results.append(fn(sym, c1, c4, self.s.strategy))
            except Exception:
                log.error("strategy %s failed:\n%s", sname, traceback.format_exc())
        accepted = [r for r in results if r.accepted]
        if shadow:
            best = max(accepted, key=lambda r: r.score) if accepted else None
            for r in results:
                if r is best:
                    self.record_signal(r, "shadow", "shadow coin: no order is ever placed", did)
                else:
                    self.record_signal(r, "rejected", r.reject_reason or "a stronger signal was chosen", did)
            return
        if not accepted:
            for r in results:
                self.record_signal(r, "rejected", r.reject_reason, did)
            return
        sig = max(accepted, key=lambda r: r.score)
        for r in results:
            if r is not sig:
                self.record_signal(r, "rejected", r.reject_reason or "a stronger signal was chosen", did)
        if self.env == "exchange_demo" and getattr(self.market, "source", "bybit") not in ("bybit", "bybit-alt"):
            self.record_signal(sig, "rejected", "market data is not from Bybit right now (%s)" % self.market.source, did)
            self.risk_event("non_bybit_data", "source %s" % self.market.source, sym)
            return
        if not self.s.strategy_entries:          # no prompt, no order; the signal is only recorded
            self.record_signal(sig, "rejected", ENTRIES_OFF, did)
            return
        shift = self.market.get_price(sym) - sig.entry
        sig.entry += shift
        sig.stop_loss += shift
        sig.take_profit += shift
        eq = self.equity()
        ok, why = can_open(self.conn, self.s, eq, sym, self.env)
        if ok:
            why = self.correlation_problem(sym, c1)
            ok = not why
        if not ok:
            self.record_signal(sig, "rejected", why, did)
            self.risk_event("trade_blocked", why, sym)
            if "daily loss" in why:
                self.check_daily_limit(eq)
            return
        sid = self.record_signal(sig, "pending", "", did)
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
        prices = self.live_prices([t["symbol"] for t in trades])
        eq = self.broker.equity(prices)
        exposure = sum(t["qty"] * prices.get(t["symbol"], t["entry_price"]) for t in trades)
        _, dd = self.drawdown_info(eq)
        self.conn.execute("INSERT INTO equity_snapshots(equity, open_trades) VALUES(?,?)", (eq, len(trades)))
        self.conn.commit()
        record_portfolio(self.conn, self.env, eq, len(trades), open_risk(self.conn, self.env), exposure,
                         self.realised_today(), dd)
        try:
            wallet, aprices = self.wallet_view()
            astra_accounting.take_snapshot(self.conn, self.env, wallet, aprices)
        except ExchangeError:
            pass
        set_state(self.conn, "last_snapshot", str(time.time()))
