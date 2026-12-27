"""Layer 11b: accounting. Fills are stored once (by exchange execution id), the ledger is posted from them,
and equity is explained piece by piece instead of as one lump."""
import time

import astra_ledger as led
from astra_db import get_state, set_state
from astra_exchange import ExchangeError


def record_fills(conn, env, symbol, side, order_id, link_id, execs, trade_id=None):
    """Stores each execution once. Safe to call again for the same order: duplicates are ignored."""
    for i, e in enumerate(execs):
        exec_id = e.get("exec_id") or ("%s-%d" % (order_id, i) if str(order_id).startswith("sim-") else "")
        if not exec_id:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO exchange_fills(environment, exec_id, order_id, link_id, symbol, side, qty, price, fee, "
            "fee_coin, exec_time, trade_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (env, exec_id, order_id, link_id, symbol, side, e["qty"], e["price"], e.get("fee", 0.0),
             e.get("fee_coin", ""), e.get("time", 0), trade_id))
    conn.commit()


def price_of(asset, prices):
    return 1.0 if asset in led.STABLES else prices.get(asset)


def ensure_opening(conn, env, wallet, prices):
    """Posts the opening balance once, from what the account actually holds."""
    if led.has_opening(conn, env):
        return False
    holdings = {}
    for asset, qty in wallet.items():
        if qty > 1e-12:
            p = price_of(asset, prices)
            holdings[asset] = (qty, qty * p if p is not None else 0.0)
    led.post_opening(conn, env, holdings)
    set_state(conn, "accounting_since_" + env, int(time.time() * 1000))
    return True


def take_snapshot(conn, env, wallet, prices):
    for asset, qty in wallet.items():
        if qty > 1e-12:
            p = price_of(asset, prices)
            conn.execute("INSERT INTO asset_snapshots(environment, asset, qty, price_usd, value_usd) VALUES(?,?,?,?,?)",
                         (env, asset, qty, p, qty * p if p is not None else None))
    conn.commit()


def opening_reference(conn, env, asset):
    """(qty, usd price) the asset had when the ledger began, or None."""
    r = conn.execute("SELECT qty, usd_value FROM ledger_entries WHERE environment=? AND event='opening' AND asset=?",
                     (env, asset)).fetchone()
    return (r["qty"], r["usd_value"] / r["qty"]) if r and r["qty"] else None


def breakdown(conn, env, wallet, prices, exchange_equity, baseline, deposits):
    """Explains where the equity change came from. Every figure is computed, nothing is forced to match."""
    open_trades = conn.execute("SELECT * FROM trades WHERE status='open' AND environment=?", (env,)).fetchall()
    tracked = {}
    for t in open_trades:
        base = t["symbol"].split("/")[0]
        tracked[base] = tracked.get(base, 0.0) + t["qty"]
    rows, recon, missing = [], 0.0, []
    for asset, qty in sorted(wallet.items()):
        if qty <= 1e-12:
            continue
        p = price_of(asset, prices)
        value = qty * p if p is not None else None
        if value is None:
            missing.append(asset)
        else:
            recon += value
        rows.append({"asset": asset, "qty": qty, "price": p, "value": value, "tracked": tracked.get(asset, 0.0)})
    rows.sort(key=lambda r: -(r["value"] or 0))
    closed = conn.execute("SELECT COALESCE(SUM(pnl),0) AS p, COALESCE(SUM(fees),0) AS f FROM trades "
                          "WHERE status='closed' AND environment=?", (env,)).fetchone()
    open_fees = sum(t["fees"] for t in open_trades)
    unreal_gross = sum((prices.get(t["symbol"].split("/")[0], t["entry_price"]) - t["entry_price"]) * t["qty"] for t in open_trades)
    unreal_net = unreal_gross - open_fees
    change = exchange_equity - baseline - deposits
    other = change - closed["p"] - unreal_net
    price_source = exchange_equity - recon                 # Bybit's own valuation versus Astra's price list
    untracked_move = 0.0
    for r in rows:
        if r["asset"] in led.STABLES or r["price"] is None:
            continue
        ref = opening_reference(conn, env, r["asset"])
        untracked_qty = r["qty"] - r["tracked"]
        if ref and untracked_qty > 0:
            untracked_move += untracked_qty * (r["price"] - ref[1])
    return {"rows": rows, "reconstructed": recon, "exchange_equity": exchange_equity, "missing_prices": missing,
            "baseline": baseline, "deposits": deposits, "change": change,
            "realised": closed["p"], "fees_closed": closed["f"], "open_fees": open_fees,
            "unrealised_gross": unreal_gross, "unrealised": unreal_net, "other": other,
            "price_source": price_source, "untracked_move": untracked_move,
            "unexplained": other - price_source - untracked_move}
