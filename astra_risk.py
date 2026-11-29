"""Layer 5: position sizing and trading limits."""
from astra_db import get_state


def position_size(equity, entry, stop, risk_pct, max_alloc_pct=40.0):
    risk_per_unit = entry - stop
    if risk_per_unit <= 0 or entry <= 0:
        return 0.0
    qty = (equity * risk_pct / 100.0) / risk_per_unit
    cap = (equity * max_alloc_pct / 100.0) / entry
    return min(qty, cap)


def can_open(conn, settings, equity, symbol, environment):
    if get_state(conn, "halted", "0") == "1":
        return False, "emergency stop is active"
    open_rows = conn.execute(
        "SELECT symbol FROM trades WHERE status='open' AND environment=?", (environment,)).fetchall()
    if len(open_rows) >= settings.risk.maximum_open_trades:
        return False, "maximum open trades reached"
    if symbol in [r["symbol"] for r in open_rows]:
        return False, "already holding %s" % symbol
    row = conn.execute(
        "SELECT COALESCE(SUM(pnl),0) AS p FROM trades WHERE status='closed' AND environment=? "
        "AND date(closed_at)=date('now')", (environment,)).fetchone()
    if row["p"] <= -equity * settings.risk.daily_loss_limit_pct / 100.0:
        return False, "daily loss limit reached"
    return True, ""
