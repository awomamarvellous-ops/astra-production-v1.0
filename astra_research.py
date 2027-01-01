"""Layer 13c: Telegram commands for historical data and backtests. The heavy work runs in a background thread so the bot
keeps answering, and it never touches Astra's real database (only history.db)."""
import calendar
import csv
import io
import logging
import threading
import time
import traceback
import zipfile
from bisect import bisect_right

import astra_backtest as bt
import astra_gate
import astra_history as hist
import astra_portfolio as pf

log = logging.getLogger("astra")
RUN = {"thread": None, "name": ""}
WARMUP = 260


def _busy():
    t = RUN["thread"]
    return t is not None and t.is_alive()


def _day(ms):
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000))


def _symbols(bot):
    return list(dict.fromkeys(bot.watchlist() + bot.shadow_list()))


def _clamp(args, index, default, lo, hi):
    if len(args) > index and args[index].isdigit():
        return max(lo, min(hi, int(args[index])))
    return default


def parse_period(args):
    """/backtest [days | all | FROM TO] [nogate]. Returns (spec, gated, error). Nothing is silently replaced or shortened."""
    words = [a.lower() for a in args]
    gated = "nogate" not in words
    words = [w for w in words if w != "nogate"]
    use = "Use /backtest 365, /backtest all, or /backtest 2024-01-01 2024-12-31 (add nogate to ignore the regime gate)."
    if not words:
        return ("days", 120), gated, ""
    if len(words) == 1 and words[0] == "all":
        return ("all",), gated, ""
    if len(words) == 1 and words[0].isdigit():
        n = int(words[0])
        return (("days", n), gated, "") if n >= 30 else (None, gated, "The shortest backtest is 30 days. " + use)
    if len(words) == 2:
        try:
            a, b = (calendar.timegm(time.strptime(w, "%Y-%m-%d")) * 1000 for w in words)
        except ValueError:
            return None, gated, "I could not read those dates. " + use
        return (("range", a, b + 23 * bt.H), gated, "") if b - a >= 29 * 24 * bt.H else (None, gated, "Choose at least 30 days. " + use)
    return None, gated, "I did not understand that period. " + use


def cmd_data(bot, args, get=None):
    sub = args[0].lower() if args else "status"
    path = hist.history_path(bot.s.db_path)
    if sub == "status":
        rows = hist.status(hist.connect_history(path))
        if not rows:
            return "No history yet. Send /data load 180 to download 180 days of hourly candles from Bybit (free and public)."
        out = ["🗄 Stored hourly candles (Bybit spot, closed candles only)"]
        conn = hist.connect_history(path)
        rejected = hist.rejected_counts(conn)
        for r in rows:
            gaps = hist.count_gaps(hist.load_candles(conn, r["symbol"]))
            out.append("%s: %d bars, %s to %s%s" % (r["symbol"], r["n"], _day(r["first"]), _day(r["last"]),
                                                    (", %d missing hours" % gaps) if gaps else ""))
        if rejected:
            out.append("Rejected bad candles kept aside: " + ", ".join("%s %d" % kv for kv in sorted(rejected.items())))
        out.append("This file is separate from Astra's records and is not part of the Telegram backup. Send /data load 180 to extend it.")
        return "\n".join(out)
    if sub == "load":
        if _busy():
            return "A %s job is already running. I will message you when it finishes." % RUN["name"]
        word = args[1].lower() if len(args) > 1 else "180"
        if word == "all":
            days = 4000                                        # further back than Bybit spot history goes
        elif word.isdigit() and 30 <= int(word) <= 4000:
            days = int(word)
        else:
            return "Use /data load 180 (30 to 4000 days) or /data load all."
        symbols = _symbols(bot)

        def job():
            try:
                conn = hist.connect_history(path)
                added, failed = 0, []
                for sym in symbols:
                    try:
                        added += hist.load_symbol(conn, sym, days, get=get)
                    except Exception as exc:
                        failed.append("%s (%s)" % (sym, str(exc)[:60]))
                bot.say("History download finished: %d new bars across %d coins for the last %d days.%s\nCheck /data, then run /backtest all (or /backtest 365)." % (
                    added, len(symbols), days, ("\nCould not load: " + ", ".join(failed)) if failed else ""))
            except Exception:
                log.error("history download failed:\n%s", traceback.format_exc())
                bot.say("The history download failed. It was logged; send /data load again to resume where it stopped.")

        RUN["thread"], RUN["name"] = threading.Thread(target=job, daemon=True), "download"
        RUN["thread"].start()
        return "Downloading %d days of hourly candles for %d coins from Bybit in the background. It resumes if interrupted. I will message you when done." % (
            days, len(symbols))
    if sub == "export":
        conn = hist.connect_history(path)
        rows = hist.status(conn)
        if not rows:
            return "Nothing to export. Send /data load 180 first."
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("README.txt", "Bybit spot hourly candles, closed candles only. time = candle open in UTC milliseconds. One file per coin.\n")
            for r in rows:
                out = io.StringIO()
                w = csv.writer(out)
                w.writerow(["time", "open", "high", "low", "close", "volume"])
                for c in hist.load_candles(conn, r["symbol"]):
                    w.writerow([c["time"], c["open"], c["high"], c["low"], c["close"], c["volume"]])
                z.writestr(r["symbol"].replace("/", "") + "_1h.csv", out.getvalue())
        data = buf.getvalue()
        try:
            bot.api.send_document(bot.s.owner_id, "astra-history.zip", data, "Hourly candles for offline research")
        except Exception as exc:
            return "Could not send the export: %s" % exc
        return "Sent %d coins (%d KB)." % (len(rows), len(data) // 1024 + 1)
    return "Use /data (status), /data load 180 or /data export"


def build_report(title, coins, results, base, t0, t1, coverage=None, gated=""):
    lines = ["🧪 Backtest: %s" % title, "Actual period tested: %s to %s, %d coins." % (_day(t0), _day(t1), coins),
             "Closed candles only; entry at the next hour's open; fees 0.10% and slippage (spread included) 0.04% per side.",
             "Regime gate: %s." % (gated or "not applied"),
             "Each strategy and coin is simulated alone: no capital, position or exposure limits.",
             "Every result is in R: 1R = the planned loss at the stop, fees included.", ""]
    b = bt.summarize(base)
    for name, trades in results.items():
        s = bt.summarize(trades)
        if s["n"] == 0:
            lines.append("%s: no trades" % name)
            continue
        fl = bt.folds(trades, t0, t1)
        lines.append("%s: %d trades, win rate %.0f%% (95%% range %.0f-%.0f%%)" % (name, s["n"], s["win_rate"], s["win_ci"][0], s["win_ci"][1]))
        pf = "%.2f" % s["profit_factor"] if s["profit_factor"] is not None else "n/a"
        lines.append("  avg win %+.2fR, avg loss %+.2fR, expectancy %+.2fR (+/-%.2f), profit factor %s, max drawdown %.1fR" % (
            s["avg_win"], s["avg_loss"], s["expectancy"], 1.96 * s["se"], pf, s["max_dd_r"]))
        lines.append("  by quarter of the period: " + " | ".join(("%+.2fR (%d)" % (e, n)) if e is not None else "none" for n, e in fl))
        regimes = {}
        for t in trades:
            regimes.setdefault(t["regime"] or "unknown", []).append(t["r"])
        parts = ["%s %+.2fR (%d)" % (k, sum(v) / len(v), len(v)) for k, v in sorted(regimes.items(), key=lambda kv: -len(kv[1])) if len(v) >= 10]
        if parts:
            lines.append("  by market regime: " + ", ".join(parts))
        outcome = bt.verdict(s, fl)
        if b["n"]:
            lead = s["expectancy"] - b["expectancy"]
            lines.append("  against blind entry: %+.2fR per trade" % lead)
            if outcome.startswith("promising") and lead < 0.10:
                outcome = "not clearly better than blind entry, so no skill shown"
        lines.append("  verdict: " + outcome)
    if b["n"]:
        lines += ["", "Yardstick - a blind entry on EVERY eligible hour, same entry and holding rules, 1.5xATR stop and 2R target: "
                      "%d entries, win rate %.0f%%, expectancy %+.2fR." % (b["n"], b["win_rate"], b["expectancy"]),
                  "A strategy only shows skill if it beats this clearly, and in most quarters, not just overall."]
    lines += ["", "The +/- ranges treat trades as independent, so they are too narrow.",
              "One period is a test, not a promise. Anything promising must still be confirmed on data it has never seen."]
    if coverage:
        lines += ["", "Actual data per coin:"] + coverage
    return "\n".join(lines)


def chunks(text, limit=3800):
    out = [""]
    for line in text.split("\n"):
        if out[-1] and len(out[-1]) + len(line) + 1 > limit:
            out.append("")
        out[-1] += ("\n" if out[-1] else "") + line
    return out


def trades_csv(results):
    buf = io.StringIO()
    cols = ["symbol", "strategy", "entry_time", "exit_time", "entry", "stop", "target", "exit", "reason", "r", "bars", "score", "regime"]
    w = csv.writer(buf)
    w.writerow(cols)
    for trades in results.values():
        for t in sorted(trades, key=lambda x: x["entry_time"]):
            w.writerow([t[c] for c in cols])
    return buf.getvalue().encode()


def cmd_backtest(bot, args, strategies=None, regime_fn=None):
    if _busy():
        return "A %s job is already running. I will message you when it finishes." % RUN["name"]
    spec, gated, error = parse_period(args)
    if error:
        return error
    path = hist.history_path(bot.s.db_path)
    conn = hist.connect_history(path)
    stored = {r["symbol"]: r for r in hist.status(conn)}
    symbols = [s for s in _symbols(bot) if s in stored and stored[s]["n"] >= WARMUP + 24 * 7]
    if not symbols:
        return "Not enough stored history yet. Send /data load 180 first."
    newest = max(stored[s]["last"] for s in symbols)
    if spec[0] == "days":
        start, end, title = newest - spec[1] * 24 * bt.H + bt.H, newest, "requested the last %d days" % spec[1]
    elif spec[0] == "all":
        start, end, title = 0, newest, "requested all stored history"
    else:
        start, end = spec[1], spec[2]
        title = "requested %s to %s" % (_day(start), _day(end))

    def job():
        try:
            local = hist.connect_history(path)
            strat, regime = strategies, regime_fn
            apply_gate = gated and strat is None and astra_gate.ALLOWED["value"] is not None
            if strat is None:
                from astra_strategies import STRATEGIES as strat
            if regime is None:
                from astra_features import compute_features

                def regime(c1, c4):
                    f = compute_features(c1, c4, None, is_btc=True)
                    return f["regime"] if f else "unknown"
            results, base, t0, t1, cover, tested = {n: [] for n in strat}, [], None, None, [], 0
            for k, sym in enumerate(symbols, 1):
                every = hist.load_candles(local, sym, end_ms=end)
                first = next((i for i, b in enumerate(every) if b["time"] >= start), len(every))
                bars = every[max(0, first - WARMUP):]
                short = sym.split("/")[0]
                if len(bars) <= WARMUP + 24:
                    cover.append("%s: NOT TESTED, too little data in this period" % short)
                    continue
                c = hist.coverage(bars[WARMUP:])
                wanted = (end - start) / bt.H + 1 if start else c["bars"]
                partial = " (only %d%% of the requested period)" % (100 * c["bars"] / wanted) if c["bars"] < 0.99 * wanted else ""
                cover.append("%s: %s to %s, %d days, %d missing hours%s%s" % (
                    short, _day(c["first"]), _day(c["last"]), c["days"], c["missing"],
                    ", %d invalid candles" % c["invalid"] if c["invalid"] else "", partial))
                tested += 1
                t0 = c["first"] if t0 is None else min(t0, c["first"])
                t1 = max(t1 or 0, c["last"])
                memo = {}

                def known(c1, c4, _memo=memo):               # regime of each bar is computed once and shared
                    key = c1[-1]["time"]
                    if key not in _memo:
                        _memo[key] = regime(c1, c4)
                    return _memo[key]
                for name, fn in strat.items():
                    if apply_gate:
                        fn = astra_gate.gate(fn, regime_fn=known)
                    trades, _ = bt.run_symbol(sym, bars, fn, bot.s.strategy, known, warmup=WARMUP)
                    results[name] += trades
                allowed = None
                if apply_gate:
                    all4 = bt.aggregate_4h(bars)
                    ends4 = [b["time"] + 4 * bt.H for b in all4]
                    at = {b["time"]: i for i, b in enumerate(bars)}

                    def allowed(ts):
                        i, n = at[ts], bisect_right(ends4, ts + bt.H)
                        return known(bars[max(0, i - 249):i + 1], all4[max(0, n - 250):n]) in astra_gate.ALLOWED["value"]
                base += bt.baseline(sym, bars, warmup=WARMUP, allowed=allowed)
                if k == max(1, len(symbols) // 2) and len(symbols) > 2:
                    bot.say("Backtest %d%% done (%d of %d coins)..." % (k * 100 // len(symbols), k, len(symbols)))
            if not tested:
                bot.say("Nothing to test: no coin has enough data for that period. Check /data.")
                return
            gate_text = ", ".join(sorted(astra_gate.ALLOWED["value"])) + " only" if apply_gate else ""
            for part in chunks(build_report(title, tested, results, base, t0, t1, cover, gate_text)):
                bot.say(part)
            data = trades_csv(results)
            bot.api.send_document(bot.s.owner_id, "backtest_trades.csv", data, "Every simulated trade (hypothetical, never mixed with real ones)")
        except Exception:
            log.error("backtest failed:\n%s", traceback.format_exc())
            bot.say("The backtest failed. It was logged; send /backtest again.")

    RUN["thread"], RUN["name"] = threading.Thread(target=job, daemon=True), "backtest"
    RUN["thread"].start()
    return "Backtest started on %d coins, %s, in the background. A long run can take a long time on the free host; I will message you with the result." % (
        len(symbols), title)


def portfolio_report(title, gate_text, live, full, blind, coverage, t0, t1, risk):
    def line(name, r):
        pfactor = "%.2f" % r["profit_factor"] if r["profit_factor"] is not None else "n/a"
        return "%s: %+.1f%% return, max drawdown %.1f%%, %d trades, %+.2fR per trade, profit factor %s" % (
            name, r["return_pct"], r["max_dd_pct"], len(r["trades"]), r["expectancy_r"], pfactor)
    lines = ["💼 Portfolio backtest: %s" % title, "Actual period: %s to %s." % (_day(t0), _day(t1)), "Regime gate: %s." % gate_text,
             "One $10,000 account. Risk %.2g%% per trade, at most %d open, exposure cap %.0f%%, live loss limits, $%.0f minimum order."
             % (risk.risk_per_trade_pct, risk.maximum_open_trades, risk.max_exposure_pct, pf.MIN_ORDER),
             "Best-scoring signal per coin; coins taken in watchlist order. Fees 0.10% and slippage 0.04% per side.", "",
             line("As live would run", live)]
    if live["halted_at"]:
        lines.append("  STOPPED by the %.0f%% drawdown limit on %s; no entries after that." % (risk.max_drawdown_pct, _day(live["halted_at"])))
    lines += [line("Without the drawdown stop", full), line("Blind entry, same limits, no stop", blind), ""]
    by = {}
    for c in full["trades"]:
        by.setdefault(c["strategy"], []).append(c)
    lines.append("By strategy (without the stop):")
    lines += ["  %s: %d trades, net $%+.0f, %+.2fR" % (k, len(v), sum(x["pnl"] for x in v), sum(x["r"] for x in v) / len(v))
              for k, v in sorted(by.items())] or ["  no trades"]
    lines.append("Signals not taken: " + (", ".join("%s %d" % kv for kv in sorted(full["refused"].items(), key=lambda kv: -kv[1])) or "none"))
    lines.append("Most open at once: %d | average exposure %.0f%%" % (full["max_open"], full["avg_exposure_pct"]))
    lines += ["", "Simulated, not real trades. Quantity rounding, partial fills and order-book depth are not modelled.", "",
              "Actual data per coin:"] + coverage
    return "\n".join(lines)


def cmd_portfolio(bot, args, strategies=None, regime_fn=None):
    if _busy():
        return "A %s job is already running. I will message you when it finishes." % RUN["name"]
    spec, gated, error = parse_period(args)
    if error:
        return error.replace("/backtest", "/portfolio")
    path = hist.history_path(bot.s.db_path)
    conn = hist.connect_history(path)
    stored = {r["symbol"]: r for r in hist.status(conn)}
    symbols = [s for s in bot.watchlist() if s in stored and stored[s]["n"] >= WARMUP + 24 * 7]     # only coins live would trade
    if not symbols:
        return "Not enough stored history yet. Send /data load 180 first."
    newest = max(stored[s]["last"] for s in symbols)
    if spec[0] == "days":
        start, end, title = newest - spec[1] * 24 * bt.H + bt.H, newest, "requested the last %d days" % spec[1]
    elif spec[0] == "all":
        start, end, title = 0, newest, "requested all stored history"
    else:
        start, end, title = spec[1], spec[2], "requested %s to %s" % (_day(spec[1]), _day(spec[2]))

    def job():
        try:
            local = hist.connect_history(path)
            strat, regime = strategies, regime_fn
            allowed = astra_gate.ALLOWED["value"] if gated else None
            if strat is None:
                from astra_strategies import STRATEGIES as strat
            if regime is None:
                from astra_features import compute_features

                def regime(c1, c4):
                    f = compute_features(c1, c4, None, is_btc=True)
                    return f["regime"] if f else "unknown"
            data, sigs, blind, cover, t0, t1 = {}, {}, {}, [], None, None
            for k, sym in enumerate(symbols, 1):
                every = hist.load_candles(local, sym, end_ms=end)
                first = next((i for i, b in enumerate(every) if b["time"] >= start), len(every))
                bars = every[max(0, first - WARMUP):]
                short = sym.split("/")[0]
                if len(bars) <= WARMUP + 24:
                    cover.append("%s: NOT TESTED, too little data in this period" % short)
                    continue
                c = hist.coverage(bars[WARMUP:])
                cover.append("%s: %s to %s, %d missing hours" % (short, _day(c["first"]), _day(c["last"]), c["missing"]))
                t0 = c["first"] if t0 is None else min(t0, c["first"])
                t1 = max(t1 or 0, c["last"])
                memo = {}

                def known(c1, c4, _memo=memo):
                    key = c1[-1]["time"]
                    if key not in _memo:
                        _memo[key] = regime(c1, c4)
                    return _memo[key]
                sigs[sym] = pf.signals(sym, bars, strat, bot.s.strategy, known, allowed, WARMUP)
                blind[sym] = pf.blind_signals(sym, bars, known, allowed, WARMUP)
                data[sym] = bars[WARMUP:]
                bot.say("Portfolio backtest: %d of %d coins prepared" % (k, len(symbols))) if k % 4 == 0 else None
            if not data:
                bot.say("Nothing to test: no coin has enough data for that period. Check /data.")
                return
            risk = bot.s.risk
            live = pf.simulate(data, sigs, risk)
            full = pf.simulate(data, sigs, risk, halt=False)
            yard = pf.simulate(data, blind, risk, halt=False)
            gate_text = ", ".join(sorted(allowed)) + " only" if allowed is not None else "not applied"
            for part in chunks(portfolio_report(title, gate_text, live, full, yard, cover, t0, t1, risk)):
                bot.say(part)
            buf = io.StringIO()
            cols = ["symbol", "strategy", "entry_time", "exit_time", "qty", "entry", "stop", "target", "exit", "reason", "pnl", "r"]
            w = csv.writer(buf)
            w.writerow(cols)
            w.writerows([[t[c] for c in cols] for t in full["trades"]])
            bot.api.send_document(bot.s.owner_id, "portfolio_trades.csv", buf.getvalue().encode(), "Simulated portfolio trades")
        except Exception:
            log.error("portfolio backtest failed:\n%s", traceback.format_exc())
            bot.say("The portfolio backtest failed. It was logged; send /portfolio again.")

    RUN["thread"], RUN["name"] = threading.Thread(target=job, daemon=True), "portfolio backtest"
    RUN["thread"].start()
    return "Portfolio backtest started on %d watchlist coins, %s. A long period can take a long time on the free host." % (len(symbols), title)
