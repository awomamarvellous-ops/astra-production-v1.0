"""Layer 9a: records every decision so ASTRA can be audited and can learn from it.
Hypothetical outcomes live in their own tables and are NEVER mixed into real trade statistics."""
import json
import logging

from astra_exchange import ExchangeError

log = logging.getLogger("astra")
FEE_ROUND_TRIP = 0.002        # 0.1% each side
OUTCOME_RR = 2.0              # baseline barrier: target = 2R, stop = 1R (R = 1.5 x ATR)
OUTCOME_HORIZON = 48          # hourly candles (two days)
FEATURE_COLUMNS = ["regime", "volatility", "trend_4h", "adx_1h", "adx_4h", "rsi_1h", "macd_hist", "atr_pct",
                   "atr_percentile", "ema20_dist", "ema50_dist", "vwap_dist", "volume_ratio", "btc_corr", "hour_utc"]


def record_model_version(conn, settings):
    params = {"strategy": settings.strategy.__dict__ if hasattr(settings.strategy, "__dict__") else str(settings.strategy),
              "risk": settings.risk.__dict__ if hasattr(settings.risk, "__dict__") else str(settings.risk),
              "outcome_rr": OUTCOME_RR, "outcome_horizon": OUTCOME_HORIZON}
    conn.execute("INSERT OR IGNORE INTO model_versions(version, params) VALUES(?, ?)",
                 (settings.strategy.version, json.dumps(params, default=str)))
    conn.commit()


def record_decision(conn, symbol, candle_time, feats, version):
    """One row per coin per closed candle, plus a pending triple-barrier outcome. Returns the decision id."""
    price, atr = feats["price"], feats["atr"]
    cols = ["symbol", "candle_time", "price", "atr", "strategy_version"] + FEATURE_COLUMNS
    vals = [symbol, int(candle_time), price, atr, version] + [feats.get(c) for c in FEATURE_COLUMNS]
    conn.execute("INSERT OR IGNORE INTO decision_points(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))), vals)
    did = conn.execute("SELECT id FROM decision_points WHERE symbol=? AND candle_time=?", (symbol, int(candle_time))).fetchone()[0]
    if atr:
        risk = 1.5 * atr
        conn.execute("INSERT OR IGNORE INTO signal_outcomes(decision_id, entry, stop, target, risk_pct, rr, horizon_bars) "
                     "VALUES(?,?,?,?,?,?,?)", (did, price, price - risk, price + OUTCOME_RR * risk, risk / price, OUTCOME_RR, OUTCOME_HORIZON))
    conn.commit()
    return did


def record_order(conn, environment, symbol, side, strategy, requested_qty, requested_price, filled_qty, avg_price,
                 fee, latency_ms, status, trade_id=None, order_id=None, note=""):
    slip = 0.0
    if requested_price and avg_price:
        slip = (avg_price - requested_price) / requested_price * 100 * (1 if side.lower() == "buy" else -1)
    conn.execute(
        "INSERT INTO execution_orders(environment, trade_id, symbol, side, strategy, requested_qty, requested_price, "
        "filled_qty, avg_price, fee, slippage_pct, latency_ms, status, order_id, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (environment, trade_id, symbol, side, strategy, requested_qty, requested_price, filled_qty, avg_price, fee,
         slip, latency_ms, status, order_id, note))
    conn.commit()


def record_risk_event(conn, environment, kind, detail, symbol=None):
    conn.execute("INSERT INTO risk_events(environment, kind, symbol, detail) VALUES(?,?,?,?)",
                 (environment, kind, symbol, detail))
    conn.commit()


def record_portfolio(conn, environment, equity, open_trades, open_risk, exposure, realised_today, drawdown_pct):
    conn.execute("INSERT INTO portfolio_snapshots(environment, equity, open_trades, open_risk, exposure, realised_today, "
                 "drawdown_pct) VALUES(?,?,?,?,?,?,?)",
                 (environment, equity, open_trades, open_risk, exposure, realised_today, drawdown_pct))
    conn.commit()


def walk_barriers(candles, entry, stop, target, horizon, rr):
    """Triple-barrier labelling on candles AFTER the decision. Returns None while still undecided.
    If one candle touches both barriers, the stop is assumed to hit first (conservative)."""
    risk = entry - stop
    mfe = mae = 0.0
    for i, c in enumerate(candles[:horizon], start=1):
        mfe = max(mfe, (c["high"] - entry) / risk)
        mae = max(mae, (entry - c["low"]) / risk)
        if c["low"] <= stop:
            return {"outcome": "stop", "bars": i, "mfe": mfe, "mae": mae, "final_r": -1.0}
        if c["high"] >= target:
            return {"outcome": "target", "bars": i, "mfe": mfe, "mae": mae, "final_r": rr}
    if len(candles) >= horizon:
        return {"outcome": "time", "bars": horizon, "mfe": mfe, "mae": mae,
                "final_r": (candles[horizon - 1]["close"] - entry) / risk}
    return None


def resolve_outcomes(conn, market, max_symbols=6):
    """Looks at pending decision points and labels the ones whose barrier or horizon has been reached."""
    rows = conn.execute("SELECT o.*, d.symbol, d.candle_time FROM signal_outcomes o JOIN decision_points d "
                        "ON d.id=o.decision_id WHERE o.status='pending' ORDER BY d.candle_time").fetchall()
    by_symbol = {}
    for r in rows:
        by_symbol.setdefault(r["symbol"], []).append(r)
    resolved = 0
    for sym in list(by_symbol)[:max_symbols]:
        try:
            candles = market.get_candles(sym, "1h", 200)[:-1]          # closed candles only
        except ExchangeError as exc:
            log.warning("outcome check skipped for %s: %s", sym, exc)
            continue
        for r in by_symbol[sym]:
            after = [c for c in candles if c["time"] > r["candle_time"]]
            res = walk_barriers(after, r["entry"], r["stop"], r["target"], r["horizon_bars"], r["rr"])
            if res is None:
                if candles and candles[0]["time"] > r["candle_time"]:      # too old to ever be labelled
                    conn.execute("UPDATE signal_outcomes SET status='expired' WHERE decision_id=?", (r["decision_id"],))
                continue
            conn.execute("UPDATE signal_outcomes SET status='resolved', outcome=?, bars_to_hit=?, mfe_r=?, mae_r=?, "
                         "final_r=?, resolved_at=datetime('now') WHERE decision_id=?",
                         (res["outcome"], res["bars"], res["mfe"], res["mae"], res["final_r"], r["decision_id"]))
            resolved += 1
    conn.commit()
    return resolved
