"""Layer 5: position sizing and trading limits."""
from astra_db import get_state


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


def fit_size(conn, settings, equity, free_cash, entry, qty, environment):
    """Cut a position down to what cash and the exposure cap allow. Returns (qty, reason).
    A position is never cut below half of its risk-based size: below that, it is skipped instead."""
    room = equity * settings.risk.max_exposure_pct / 100.0 - open_exposure(conn, environment)
    limit = max(0.0, min(room, free_cash * 0.99))
    if qty * entry <= limit:
        return qty, ""
    scaled = limit / entry if entry > 0 else 0.0
    why = "exposure cap" if room < free_cash * 0.99 else "free cash"
    if scaled < qty * 0.5:
        return 0.0, "not enough %s ($%.0f available, $%.0f needed)" % (why, limit, qty * entry)
    return scaled, "sized down to fit %s" % why


def can_open(conn, settings, equity, symbol, environment, new_risk=0.0):
    if get_state(conn, "halted", "0") == "1":
        return False, "emergency stop is active"
    open_rows = conn.execute(
        "SELECT symbol FROM trades WHERE status='open' AND environment=?", (environment,)).fetchall()
    if len(open_rows) >= settings.risk.maximum_open_trades:
        return False, "maximum open trades reached"
    if symbol in [r["symbol"] for r in open_rows]:
        return False, "already holding %s" % symbol
    if (open_risk(conn, environment) + new_risk) > equity * settings.risk.max_open_risk_pct / 100.0 + 1e-9:
        return False, "combined open risk limit reached"
    row = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) AS p FROM trades WHERE status='closed' AND environment=? "
        "AND date(closed_at)=date('now')", (environment,)).fetchone()
    if row["p"] <= -equity * settings.risk.daily_loss_limit_pct / 100.0:
        return False, "daily loss limit reached"
    week = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) AS p FROM trades WHERE status='closed' AND environment=? "
        "AND closed_at >= datetime('now','-7 days')", (environment,)).fetchone()
    if week["p"] <= -equity * settings.risk.weekly_loss_limit_pct / 100.0:
        return False, "weekly loss limit reached"
    n = settings.risk.max_consecutive_losses
    last = conn.execute(
        "SELECT pnl, (julianday('now') - julianday(closed_at)) * 24 AS hours_ago FROM trades "
        "WHERE status='closed' AND environment=? ORDER BY closed_at DESC, id DESC LIMIT ?", (environment, n)).fetchall()
    if len(last) == n and all(r["pnl"] <= 0 for r in last) and last[0]["hours_ago"] < settings.risk.loss_pause_hours:
        return False, "consecutive-loss pause (%d losses in a row)" % n
    return True, ""
