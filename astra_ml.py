"""Stage 8: advisory machine learning. Pure Python, no orders, and nothing here is read by the trading logic."""
import json
import math
import os

import astra_backtest as bt
import astra_regime as rg

MODEL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ml_models.json")
STRATEGIES = {"live": ("breakout", "oversold_bounce", "pullback", "trend_momentum"),
              "candidates": ("tsmom", "squeeze", "vol_breakout", "breakout")}
TREND = {"strong_down": -2, "weak_down": -1, "sideways": 0, "weak_up": 1, "strong_up": 2}
FRAMES = ("1h", "4h", "1d")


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


def load_models(path=MODEL_FILE):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def probability(model, values):
    """Logistic regression from stored numbers. None if a feature is missing."""
    total = model["intercept"]
    for name, mean, scale, weight in zip(model["features"], model["mean"], model["scale"], model["coef"]):
        if name not in values:
            return None
        total += weight * (values[name] - mean) / scale
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, total))))


def score_new(conn, data, env, now_ms, models=None):
    """Score research signals and the bot's demo trades once each. Writes ml_predictions only."""
    models = load_models() if models is None else models
    if not models:
        return 0
    todo = []
    for dataset, sql, params in (
            ("candidates", "SELECT id, symbol, strategy, entry, stop, signal_time AS at FROM research_signals", ()),
            ("live", "SELECT id, symbol, strategy, entry_price AS entry, stop_loss AS stop, "
                     "CAST(strftime('%s', opened_at) AS INTEGER) * 1000 AS at FROM trades WHERE environment=? AND parent_id IS NULL",
             (env,))):
        model = models.get(dataset)
        if not model:
            continue
        seen = {r[0] for r in conn.execute("SELECT ref_id FROM ml_predictions WHERE dataset=? AND model_version=?",
                                           (dataset, model["version"]))}
        todo += [(dataset, model, r) for r in conn.execute(sql, params).fetchall() if r["id"] not in seen and r["at"]]
    if not todo:
        return 0
    closed = {s: {tf: [b for b in frames[tf] if b["time"] + rg.TF_MS[tf] <= now_ms] for tf in FRAMES}
              for s, frames in data.items()}
    ctx, added = context(closed), 0
    for dataset, model, r in todo:
        values = features(ctx, r["symbol"], r["at"], r["entry"], r["stop"], r["strategy"], dataset)
        p = probability(model, values) if values else None
        if p is None:
            continue
        conn.execute("INSERT OR IGNORE INTO ml_predictions(dataset, ref_id, model_version, signal_time, probability, would_keep, "
                     "features_json) VALUES(?,?,?,?,?,?,?)", (dataset, r["id"], model["version"], r["at"], p,
                                                              int(p >= model["threshold"]), json.dumps(values)))
        added += 1
    conn.commit()
    return added


def report(conn, forward_start, models=None):
    """Model cards, the historical verdict and how forward predictions have done."""
    models = load_models() if models is None else models
    lines = ["🤖 ML (advice only: it cannot place, block or size a trade)"]
    if not models:
        return lines[0] + "\nNo model file (ml_models.json)."
    for dataset, m in sorted(models.items()):
        lines.append("\n%s signals: model %s, trained on %d trades to %s" % (dataset, m["version"], m["rows"], m["trained_to"]))
        lines.append("Historical test: %s" % m["verdict"])
        source = ("research_signals t ON t.id=p.ref_id AND t.status='closed'" if dataset == "candidates"
                  else "trades t ON t.id=p.ref_id AND t.status='closed'")
        rows = conn.execute("SELECT p.probability AS p, p.would_keep AS k, t.%s AS r FROM ml_predictions p JOIN %s WHERE "
                            "p.dataset=? AND p.model_version=? AND p.signal_time>=?" % (
                                "r" if dataset == "candidates" else "r_multiple", source),
                            (dataset, m["version"], forward_start)).fetchall()
        rows = [r for r in rows if r["r"] is not None]
        if not rows:
            lines.append("Forward: no closed scored signals yet.")
            continue
        wins = [r["r"] > 0 for r in rows]
        brier = sum((r["p"] - w) ** 2 for r, w in zip(rows, wins)) / len(rows)
        guess = sum((m["base_rate"] - w) ** 2 for w in wins) / len(rows)

        def mean(keep):
            v = [r["r"] for r in rows if r["k"] == keep]
            return "%+.2fR (%d)" % (sum(v) / len(v), len(v)) if v else "none"
        lines.append("Forward, %d closed: would keep %s, would skip %s. Probability error %.3f against %.3f for guessing the "
                     "average%s." % (len(rows), mean(1), mean(0), brier, guess, "" if len(rows) >= 100 else " (too few to judge)"))
    return "\n".join(lines)
