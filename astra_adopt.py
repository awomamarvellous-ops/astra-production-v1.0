"""Layer 11c: finds Astra buys that Bybit shows but the database never saved, and lets Astra adopt them so they
are managed (stop, target, exit) like any other trade."""
from datetime import datetime, timezone

from astra_exchange import ExchangeError

STABLES = ("USDT", "USDC", "USD")
MATCH_DAYS = 15.0 / 1440.0          # a trade recorded before order ids existed is matched by coin, price and a 15-minute window


def _utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def group_orders(execs):
    """Bybit lists one row per fill; Astra thinks in orders. Newest first."""
    groups = {}
    for e in execs:
        g = groups.setdefault(e["orderId"], {"order_id": e["orderId"], "link": e.get("link", ""), "side": e["side"], "qty": 0.0,
                                              "value": 0.0, "fee": 0.0, "fee_coin": e.get("fee_coin", ""), "time_ms": 0,
                                              "exec_id": e.get("exec_id", "")})
        g["qty"] += e["qty"]
        g["value"] += e["qty"] * e.get("price", 0.0)
        g["fee"] += e.get("fee", 0.0)
        g["time_ms"] = max(g["time_ms"], e.get("time", 0))
        if e.get("fee_coin"):
            g["fee_coin"] = e["fee_coin"]
    for g in groups.values():
        g["price"] = g["value"] / g["qty"] if g["qty"] else 0.0
    return sorted(groups.values(), key=lambda g: -g["time_ms"])


def is_recorded(conn, symbol, g):
    if conn.execute("SELECT 1 FROM trades WHERE entry_order_id=? OR exit_order_id=?", (g["order_id"], g["order_id"])).fetchone():
        return True
    if conn.execute("SELECT 1 FROM exchange_fills WHERE order_id=?", (g["order_id"],)).fetchone():
        return True
    if not g["price"]:
        return False
    when = _utc(g["time_ms"])
    if g["side"] == "Buy":
        rows = conn.execute("SELECT entry_price AS p FROM trades WHERE symbol=? AND entry_order_id IS NULL "
                            "AND ABS(julianday(opened_at) - julianday(?)) <= ?", (symbol, when, MATCH_DAYS)).fetchall()
    else:
        rows = conn.execute("SELECT exit_price AS p FROM trades WHERE symbol=? AND exit_order_id IS NULL AND closed_at IS NOT NULL "
                            "AND ABS(julianday(closed_at) - julianday(?)) <= ?", (symbol, when, MATCH_DAYS)).fetchall()
    return any(r["p"] and abs(r["p"] - g["price"]) / g["price"] < 0.005 for r in rows)


def lookup_levels(conn, symbol, g):
    """The stop and target Astra chose for that buy: from its own signal if it was saved, else from the market data it
    recorded, else a plain 2% stop / 4% target."""
    when, price = _utc(g["time_ms"]), g["price"]
    row = conn.execute("SELECT id, stop_loss, take_profit, strategy FROM signals WHERE symbol=? AND stop_loss > 0 AND take_profit > 0 "
                       "AND ABS(julianday(created_at) - julianday(?)) < 0.021 ORDER BY ABS(julianday(created_at) - julianday(?)) LIMIT 1",
                       (symbol, when, when)).fetchone()
    if row and row["stop_loss"] < price < row["take_profit"] * 1.5:
        return row["stop_loss"], row["take_profit"], row["strategy"] or "adopted", "signal #%d" % row["id"], row["id"]
    d = conn.execute("SELECT atr FROM decision_points WHERE symbol=? AND candle_time <= ? AND candle_time > ? ORDER BY candle_time DESC LIMIT 1",
                     (symbol, g["time_ms"], g["time_ms"] - 3 * 3600 * 1000)).fetchone()
    if d and d["atr"]:
        return price - 1.5 * d["atr"], price + 3.0 * d["atr"], "adopted", "recorded market data (1.5xATR stop, 2R target)", None
    return price * 0.98, price * 1.04, "adopted", "plain 2% stop and 4% target (no record of the original levels)", None


def find_candidates(conn, client, symbols, wallet, tracked_open, prices):
    """Coins in the wallet that no open Astra trade explains, matched to Astra buys that Bybit shows and the database lacks."""
    cands, notes = [], []
    for sym in symbols:
        base = sym.split("/")[0]
        untracked = wallet.get(base, 0.0) - tracked_open.get(base, 0.0)
        if untracked * (prices.get(sym) or 0.0) < 5.0:
            continue
        try:
            execs = client.recent_executions(sym, hours=168)
        except ExchangeError as exc:
            notes.append("%s: could not read Bybit's history (%s)" % (sym, exc))
            continue
        orders = [g for g in group_orders(execs) if g["link"].startswith("astra-") and g["side"] == "Buy" and not is_recorded(conn, sym, g)]
        picked, total = [], 0.0
        for g in orders:                                             # newest first, until the held amount is explained
            if total >= untracked * 0.98:
                break
            net = g["qty"] - (g["fee"] if g["fee_coin"] == base else 0.0)
            picked.append((g, net))
            total += net
        if picked and abs(total - untracked) <= 0.03 * untracked:
            for g, net in picked:
                stop, target, strategy, source, sid = lookup_levels(conn, sym, g)
                cands.append({"symbol": sym, "order_id": g["order_id"], "link": g["link"], "qty_gross": g["qty"], "net_qty": net,
                              "price": g["price"], "fee": g["fee"], "fee_coin": g["fee_coin"], "time_ms": g["time_ms"],
                              "exec_id": g["exec_id"], "stop": stop, "target": target, "strategy": strategy, "source": source,
                              "signal_id": sid, "now": prices.get(sym)})
        else:
            notes.append("%s: the wallet holds %.6g that no open trade explains, but Bybit's last 7 days show %.6g of unrecorded Astra "
                         "buys - not adopting (it may have come from somewhere else)" % (sym, untracked, total))
    return cands, notes
