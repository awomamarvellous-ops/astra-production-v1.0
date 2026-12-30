"""Stage 8: advisory machine learning. Pure Python, no orders, and nothing here is read by the trading logic."""
import calendar
import hashlib
import json
import math
import os
import time

import astra_backtest as bt
import astra_regime as rg
from astra_db import get_state, set_state

MODEL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ml_models.json")
STRATEGIES = {"live": ("breakout", "oversold_bounce", "pullback", "trend_momentum"),
              "candidates": ("tsmom", "squeeze", "vol_breakout", "breakout")}
TREND = {"strong_down": -2, "weak_down": -1, "sideways": 0, "weak_up": 1, "strong_up": 2}
FRAMES = ("1h", "4h", "1d")
EXPECTED = {"candidates": "lr-f312cd37", "live": "lr-46f403ed"}          # the frozen models; anything else is refused
# walk-forward 2023 to mid-2025, from the step 6 audit: (Brier score of the model, Brier score of quoting the average)
CALIBRATION = {"candidates": (0.2442, 0.2256), "live": (0.2275, 0.2229)}
ENTRIES_OFF = "strategy entries are switched off (unvalidated strategies)"   # how the bot records a signal it did not buy
MAX_LATE = 2 * 3_600_000            # a recorded signal scored later than this is not prospective


def context(bars_by_symbol):
    """{symbol: {timeframe: closed bars}} -> regime records used to build features."""
    records, daily = {}, {}
    for sym, frames in bars_by_symbol.items():
        for tf in FRAMES:
            rows = rg.classify(frames[tf], tf)
            records[sym, tf] = ({r["time"]: r for r in rows if r}, [r["time"] for r in rows if r])
            if tf == "1d":
                daily[sym] = (frames[tf], rows)
    market = rg.market(daily) if daily else {}
    return records, (market, sorted(market))


def _record(ctx, sym, tf, at):
    if (sym, tf) not in ctx[0]:
        return None
    r = rg.latest_closed(*ctx[0][sym, tf], tf, at)
    return r if r and at - r["time"] <= 3 * rg.TF_MS[tf] else None          # stale data is missing data


def features(ctx, sym, at, entry, stop, strategy, dataset):
    """What was known at time `at`. Returns {name: value}, or None when anything needed is missing."""
    out = {}
    for tf in FRAMES:
        r = _record(ctx, sym, tf, at)
        if r is None:
            return None
        f = r["features"]
        out.update({tf + "_trend": TREND[r["trend"]], tf + "_adx": f["adx"], tf + "_atr_pct": f["atr_pct"],
                    tf + "_atr_rank": f["atr_rank"], tf + "_bb_width": f["bb_width"], tf + "_momentum": f["momentum_30"],
                    tf + "_volume": min(f["volume_ratio"], 20.0), tf + "_vs_sma50": f["close"] / f["sma50"] - 1,
                    tf + "_vs_sma100": f["close"] / f["sma100"] - 1})
    btc4, btc1 = _record(ctx, "BTC/USDT", "4h", at), _record(ctx, "BTC/USDT", "1d", at)
    market = rg.latest_closed(*ctx[1], "1d", at)
    if not (btc4 and btc1 and market) or not 0 < stop < entry:
        return None
    hour = (at // 3_600_000) % 24
    out.update({"btc4_trend": TREND[btc4["trend"]], "btc4_momentum": btc4["features"]["momentum_30"],
                "btc1_trend": TREND[btc1["trend"]], "btc1_momentum": btc1["features"]["momentum_30"],
                "btc1_atr_rank": btc1["features"]["atr_rank"], "breadth": market["breadth"],
                "relative_momentum": out["1d_momentum"] - btc1["features"]["momentum_30"],
                "stop_pct": (entry - stop) / entry, "cost_r": 2 * (bt.FEE + bt.SLIP) * entry / (entry - stop),
                "hour_sin": math.sin(hour / 24 * 2 * math.pi), "hour_cos": math.cos(hour / 24 * 2 * math.pi)})
    for name in STRATEGIES[dataset]:
        out["is_" + name] = 1.0 if strategy == name else 0.0
    return out


def checksum(model):
    body = {k: v for k, v in model.items() if k not in ("version", "verdict")}
    return "lr-" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:8]


def check_models(path=None):
    """(models that match their pinned version and contents, {name: problem})."""
    try:
        with open(path or MODEL_FILE, encoding="utf-8") as fh:
            found = json.load(fh)
        if not isinstance(found, dict):
            raise ValueError
    except FileNotFoundError:
        return {}, {"model file": "missing"}
    except (OSError, ValueError):
        return {}, {"model file": "corrupt"}
    good, problems = {}, {}
    for name, want in EXPECTED.items():
        model = found.get(name)
        if model is None:
            problems[name] = "missing"
        else:
            try:
                ok = model["version"] == want and checksum(model) == want
            except (KeyError, TypeError, AttributeError):
                ok = False
            if ok:
                good[name] = model
            else:
                problems[name] = "checksum mismatch"
    return good, problems


def load_models(path=None):
    return check_models(path)[0]


def ensure(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS ml_signal_log(dataset TEXT NOT NULL, ref_id INTEGER NOT NULL, model_version TEXT "
                 "NOT NULL, status TEXT NOT NULL, reason TEXT, signal_time INTEGER, processed_at INTEGER, delay_ms INTEGER, "
                 "PRIMARY KEY(dataset, ref_id, model_version))")
    conn.execute("CREATE TABLE IF NOT EXISTS ml_shadow(signal_id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, strategy TEXT, "
                 "signal_time INTEGER NOT NULL, scored_at INTEGER NOT NULL, model_version TEXT NOT NULL, probability REAL NOT "
                 "NULL, would_keep INTEGER NOT NULL, ref_entry REAL, stop REAL, target REAL, entry_time INTEGER, entry REAL, "
                 "status TEXT NOT NULL, exit_time INTEGER, r REAL)")


def _log(conn, dataset, ref, version, status, reason, signal_time, now_ms):
    """One row per signal and model. A score is never overwritten by a later failure."""
    conn.execute(
        "INSERT INTO ml_signal_log VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(dataset, ref_id, model_version) DO UPDATE SET "
        "status=excluded.status, reason=excluded.reason, processed_at=excluded.processed_at, delay_ms=excluded.delay_ms "
        "WHERE ml_signal_log.status!='scored'",
        (dataset, ref, version, status, reason, signal_time, now_ms, None if signal_time is None else now_ms - signal_time))


def _why(data, sym, values, stop, entry):
    if values is not None:
        return "a feature the model needs is missing"
    if sym not in data:
        return "no candle data for this coin"
    if not 0 < (stop or 0) < (entry or 0):
        return "entry or stop price is not usable"
    return "history too short or stale at the signal time"


def _closed(data, now_ms):
    return {s: {tf: [b for b in frames[tf] if b["time"] + rg.TF_MS[tf] <= now_ms] for tf in FRAMES} for s, frames in data.items()}


def probability(model, values):
    """Logistic regression from stored numbers. None if a feature is missing."""
    total = model["intercept"]
    for name, mean, scale, weight in zip(model["features"], model["mean"], model["scale"], model["coef"]):
        if name not in values:
            return None
        total += weight * (values[name] - mean) / scale
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, total))))


def score_new(conn, data, env, now_ms, models=None, clock=time.time):
    """Score research signals and the bot's demo trades once each, and record why any signal could not be scored."""
    ensure(conn)
    problems = {}
    if models is None:
        models, problems = check_models()
    made = int(clock() * 1000)
    conn.execute("INSERT OR IGNORE INTO ml_signal_log SELECT dataset, ref_id, model_version, 'scored', '', signal_time, "
                 "CAST(strftime('%s', created_at) AS INTEGER) * 1000, CAST(strftime('%s', created_at) AS INTEGER) * 1000 - "
                 "signal_time FROM ml_predictions")
    todo = []
    for dataset, sql, params in (
            ("candidates", "SELECT id, symbol, strategy, entry, stop, signal_time AS at FROM research_signals", ()),
            ("live", "SELECT id, symbol, strategy, entry_price AS entry, stop_loss AS stop, "
                     "CAST(strftime('%s', opened_at) AS INTEGER) * 1000 AS at FROM trades WHERE environment=? AND parent_id IS NULL",
             (env,))):
        model = models.get(dataset)
        rows = conn.execute(sql, params).fetchall()
        if not model:
            why = "model unavailable: %s" % (problems.get(dataset) or problems.get("model file") or "not loaded")
            for r in rows:
                _log(conn, dataset, r["id"], "none", "unscored", why, r["at"], made)
            continue
        seen = {r[0] for r in conn.execute("SELECT ref_id FROM ml_predictions WHERE dataset=? AND model_version=?",
                                           (dataset, model["version"]))}
        todo += [(dataset, model, r) for r in rows if r["id"] not in seen]
    added = 0
    if todo:
        ctx = context(_closed(data, now_ms))
        for dataset, model, r in todo:
            values = features(ctx, r["symbol"], r["at"], r["entry"], r["stop"], r["strategy"], dataset) if r["at"] else None
            p = probability(model, values) if values else None
            if p is None:
                _log(conn, dataset, r["id"], model["version"], "unscored",
                     _why(data, r["symbol"], values, r["stop"], r["entry"]) if r["at"] else "no signal time", r["at"], made)
                continue
            conn.execute("INSERT OR IGNORE INTO ml_predictions(dataset, ref_id, model_version, signal_time, probability, "
                         "would_keep, features_json, created_at) VALUES(?,?,?,?,?,?,?, datetime(?, 'unixepoch'))",
                         (dataset, r["id"], model["version"], r["at"], p, int(p >= model["threshold"]), json.dumps(values),
                          made // 1000))
            _log(conn, dataset, r["id"], model["version"], "scored", "", r["at"], made)
            added += 1
    conn.commit()
    return added


# ---------- shadow evaluation of signals the bot records but does not buy ----------
def shadow_step(conn, data, now_ms, models=None, clock=time.time):
    """Score fresh recorded signals BEFORE their outcome window, then follow them on paper. Writes only ml_* tables."""
    ensure(conn)
    made = int(clock() * 1000)
    since = get_state(conn, "ml_shadow_since", "")
    if not since:
        set_state(conn, "ml_shadow_since", str(made))        # nothing recorded before this is ever forward evidence
        return
    model = (load_models() if models is None else models).get("live")
    version = model["version"] if model else "none"
    fresh = conn.execute(
        "SELECT id, symbol, strategy, entry, stop_loss, take_profit, CAST(strftime('%s', created_at) AS INTEGER) * 1000 AS at "
        "FROM signals WHERE reject_reason=? AND CAST(strftime('%s', created_at) AS INTEGER) * 1000 > ? AND id NOT IN "
        "(SELECT ref_id FROM ml_signal_log WHERE dataset='live_shadow' AND (status='scored' OR reason LIKE 'too late%'))",
        (ENTRIES_OFF, int(since))).fetchall()
    ctx = None
    for r in fresh:
        if made - r["at"] > MAX_LATE:
            earlier = conn.execute("SELECT reason FROM ml_signal_log WHERE dataset='live_shadow' AND ref_id=?", (r["id"],)).fetchone()
            _log(conn, "live_shadow", r["id"], version, "unscored",
                 "too late to be prospective" + ("; earlier: " + earlier[0] if earlier else ""), r["at"], made)
            continue
        if not model:
            _log(conn, "live_shadow", r["id"], version, "unscored", "model unavailable", r["at"], made)
            continue
        ctx = ctx or context(_closed(data, now_ms))
        values = features(ctx, r["symbol"], r["at"], r["entry"], r["stop_loss"], r["strategy"], "live")
        p = probability(model, values) if values else None
        if p is None or not r["take_profit"]:
            _log(conn, "live_shadow", r["id"], version, "unscored",
                 _why(data, r["symbol"], values, r["stop_loss"], r["entry"]) if p is None else "no target", r["at"], made)
            continue
        conn.execute("INSERT OR IGNORE INTO ml_shadow(signal_id, symbol, strategy, signal_time, scored_at, model_version, "
                     "probability, would_keep, ref_entry, stop, target, status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending')",
                     (r["id"], r["symbol"], r["strategy"], r["at"], made, version, p, int(p >= model["threshold"]), r["entry"],
                      r["stop_loss"], r["take_profit"]))
        _log(conn, "live_shadow", r["id"], version, "scored", "", r["at"], made)
    _follow(conn, data, now_ms)
    conn.commit()


def _follow(conn, data, now_ms):
    """Paper outcome: bought at the first hourly open AFTER scoring, then stop or target, costs included."""
    for s in conn.execute("SELECT * FROM ml_shadow WHERE status IN ('pending','open')").fetchall():
        bars = [b for b in data.get(s["symbol"], {}).get("1h", []) if b["time"] + rg.TF_MS["1h"] <= now_ms]
        if not bars:
            continue
        entry_time, entry, stop, target, status = s["entry_time"], s["entry"], s["stop"], s["target"], s["status"]
        if status == "pending":
            first = next((b for b in bars if b["time"] > s["scored_at"]), None)
            if first is None:
                continue
            if bars[0]["time"] > s["scored_at"]:
                conn.execute("UPDATE ml_shadow SET status='lost' WHERE signal_id=?", (s["signal_id"],))
                continue
            entry_time, entry = first["time"], first["open"]
            stop, target = stop + entry - s["ref_entry"], target + entry - s["ref_entry"]     # as the live bot shifts them
            status = "open" if 0 < stop < entry < target else "void"
            conn.execute("UPDATE ml_shadow SET entry_time=?, entry=?, stop=?, target=?, status=? WHERE signal_id=?",
                         (entry_time, entry, stop, target, status, s["signal_id"]))
        if status != "open":
            continue
        if bars[0]["time"] > entry_time:
            conn.execute("UPDATE ml_shadow SET status='lost' WHERE signal_id=?", (s["signal_id"],))      # candles gone
            continue
        for b in bars:
            if b["time"] < entry_time:
                continue
            if b["open"] <= stop or b["low"] <= stop:
                price = min(b["open"], stop)
            elif b["high"] >= target:
                price = target
            else:
                continue
            r = bt.trade_r(entry * (1 + bt.SLIP), stop, price * (1 - bt.SLIP))
            conn.execute("UPDATE ml_shadow SET status='closed', exit_time=?, r=? WHERE signal_id=?", (b["time"], r, s["signal_id"]))
            break


def _cutoff(model, forward_start):
    """Evidence must come after the evaluation start AND after the last day the model learned from."""
    trained = calendar.timegm(time.strptime(model["trained_to"], "%Y-%m-%d")) * 1000 + 86_400_000
    return max(forward_start, trained)


def report(conn, forward_start, models=None):
    """Model cards, the calibration verdict and what the scores have been followed by."""
    ensure(conn)
    problems = {}
    if models is None:
        models, problems = check_models()
    lines = ["🤖 ML (advice only: it cannot place, block or size a trade)",
             "Numbers from these models are an uncalibrated score, not a chance of winning or a confidence."]
    lines += ["⚠️ %s: %s. Scoring with it is OFF." % kv for kv in sorted(problems.items())]
    for dataset, m in sorted(models.items()):
        lines.append("\n%s signals: model %s, trained on %d trades to %s" % (dataset, m["version"], m["rows"], m["trained_to"]))
        got, base = CALIBRATION[dataset]
        lines.append("⚠️ Calibration FAILED: score error %.4f against %.4f for quoting the average (lower is better)." % (got, base))
        lines.append("Keep/skip rule in the historical test (not the score itself): %s" % m["verdict"])
        cut_at = _cutoff(m, forward_start)
        if dataset == "candidates":
            sql = ("SELECT p.would_keep AS k, t.r AS r FROM ml_predictions p JOIN research_signals t ON t.id=p.ref_id AND "
                   "t.status='closed' WHERE p.dataset=? AND p.model_version=? AND p.signal_time>=? AND "
                   "CAST(strftime('%s', p.created_at) AS INTEGER) * 1000 >= ?")
        else:                                   # whole positions: partial sales are folded into their trade
            sql = ("SELECT p.would_keep AS k, t.r_multiple AS r FROM ml_predictions p JOIN closed_positions t ON t.id=p.ref_id "
                   "WHERE p.dataset=? AND p.model_version=? AND p.signal_time>=? AND "
                   "CAST(strftime('%s', p.created_at) AS INTEGER) * 1000 >= ?")
        lines.append(_results("Forward", conn.execute(sql, (dataset, m["version"], cut_at, cut_at)).fetchall()))
        if dataset == "live":
            shadow = conn.execute("SELECT would_keep AS k, r FROM ml_shadow WHERE status='closed' AND model_version=? AND "
                                  "signal_time>=? AND scored_at>=?", (m["version"], cut_at, cut_at)).fetchall()
            waiting = conn.execute("SELECT COUNT(*) FROM ml_shadow WHERE status IN ('pending','open')").fetchone()[0]
            lines.append(_results("Paper signals (never bought)", shadow) + " Still open: %d." % waiting)
    counts = conn.execute("SELECT status, reason, COUNT(*) AS n FROM ml_signal_log GROUP BY status, reason").fetchall()
    if counts:
        lines.append("\nSignals: scored %d, unscored %d." % (sum(c["n"] for c in counts if c["status"] == "scored"),
                                                             sum(c["n"] for c in counts if c["status"] != "scored")))
        lines += ["  unscored %d: %s" % (c["n"], c["reason"]) for c in counts if c["status"] != "scored"]
        late = conn.execute("SELECT COUNT(*) FROM ml_signal_log WHERE status='scored' AND delay_ms>?", (MAX_LATE,)).fetchone()[0]
        lines.append("  scored more than 2 hours after the signal: %d" % late)
    return "\n".join(lines)


def _results(label, rows):
    rows = [r for r in rows if r["r"] is not None]
    if not rows:
        return "%s: no closed scored signals yet." % label

    def mean(keep):
        v = [r["r"] for r in rows if r["k"] == keep]
        return "%+.2fR (%d)" % (sum(v) / len(v), len(v)) if v else "none"
    return "%s, %d closed: would keep %s, would skip %s%s." % (label, len(rows), mean(1), mean(0),
                                                             "" if len(rows) >= 100 else " (too few to judge)")
