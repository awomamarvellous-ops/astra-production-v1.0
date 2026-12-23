"""Layer 13c: Telegram commands for historical data and backtests. The heavy work runs in a background thread so the bot
keeps answering, and it never touches Astra's real database (only history.db)."""
import csv
import io
import logging
import threading
import time
import traceback
import zipfile

import astra_backtest as bt
import astra_history as hist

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


def cmd_data(bot, args, get=None):
    sub = args[0].lower() if args else "status"
    path = hist.history_path(bot.s.db_path)
    if sub == "status":
        rows = hist.status(hist.connect_history(path))
        if not rows:
            return "No history yet. Send /data load 180 to download 180 days of hourly candles from Bybit (free and public)."
        out = ["🗄 Stored hourly candles (Bybit spot, closed candles only)"]
        conn = hist.connect_history(path)
        for r in rows:
            gaps = hist.count_gaps(hist.load_candles(conn, r["symbol"]))
            out.append("%s: %d bars, %s to %s%s" % (r["symbol"], r["n"], _day(r["first"]), _day(r["last"]),
                                                    (", %d missing hours" % gaps) if gaps else ""))
        out.append("This file is separate from Astra's records and is not part of the Telegram backup. Send /data load 180 to extend it.")
        return "\n".join(out)
    if sub == "load":
        if _busy():
            return "A %s job is already running. I will message you when it finishes." % RUN["name"]
        days = _clamp(args, 1, 180, 30, 3000)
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
                bot.say("History download finished: %d new bars across %d coins for the last %d days.%s\nNext: /backtest" % (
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


def build_report(days, coins, results, base, t0, t1):
    lines = ["🧪 Backtest: last %d days, %d coins, closed candles only, fees 0.10%% per side plus 0.04%% slippage per side" % (days, coins),
             "Every result is in R: 1R = the planned loss at the stop, fees included.", ""]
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
        lines.append("  verdict: " + bt.verdict(s, fl))
    b = bt.summarize(base)
    if b["n"]:
        lines += ["", "Yardstick - a blind entry on EVERY hour with the same exits: %d entries, win rate %.0f%%, expectancy %+.2fR." % (
            b["n"], b["win_rate"], b["expectancy"]),
            "A strategy only shows skill if it beats this clearly, and in most quarters, not just overall."]
    lines += ["", "One period is a test, not a promise. Anything promising must still be confirmed on data it has never seen."]
    return "\n".join(lines)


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
    days = _clamp(args, 0, 120, 30, 3000)
    path = hist.history_path(bot.s.db_path)
    conn = hist.connect_history(path)
    symbols = [s for s in _symbols(bot) if len(hist.load_candles(conn, s)) >= WARMUP + 24 * 7]
    if not symbols:
        return "Not enough stored history yet. Send /data load 180 first."

    def job():
        try:
            local = hist.connect_history(path)
            strat, regime = strategies, regime_fn
            if strat is None:
                from astra_strategies import STRATEGIES as strat
            if regime is None:
                from astra_features import compute_features

                def regime(c1, c4):
                    f = compute_features(c1, c4, None, is_btc=True)
                    return f["regime"] if f else ""
            results, base, t0, t1 = {n: [] for n in strat}, [], None, None
            for k, sym in enumerate(symbols, 1):
                all_bars = hist.load_candles(local, sym)
                bars = all_bars[-(days * 24 + WARMUP):]
                if len(bars) <= WARMUP:
                    continue
                t0 = bars[WARMUP]["time"] if t0 is None else min(t0, bars[WARMUP]["time"])
                t1 = max(t1 or 0, bars[-1]["time"])
                for name, fn in strat.items():
                    trades, _ = bt.run_symbol(sym, bars, fn, bot.s.strategy, regime, warmup=WARMUP)
                    results[name] += trades
                base += bt.baseline(sym, bars, warmup=WARMUP)
                if k == max(1, len(symbols) // 2) and len(symbols) > 2:
                    bot.say("Backtest %d%% done (%d of %d coins)..." % (k * 100 // len(symbols), k, len(symbols)))
            bot.say(build_report(days, len(symbols), results, base, t0, t1))
            data = trades_csv(results)
            bot.api.send_document(bot.s.owner_id, "backtest_trades.csv", data, "Every simulated trade (hypothetical, never mixed with real ones)")
        except Exception:
            log.error("backtest failed:\n%s", traceback.format_exc())
            bot.say("The backtest failed. It was logged; send /backtest again.")

    RUN["thread"], RUN["name"] = threading.Thread(target=job, daemon=True), "backtest"
    RUN["thread"].start()
    return "Backtest started on %d coins, %d days, in the background. A full run can take several minutes on the free host; I will message you with the result." % (
        len(symbols), days)
