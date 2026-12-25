"""Layer 5: position sizing and trading limits."""
from astra_db import get_state
from astra_features import correlation
from astra_features import _returns as returns


def position_size(equity, entry, stop, risk_pct, max_alloc_pct=40.0, fee_rate=0.0):
    risk_per_unit = entry - stop + fee_rate * (entry + stop)          # the loss per coin if the stop is hit, fees included
    if risk_per_unit <= 0 or entry <= 0:
        return 0.0
    qty = (equity * risk_pct / 100.0) / risk_per_unit
    cap = (equity * max_alloc_pct / 100.0) / entry
    return min(qty, cap)


def open_risk(conn, environment):
    """Money at risk right now: what the open trades would lose if every stop were hit."""
    row = conn.execute(
        "SELECT COALESCE(SUM(qty * (entry_price - stop_loss)), 0) AS r FROM trades "
        "WHERE status='open' AND environment=?", (environment,)).fetchone()
    return max(row["r"], 0.0)


def open_exposure(conn, environment):
    """Money currently tied up in open positions (at their entry prices)."""
    row = conn.execute("SELECT COALESCE(SUM(qty * entry_price), 0) AS e FROM trades "
                       "WHERE status='open' AND environment=?", (environment,)).fetchone()
    return row["e"]


def cap_size(risk, equity, free_cash, exposure, entry, qty):
    """Cut a position down to what cash and the exposure cap allow. Returns (qty, reason).
    A position is never cut below half of its risk-based size: below that, it is skipped instead."""
    room = equity * risk.max_exposure_pct / 100.0 - exposure
    limit = max(0.0, min(room, free_cash * 0.99))
    if qty * entry <= limit:
        return qty, ""
    scaled = limit / entry if entry > 0 else 0.0
    why = "exposure cap" if room < free_cash * 0.99 else "free cash"
    if scaled < qty * 0.5:
        return 0.0, "not enough %s ($%.0f available, $%.0f needed)" % (why, limit, qty * entry)
    return scaled, "sized down to fit %s" % why


def fit_size(conn, settings, equity, free_cash, entry, qty, environment):
    return cap_size(settings.risk, equity, free_cash, open_exposure(conn, environment), entry, qty)


def check_limits(risk, equity, held, symbol, open_risk_now, new_risk, pnl_today, pnl_week, recent):
    """The trading limits, shared by live trading and the portfolio backtest. `held` is the list of symbols open now;
    `recent` is [(pnl, hours_ago)] of the last closed positions, newest first."""
    if len(held) >= risk.maximum_open_trades:
        return False, "maximum open trades reached"
    if symbol in held:
        return False, "already holding %s" % symbol
    if (open_risk_now + new_risk) > equity * risk.max_open_risk_pct / 100.0 + 1e-9:
        return False, "combined open risk limit reached"
    if pnl_today <= -equity * risk.daily_loss_limit_pct / 100.0:
        return False, "daily loss limit reached"
    if pnl_week <= -equity * risk.weekly_loss_limit_pct / 100.0:
        return False, "weekly loss limit reached"
    n = risk.max_consecutive_losses
    last = recent[:n]
    if len(last) == n and all(p <= 0 for p, _ in last) and last[0][1] < risk.loss_pause_hours:
        return False, "consecutive-loss pause (%d losses in a row)" % n
    return True, ""


def too_correlated(risk, candidate_closes, held_closes):
    """'' or why a new position adds too much of the same bet. Off unless max_correlation is above 0."""
    if risk.max_correlation <= 0 or len(held_closes) < risk.max_correlated_positions:
        return ""
    alike = 0
    for closes in held_closes:
        n = min(len(candidate_closes), len(closes))
        c = correlation(returns(candidate_closes[-n:]), returns(closes[-n:])) if n > 10 else None
        alike += c is None or c >= risk.max_correlation          # unknown counts as correlated
    if alike >= risk.max_correlated_positions:
        return "already holding %d positions that move together with this coin" % alike
    return ""


def can_open(conn, settings, equity, symbol, environment, new_risk=0.0):
    if get_state(conn, "halted", "0") == "1":
        return False, "emergency stop is active"
    held = [r["symbol"] for r in conn.execute(
        "SELECT symbol FROM trades WHERE status='open' AND environment=?", (environment,))]
    today = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) AS p FROM trades WHERE status='closed' AND environment=? "
        "AND date(closed_at)=date('now')", (environment,)).fetchone()["p"]
    week = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) AS p FROM trades WHERE status='closed' AND environment=? "
        "AND closed_at >= datetime('now','-7 days')", (environment,)).fetchone()["p"]
    recent = [(r["pnl"], r["hours_ago"]) for r in conn.execute(
        "SELECT pnl, (julianday('now') - julianday(closed_at)) * 24 AS hours_ago FROM closed_positions "
        "WHERE environment=? ORDER BY closed_at DESC, id DESC LIMIT ?", (environment, settings.risk.max_consecutive_losses))]
    return check_limits(settings.risk, equity, held, symbol, open_risk(conn, environment), new_risk, today, week, recent)
