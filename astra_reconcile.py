"""Layer 6b: compares Astra's database with what Bybit actually holds.
Spot trading has no 'positions' or 'trading stop' endpoints (those are for futures), so for spot
the exchange-side truth is: wallet balances, open orders and the execution history."""
import astra_ledger as led
from astra_db import get_state
from astra_exchange import ExchangeError
from astra_risk import open_risk

STOPS = ("USDT", "USDC", "USD")


class Issue:
    def __init__(self, level, text):
        self.level, self.text = level, text      # level: CRITICAL | WARNING

    def __repr__(self):
        return "%s: %s" % (self.level, self.text)


def reconcile(conn, client, environment, symbols, prices):
    """Returns (issues, checked) where checked is a short summary of what was compared."""
    issues = []
    db_open = conn.execute("SELECT * FROM trades WHERE status='open' AND environment=?", (environment,)).fetchall()

    # protection sanity (Astra watches stops itself): every open trade must have a usable stop and target
    for t in db_open:
        if not (t["stop_loss"] and t["take_profit"] and t["entry_price"] > t["stop_loss"] and t["take_profit"] > t["entry_price"]):
            issues.append(Issue("CRITICAL", "%s has an invalid stop or target in the database" % t["symbol"]))
        price = prices.get(t["symbol"])
        if price is not None and price <= t["stop_loss"]:
            issues.append(Issue("CRITICAL", "%s price %.6g is already below its stop %.6g but the trade is still open"
                                % (t["symbol"], price, t["stop_loss"])))

    wallet = client.wallet_balances()
    tracked = {}
    for t in db_open:
        base = t["symbol"].split("/")[0]
        tracked[base] = tracked.get(base, 0.0) + t["qty"]
        if wallet.get(base, 0.0) < t["qty"] * 0.98:
            issues.append(Issue("CRITICAL", "database says %s %.6g is open but the Bybit wallet holds only %.6g"
                                % (base, t["qty"], wallet.get(base, 0.0))))

    # the ledger must explain every coin and every dollar in the wallet (owner-approved adjustments count as explained)
    if led.has_opening(conn, environment):
        asset_price = {s.split("/")[0]: p for s, p in prices.items() if p}
        for asset, d in sorted(led.unexplained(conn, environment, wallet, asset_price).items()):
            if d < 0 and asset in tracked:
                continue          # a shortfall on an open trade is already reported above
            issues.append(Issue("WARNING", "%s: wallet holds %.6g but Astra's ledger says %.6g (difference %+.6g). Not explained by "
                                           "Astra's own trades. If it was your own trade or transfer, send /accept to record it."
                                % (asset, wallet.get(asset, 0.0), led.balances(conn, environment).get(asset, 0.0), d)))

    known_ids = set()
    for r in conn.execute("SELECT exec_id, order_id FROM exchange_fills WHERE environment=?", (environment,)):
        known_ids.update(x for x in (r["exec_id"], r["order_id"]) if x)
    for r in conn.execute("SELECT entry_order_id, exit_order_id FROM trades"):
        known_ids.update(x for x in (r["entry_order_id"], r["exit_order_id"]) if x)
    since = int(float(get_state(conn, "accounting_since_" + environment, get_state(conn, "reconcile_since", "0")) or 0))
    for sym in symbols:
        protective = {r[0] for r in conn.execute("SELECT link FROM protection WHERE status='live'")}
        for o in client.open_orders(sym):
            if o.get("link") in protective or str(o.get("link", "")).startswith("astra-t-"):
                continue                  # Astra's own resting stop or target
            issues.append(Issue("WARNING", "unexpected open %s order on %s (%s)" % (o["side"], sym, o["status"])))
        for e in client.recent_executions(sym):
            if e.get("time", 0) < since:
                continue          # placed before fills were recorded (older Astra version)
            ids = {x for x in (e.get("exec_id"), e["orderId"]) if x}
            if e["link"].startswith("astra-t-") and not (ids & known_ids):
                issues.append(Issue("WARNING", "a demo test order on %s has sold or bought; not recorded yet" % sym))
                continue
            if e["link"] in protective:
                if not (ids & known_ids):
                    issues.append(Issue("WARNING", "Bybit's stop or target on %s has sold; not recorded yet" % sym))
                continue
            if e["link"].startswith("astra-") and not (ids & known_ids):
                issues.append(Issue("CRITICAL", "Bybit shows an Astra %s order on %s that is not in the database"
                                    % (e["side"], sym)))
    checked = "%d open trades, wallet, open orders and 24h executions on %d coins; open risk $%.2f" % (
        len(db_open), len(symbols), open_risk(conn, environment))
    return dedupe(issues), checked


def dedupe(issues):
    seen, out = set(), []
    for i in issues:
        if i.text not in seen:
            seen.add(i.text)
            out.append(i)
    return out
