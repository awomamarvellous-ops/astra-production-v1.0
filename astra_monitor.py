"""Stage 6: signal-only forward monitor for the three Stage 5 candidates, plus regime history.

It holds no broker and cannot place an order. Entry and exit rules repeat lab.py (version s5-1); changing a rule
means a new VERSION and a new experiment. Market data is fetched on a background thread; the database is written by the
caller's thread only."""
import csv
import io
import json
import logging
import math
import threading
import time
from itertools import groupby

import astra_backtest as bt
import astra_exits as ex
import astra_ml
import astra_regime as rg
from astra_db import get_state, set_state
from astra_market import BYBIT_SOURCES, MultiSourceClient
from astra_risk import cap_size, check_limits, position_size

log = logging.getLogger("astra")
VERSION = "s5-1"
FORWARD_START = 1_798_243_200_000            # 2026-12-26 00:00 UTC: nothing earlier counts as new evidence
CANDIDATES = {"tsmom": "1d", "squeeze": "4h", "vol_breakout": "4h"}
MAX_BARS = {"tsmom": 10 ** 9, "squeeze": 120, "vol_breakout": 120}
WARMUP, TRAIL, EQUITY = 200, 3.0, 10_000.0
EVERY = 1800
STALL = 2 * EVERY + 900           # seconds without one successful pass before an alert
FRAMES = ("1h", "4h", "1d")


def atr_ewm(bars, n=14):
    out, prev = [], None
    for i, b in enumerate(bars):
        pc = bars[i - 1]["close"] if i else b["close"]
        tr = max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc))
        prev = tr if prev is None else prev + (tr - prev) / n
        out.append(prev)
    return out


def _std(values):
    mean = sum(values) / len(values)
    return mean, math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def _quantile(values, q):
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo = int(pos)
    return s[lo] + (s[min(lo + 1, len(s) - 1)] - s[lo]) * (pos - lo)


def signals(name, bars):
    """For every bar: (entry signal, initial stop, exit signal)."""
    a = atr_ewm(bars)
    c, h, lo, v = ([b[k] for b in bars] for k in ("close", "high", "low", "volume"))
    n, out = len(bars), []
    widths = []
    if name == "squeeze":
        for i in range(n):
            if i < 19:
                widths.append(None)
            else:
                mean, sd = _std(c[i - 19:i + 1])
                widths.append(4 * sd / mean)
    tight = [False] * n
    if name == "squeeze":
        for i in range(198, n):
            window = widths[i - 179:i + 1]
            tight[i] = widths[i] <= _quantile(window, 0.2)
    for i in range(n):
        entry, stop, leave = False, None, False
        if name == "tsmom":
            if i >= 30:
                leave = c[i] < c[i - 30]
            if i >= 99:
                entry = c[i] > sum(c[i - 99:i + 1]) / 100 and c[i] > c[i - 30] and c[i] > c[i - 90]
            stop = c[i] - 3 * a[i]
        elif i >= 55:
            stop = c[i] - 2 * a[i]
            va = sum(v[i - 20:i]) / 20
            if name == "vol_breakout":
                entry = c[i] > max(h[i - 55:i]) and v[i] > 2 * va and c[i] >= h[i] - (h[i] - lo[i]) / 3
            else:
                mean, sd = _std(c[i - 19:i + 1])
                entry = (i >= 203 and any(tight[i - 5:i]) and c[i] > mean + 2 * sd and c[i] > max(h[i - 20:i])
                         and v[i] > 1.5 * va)
        out.append((entry, stop, leave))
    return out


class Monitor:
    def __init__(self, client=None, start=FORWARD_START, background=True):
        self.client, self.start, self.background = client or MultiSourceClient(), start, background
        self.thread, self.ready, self.last, self.note = None, None, 0.0, "not run yet"
        self.clock, self.succeeded = time.time, None

    # ---------- data ----------
    def _fetch(self, symbols):
        data, failed, now = {}, [], int(time.time() * 1000)
        for sym in symbols:
            try:
                frames = {}
                for tf in FRAMES:
                    rows = self.client.get_candles(sym, tf, 1000)
                    if getattr(self.client, "source", "bybit") not in BYBIT_SOURCES:     # checked per timeframe
                        failed.append(sym + " (not Bybit data)")
                        break
                    frames[tf] = rows
                else:
                    data[sym] = frames
            except Exception as exc:                       # research must never disturb trading
                failed.append("%s (%s)" % (sym, str(exc)[:60]))
        self.ready = (data, failed, now)

    def step(self, bot):
        """Called from the bot's loop after position protection. Returns quickly."""
        if get_state(bot.conn, "research_monitor", "on") != "on":
            self.succeeded = None
            set_state(bot.conn, "monitor_alert", "")
            return
        if self.succeeded is None:
            self.succeeded = self.clock()                  # the stall clock starts with the process
        if self.ready is not None:
            data, failed, now = self.ready
            self.ready = None
            self._work(bot, data, failed, now)
        elif time.time() - self.last >= EVERY and not (self.thread and self.thread.is_alive()):
            self.last = time.time()
            astra_ml.ensure(bot.conn)
            still_open = [r[0] for r in bot.conn.execute(
                "SELECT symbol FROM research_signals WHERE status='open' UNION SELECT symbol FROM trades WHERE status='open' "
                "UNION SELECT symbol FROM exit_shadow WHERE status='open' "
                "UNION SELECT symbol FROM ml_shadow WHERE status IN ('pending','open')")]
            symbols = list(dict.fromkeys(["BTC/USDT"] + bot.watchlist() + still_open))
            if self.background:
                self.thread = threading.Thread(target=self._fetch, args=(symbols,), daemon=True)
                self.thread.start()
            else:
                self._fetch(symbols)
        if self.clock() - self.succeeded > STALL:
            self._problem(bot, "STALLED", "no successful pass for %d minutes" % ((self.clock() - self.succeeded) // 60))

    def _work(self, bot, data, failed, now):
        """Each job runs on its own, so one failure does not silently drop the others."""
        errors, new = [], 0
        jobs = (("signals", lambda: self.process(bot.conn, data, bot.s.risk, now)),
                ("exit records", lambda: self.shadow_exits(bot.conn, data, bot.env, now)),
                ("ML scores", lambda: astra_ml.score_new(bot.conn, data, bot.env, now)),
                ("ML paper signals", lambda: astra_ml.shadow_step(bot.conn, data, now)))
        for name, job in jobs:
            try:
                result = job()
                new = result if name == "signals" else new
            except Exception as exc:
                log.error("monitor %s failed", name, exc_info=True)
                errors.append("%s: %s" % (name, str(exc)[:80]))
        problems = astra_ml.check_models()[1]
        errors += ["ML %s %s" % kv for kv in sorted(problems.items())]
        if not data:
            errors.append("no market data for any coin")
        self.note = "%s UTC: %d coins read%s%s" % (time.strftime("%Y-%m-%d %H:%M", time.gmtime(now / 1000)), len(data),
                                                   ", skipped " + ", ".join(failed) if failed else "",
                                                   ", FAILED " + "; ".join(errors) if errors else "")
        if errors:
            self._problem(bot, "FAILED", "; ".join(errors))
        else:
            self.succeeded = self.clock()
            if get_state(bot.conn, "monitor_alert", ""):
                set_state(bot.conn, "monitor_alert", "")
                bot.say("✅ MONITOR RECOVERED: research and ML monitoring is working again.")
        if new:
            bot.backup_now("research signals")

    def _problem(self, bot, kind, detail):
        """One alert per outage, remembered across restarts."""
        if get_state(bot.conn, "monitor_alert", ""):
            return
        set_state(bot.conn, "monitor_alert", kind)
        bot.risk_event("monitor", ("%s: %s" % (kind, detail))[:200])
        bot.say("⚠️ MONITOR %s: %s. This is research and ML only; stops and trading protection are not affected." % (kind, detail[:250]))

    # ---------- processing ----------
    def process(self, conn, data, risk, now_ms):
        """Pure of the network and safe to repeat: the same candles never produce a second record."""
        closed = {(s, tf): [b for b in bars if b["time"] + rg.TF_MS[tf] <= now_ms]
                  for s, frames in data.items() for tf, bars in frames.items()}
        records, market = self._regimes(conn, closed)
        return self._signals(conn, data, closed, records, market, risk, now_ms)

    def shadow_exits(self, conn, data, env, now_ms):
        """What each exit method would have done with the bot's own positions. Records only: no stop or order changes."""
        trades = conn.execute(
            "SELECT *, CAST(strftime('%s', opened_at) AS INTEGER) * 1000 AS opened_ms FROM trades WHERE environment=? AND "
            "parent_id IS NULL AND (status='open' OR id IN (SELECT trade_id FROM exit_shadow WHERE status='open'))",
            (env,)).fetchall()
        for t in trades:
            bars = [b for b in data.get(t["symbol"], {}).get("1h", []) if b["time"] + rg.TF_MS["1h"] <= now_ms]
            start = next((i for i, b in enumerate(bars) if b["time"] >= t["opened_ms"]), None)
            if start is None:
                continue                                  # no full hour since the entry yet
            covered = int(bars[0]["time"] <= t["opened_ms"])
            ind = ex.indicators(bars)
            for method in ex.METHODS:
                old = conn.execute("SELECT status FROM exit_shadow WHERE trade_id=? AND method=?", (t["id"], method)).fetchone()
                if old and (old["status"] == "closed" or not covered):
                    continue                              # finished records are never rewritten
                o = ex.simulate(bars, ind, start, t["entry_price"], t["stop_loss"], t["take_profit"], method, max_bars=10 ** 9)
                conn.execute("INSERT OR REPLACE INTO exit_shadow(trade_id, method, symbol, status, reason, stop, price, r, half, "
                             "data_ok, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                             (t["id"], method, t["symbol"], o["status"], o["reason"], o["stop"], o["price"], o["r"],
                              int(o["half"]), covered))
        conn.commit()

    def _regimes(self, conn, closed):
        records, daily = {}, {}
        for (sym, tf), bars in closed.items():
            rows = rg.classify(bars, tf)
            records[sym, tf] = ({r["time"]: r for r in rows if r}, [r["time"] for r in rows if r])
            if tf == "1d":
                daily[sym] = (bars, rows)
            self._store(conn, sym, tf, [r for r in rows if r], lambda r: r["trend"], rg.explain)
        m = rg.market(daily) if daily else {}
        self._store(conn, "MARKET", "1d", [m[k] for k in sorted(m)], lambda r: r["label"],
                    lambda r: "%s: %d%% of %d coins above their 50-day average, BTC %s%s%s" % (
                        r["label"], 100 * r["breadth"], r["coins"], r["btc_trend"],
                        ", in transition" if r["transition"] else "",
                        ", warnings: " + ", ".join(r["warnings"]) if r["warnings"] else ""))
        conn.commit()
        return records, (m, sorted(m))

    def _store(self, conn, scope, tf, rows, label, text):
        """Keeps changes (label, volatility or shock) since the forward period began, plus the newest record. Hourly keeps the
        newest only. Unchanged in-between bars are reproducible from candles and would outgrow the Telegram backup."""
        if not rows:
            return
        key = lambda r: (label(r), r.get("vol"), r.get("shock"))
        newest, previous = rows[-1]["time"], None
        for r in rows:
            changed = previous is None or key(r) != key(previous)
            previous = r
            if r["time"] == newest or (tf != "1h" and changed and r["time"] + rg.TF_MS[tf] >= self.start):
                conn.execute("INSERT OR IGNORE INTO regime_history(scope, timeframe, bar_time, version, label, data_ok, "
                             "record_json, explanation) VALUES(?,?,?,?,?,?,?,?)",
                             (scope, tf, r["time"], rg.VERSION, label(r), int(r.get("data_ok", True)),
                              json.dumps(dict(r, changed=changed and tf != "1h")), text(r)))
        # drop former "newest" rows that were not changes (and rows from earlier versions, which stored every bar)
        conn.execute("DELETE FROM regime_history WHERE scope=? AND timeframe=? AND version=? AND bar_time<? AND "
                     "(record_json NOT LIKE '%\"changed\": true%' OR bar_time<?)",
                     (scope, tf, rg.VERSION, newest, newest - 180 * rg.TF_MS["1d"]))

    def _signals(self, conn, data, closed, records, market, risk, now_ms):
        events, prepared = [], {}
        for name, tf in CANDIDATES.items():
            for sym in data:
                bars = closed.get((sym, tf), [])
                if len(bars) <= WARMUP:
                    continue
                forming = next((b for b in data[sym][tf] if b["time"] == bars[-1]["time"] + rg.TF_MS[tf]), None)
                prepared[name, sym] = (bars, signals(name, bars), atr_ewm(bars), forming)
                key = "mon:%s:%s:%s" % (VERSION, name, sym)
                seen = int(get_state(conn, key, "0"))
                for i in range(WARMUP, len(bars)):
                    end = bars[i]["time"] + rg.TF_MS[tf]
                    if bars[i]["time"] > seen and end >= self.start:
                        events.append((end, name, sym, i))
        new = 0
        for end, group in groupby(sorted(events), key=lambda e: e[0]):
            group = list(group)
            for _, name, sym, i in group:                        # first every exit at this moment...
                bars, sig, atr, _f = prepared[name, sym]
                row = self._open(conn, name, sym)
                if row is not None and bars[i]["time"] > row["last_bar"]:
                    if bars[i]["time"] - row["last_bar"] > rg.TF_MS[CANDIDATES[name]]:
                        conn.execute("UPDATE research_signals SET data_ok=0 WHERE id=?", (row["id"],))     # bars were missed
                    self._advance(conn, row, bars, sig, atr, i)
            for _, name, sym, i in group:                        # ...then new signals
                tf = CANDIDATES[name]
                bars, sig, atr, forming = prepared[name, sym]
                following = bars[i + 1] if i + 1 < len(bars) else forming
                if self._open(conn, name, sym) is None and sig[i][0] and self._may_signal(conn, name, sym, bars[i]["time"]):
                    if following is None:
                        continue                                # next open not published yet: look again later
                    new += self._record(conn, name, sym, tf, bars, sig, i, following, records, market, risk, now_ms)
                set_state(conn, "mon:%s:%s:%s" % (VERSION, name, sym), str(bars[i]["time"]))
        conn.commit()
        return new

    def _open(self, conn, name, sym):
        return conn.execute("SELECT * FROM research_signals WHERE strategy=? AND version=? AND symbol=? AND status='open'",
                            (name, VERSION, sym)).fetchone()

    def _may_signal(self, conn, name, sym, bar_time):
        last = conn.execute("SELECT MAX(exit_time) FROM research_signals WHERE strategy=? AND version=? AND symbol=?",
                            (name, VERSION, sym)).fetchone()[0]
        return last is None or bar_time >= last

    def _advance(self, conn, row, bars, sig, atr, i):
        """One completed bar of an open hypothetical position. Returns None once it has closed."""
        b, name = bars[i], row["strategy"]
        held = row["bars_held"] + 1
        unit = row["entry"] - row["stop"]
        fill, reason = None, None
        if row["exit_next"]:
            fill, reason = b["open"], "signal"
        elif b["open"] <= row["level"]:
            fill, reason = b["open"], "gap stop"
        elif b["low"] <= row["level"]:
            fill, reason = row["level"], "stop"
        elif held >= MAX_BARS[name]:
            fill, reason = b["close"], "time"
        mfe = max(row["mfe_r"], (b["high"] - row["entry"]) / unit) if not row["exit_next"] else row["mfe_r"]
        mae = min(row["mae_r"], (b["low"] - row["entry"]) / unit) if not row["exit_next"] else row["mae_r"]
        if fill is not None:
            fill *= 1 - bt.SLIP
            conn.execute("UPDATE research_signals SET status='closed', exit_time=?, exit_price=?, exit_reason=?, r=?, "
                         "bars_held=?, mfe_r=?, mae_r=?, last_bar=? WHERE id=?",
                         (b["time"], fill, reason, bt.trade_r(row["entry"], row["stop"], fill), held, mfe, mae, b["time"], row["id"]))
            return None
        peak = max(row["peak"], b["close"])
        conn.execute("UPDATE research_signals SET peak=?, level=?, exit_next=?, last_bar=?, bars_held=?, mfe_r=?, mae_r=? "
                     "WHERE id=?", (peak, max(row["level"], peak - TRAIL * atr[i]), int(sig[i][2]), b["time"], held, mfe, mae,
                                    row["id"]))
        return conn.execute("SELECT * FROM research_signals WHERE id=?", (row["id"],)).fetchone()

    def _record(self, conn, name, sym, tf, bars, sig, i, following, records, market, risk, now_ms):
        close, stop = bars[i]["close"], sig[i][1]
        nxt = following["open"]
        if stop is None or stop >= close:
            return 0
        stop += nxt - close
        entry = nxt * (1 + bt.SLIP)
        if stop <= 0 or stop >= nxt:
            return 0
        end = bars[i]["time"] + rg.TF_MS[tf]
        four = rg.latest_closed(*records[sym, "4h"], "4h", end)
        day = rg.latest_closed(*records[sym, "1d"], "1d", end)
        own = rg.latest_closed(*records[sym, tf], tf, end)
        hour = rg.latest_closed(*records[sym, "1h"], "1h", end)
        m = rg.latest_closed(*market, "1d", end)
        regime = {"1h": hour and hour["trend"], "4h": four and four["trend"], "1d": day and day["trend"],
                  "combined": rg.combined(four, day), "vol": own and own["vol"], "vol_direction": own and own["vol_direction"],
                  "market": m and m["label"], "transition": bool(m and m["transition"]), "version": rg.VERSION}
        ok, why, qty = self._portfolio(conn, risk, sym, entry, stop, end)
        data_ok = all(bars[j]["time"] - bars[j - 1]["time"] == rg.TF_MS[tf] for j in range(i - WARMUP + 1, i + 1))
        conn.execute(
            "INSERT OR IGNORE INTO research_signals(strategy, version, symbol, timeframe, signal_time, ref_price, entry, stop, "
            "regime_json, features_json, portfolio_ok, portfolio_reason, qty, late, data_ok, level, peak, last_bar) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, VERSION, sym, tf, end, close, entry, stop, json.dumps(regime), json.dumps(own["features"] if own else {}),
             int(ok), why, qty if ok else 0, int(now_ms - end >= rg.TF_MS[tf]), int(data_ok), stop, close, bars[i]["time"]))
        return 1

    def _portfolio(self, conn, risk, sym, entry, stop, at):
        """Would the live limits have allowed it, in a separate $10,000 paper account shared by the three candidates?"""
        rows = conn.execute("SELECT * FROM research_signals WHERE portfolio_ok=1 AND version=?", (VERSION,)).fetchall()
        held = [r for r in rows if r["status"] == "open" or r["exit_time"] > at]
        done = []
        for r in rows:
            if r["status"] == "closed" and r["exit_time"] <= at:
                done.append((r["exit_time"], r["qty"] * (r["exit_price"] * (1 - bt.FEE) - r["entry"] * (1 + bt.FEE))))
        done.sort(reverse=True)
        equity = EQUITY + sum(p for _, p in done)
        spent = sum(r["qty"] * r["entry"] for r in held)
        qty = position_size(equity, entry, stop, risk.risk_per_trade_pct, fee_rate=bt.FEE)
        qty, why = cap_size(risk, equity, equity - spent, spent, entry, qty)
        if qty <= 0 or qty * entry < 5:
            return False, why or "too small", 0.0
        ok, why = check_limits(
            risk, equity, [r["symbol"] for r in held], sym, sum(r["qty"] * max(r["entry"] - r["stop"], 0) for r in held),
            qty * (entry - stop), sum(p for t, p in done if t >= at - at % 86_400_000),
            sum(p for t, p in done if t >= at - 7 * 86_400_000),
            [(p, (at - t) / 3_600_000) for t, p in done[:risk.max_consecutive_losses]])
        return ok, why, qty


# ---------- reports ----------
def exits_text(conn, env):
    lines = ["🧭 Exit shadow (records only; your stops and targets are unchanged)"]
    open_trades = conn.execute("SELECT id, symbol FROM trades WHERE status='open' AND environment=?", (env,)).fetchall()
    for t in open_trades:
        rows = conn.execute("SELECT * FROM exit_shadow WHERE trade_id=? ORDER BY method", (t["id"],)).fetchall()
        if not rows:
            lines.append("%s: no reading yet" % t["symbol"])
            continue
        lines.append("%s%s:" % (t["symbol"], "" if all(r["data_ok"] for r in rows) else " (incomplete history)"))
        for r in rows:
            what = ("would have closed (%s) at %.6g" % (r["reason"], r["price"]) if r["status"] == "closed" else
                    "would exit now (%s)" % r["reason"] if r["reason"] else
                    "hold, stop %.6g%s" % (r["stop"], ", half sold" if r["half"] else ""))
            lines.append("  %s: %s, %+.2fR" % (r["method"], what, r["r"]))
    if not open_trades:
        lines.append("No open positions.")
    done = conn.execute(
        "SELECT method, COUNT(*) AS n, AVG(r) AS r FROM exit_shadow WHERE data_ok=1 AND trade_id IN (SELECT e.trade_id FROM "
        "exit_shadow e JOIN trades t ON t.id=e.trade_id WHERE t.environment=? GROUP BY e.trade_id HAVING "
        "SUM(e.status!='closed')=0) GROUP BY method ORDER BY r DESC", (env,)).fetchall()
    if done:
        lines.append("Trades where every method has finished (%d):" % done[0]["n"])
        lines += ["  %s: %+.2fR" % (r["method"], r["r"]) for r in done]
    lines.append("No method passed the historical test. Do not act on a few trades.")
    return "\n".join(lines)


def summary(conn, note=""):
    lines = ["🔬 Forward research (signals only, no orders). Rules %s, since 2026-12-26." % VERSION]
    for name, tf in CANDIDATES.items():
        rows = conn.execute("SELECT r, status, portfolio_ok, late FROM research_signals WHERE strategy=? AND version=?",
                            (name, VERSION)).fetchall()
        done = [r["r"] for r in rows if r["status"] == "closed"]
        lines.append("%s %s: %d signals, %d open, %d closed%s | %d fit portfolio limits, %d recorded late" % (
            name, tf, len(rows), len(rows) - len(done), len(done),
            ", average %+.2fR" % (sum(done) / len(done)) if done else "", sum(r["portfolio_ok"] for r in rows),
            sum(r["late"] for r in rows)))
    lines.append("Judge nothing before 3 months and 50 closed trades.")
    if note:
        lines.append("Last data read: " + note)
    return "\n".join(lines)


def export_csv(conn):
    buf = io.StringIO()
    w = csv.writer(buf)
    cur = conn.execute("SELECT * FROM research_signals ORDER BY signal_time, id")
    w.writerow([d[0] for d in cur.description])
    w.writerows([list(r) for r in cur.fetchall()])
    return buf.getvalue().encode()


def regime_text(conn, symbol=None):
    def latest(scope, tf):
        return conn.execute("SELECT * FROM regime_history WHERE scope=? AND timeframe=? ORDER BY bar_time DESC LIMIT 1",
                            (scope, tf)).fetchone()

    def when(row, tf):
        return time.strftime("%d %b %H:%M", time.gmtime((row["bar_time"] + rg.TF_MS[tf]) / 1000))
    if symbol:
        lines = ["Regime for %s (labels describe the past; they are not predictions)" % symbol]
        rows = {tf: latest(symbol, tf) for tf in FRAMES}
        for tf, row in rows.items():
            lines.append("%s (closed %s UTC): %s" % (tf, when(row, tf), row["explanation"]) if row else "%s: no record yet" % tf)
        if rows["4h"] and rows["1d"]:
            lines.append("4h and daily together: " + rg.combined(json.loads(rows["4h"]["record_json"]),
                                                                  json.loads(rows["1d"]["record_json"])))
        return "\n".join(lines)
    m = latest("MARKET", "1d")
    if not conn.execute("SELECT 1 FROM regime_history LIMIT 1").fetchone():
        return "No regime record yet. It appears after the first research data read (within about 30 minutes)."
    lines = ["Market (closed %s UTC): %s" % (when(m, "1d"), m["explanation"]) if m
             else "Market: unknown (needs BTC and at least %d coins with enough history)" % rg.PARAMS["min_coins"]]
    for r in conn.execute("SELECT DISTINCT scope FROM regime_history WHERE scope!='MARKET' ORDER BY scope").fetchall():
        d, f = latest(r["scope"], "1d"), latest(r["scope"], "4h")
        lines.append("%s: daily %s, 4h %s" % (r["scope"].split("/")[0], d["label"] if d else "?", f["label"] if f else "?"))
    lines.append("Send /conditions BTC for the reasons. Regimes do not select or block any strategy.")
    return "\n".join(lines)
