"""Layer 11a: an append-only ledger of every movement of assets. Each transaction must balance in USD:
what comes in equals what goes out plus the fees. The database itself refuses edits and deletes."""
import uuid

PSEUDO = ("CAPITAL", "FEES", "ADJUSTMENT")      # bookkeeping counter-accounts, not real assets
STABLES = ("USDT", "USDC", "USD")


class LedgerError(Exception):
    pass


def post(conn, env, event, lines, trade_id=None, order_id=None, exec_id=None, note=""):
    """lines: [(asset, qty, usd_value)]. Refuses to write anything that does not balance."""
    total = sum(v for _, _, v in lines)
    scale = max(1.0, sum(abs(v) for _, _, v in lines))
    if abs(total) > 1e-6 * scale:
        raise LedgerError("unbalanced %s transaction (off by %.8f)" % (event, total))
    tx = uuid.uuid4().hex[:16]
    conn.executemany(
        "INSERT INTO ledger_entries(environment, tx_id, event, asset, qty, usd_value, trade_id, order_id, exec_id, note) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)", [(env, tx, event, a, q, v, trade_id, order_id, exec_id, note) for a, q, v in lines])
    conn.commit()
    return tx


def post_buy(conn, env, symbol, qty_gross, price, fee_base, fee_quote, trade_id=None, order_id=None, exec_id=None):
    base, quote = symbol.split("/")
    fee_value = fee_base * price + fee_quote
    return post(conn, env, "buy", [
        (quote, -(qty_gross * price + fee_quote), -(qty_gross * price + fee_quote)),
        (base, qty_gross - fee_base, (qty_gross - fee_base) * price),
        ("FEES", 0.0, fee_value)], trade_id, order_id, exec_id, "%s @ %.8g" % (symbol, price))


def post_sell(conn, env, symbol, qty_sold, price, fee_base, fee_quote, trade_id=None, order_id=None, exec_id=None):
    base, quote = symbol.split("/")
    fee_value = fee_base * price + fee_quote
    return post(conn, env, "sell", [
        (base, -(qty_sold + fee_base), -(qty_sold + fee_base) * price),
        (quote, qty_sold * price - fee_quote, qty_sold * price - fee_quote),
        ("FEES", 0.0, fee_value)], trade_id, order_id, exec_id, "%s @ %.8g" % (symbol, price))


def post_opening(conn, env, holdings, note="opening balance"):
    """holdings: {asset: (qty, usd_value)} - what the account held when Astra's ledger began."""
    lines = [(a, q, v) for a, (q, v) in holdings.items() if q]
    if not lines:
        lines = [("USDT", 0.0, 0.0)]
    lines.append(("CAPITAL", 0.0, -sum(v for _, _, v in lines)))
    return post(conn, env, "opening", lines, note=note)


def post_deposit(conn, env, asset, qty, usd_value, note="deposit"):
    return post(conn, env, "deposit", [(asset, qty, usd_value), ("CAPITAL", 0.0, -usd_value)], note=note)


def post_adjustment(conn, env, asset, qty, usd_value, reason):
    return post(conn, env, "adjustment", [(asset, qty, usd_value), ("ADJUSTMENT", 0.0, -usd_value)], note=reason)


def has_opening(conn, env):
    return conn.execute("SELECT 1 FROM ledger_entries WHERE environment=? AND event='opening' LIMIT 1", (env,)).fetchone() is not None


def balances(conn, env):
    rows = conn.execute("SELECT asset, SUM(qty) AS q FROM ledger_entries WHERE environment=? AND asset NOT IN ('CAPITAL','FEES','ADJUSTMENT') "
                        "GROUP BY asset", (env,)).fetchall()
    return {r["asset"]: r["q"] for r in rows if abs(r["q"]) > 1e-12}


def verify(conn, env=None):
    """(transactions, unbalanced). Unbalanced should always be 0."""
    sql = "SELECT tx_id, SUM(usd_value) AS s, SUM(ABS(usd_value)) AS a FROM ledger_entries"
    args = ()
    if env:
        sql += " WHERE environment=?"
        args = (env,)
    rows = conn.execute(sql + " GROUP BY tx_id", args).fetchall()
    return len(rows), sum(1 for r in rows if abs(r["s"]) > 1e-6 * max(1.0, r["a"]))


def unexplained(conn, env, wallet, prices=None, min_usd=0.50):
    """wallet - ledger, per asset, where they disagree beyond rounding. Positive = wallet has MORE than recorded."""
    led = balances(conn, env)
    out = {}
    for asset in set(led) | {a for a, q in wallet.items() if abs(q) > 1e-12}:
        w, l = wallet.get(asset, 0.0), led.get(asset, 0.0)
        if abs(w - l) > max(1e-9, 1e-5 * max(abs(w), abs(l))):
            price = 1.0 if asset in STABLES else (prices or {}).get(asset)
            if price is not None and abs(w - l) * price < min_usd:
                continue                      # worth under 50 cents: rounding noise, not a real difference
            out[asset] = w - l
    return out


def recent_transactions(conn, env, n=10):
    txs = conn.execute("SELECT tx_id, MIN(id) AS first FROM ledger_entries WHERE environment=? GROUP BY tx_id ORDER BY first DESC LIMIT ?",
                       (env, n)).fetchall()
    out = []
    for t in txs:
        rows = conn.execute("SELECT * FROM ledger_entries WHERE tx_id=? ORDER BY id", (t["tx_id"],)).fetchall()
        out.append(rows)
    return out
