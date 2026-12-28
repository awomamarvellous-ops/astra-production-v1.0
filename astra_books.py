"""Phase A step 4a: READ-ONLY accounting reconciliation.

It works on a throw-away copy of the database opened read-only, and sends Bybit only GET requests. It repairs nothing.
An order is matched only by an exact exchange order id, execution id or Astra's own order link id. Closeness in time,
price or quantity can only ever produce a labelled CANDIDATE."""
import hashlib
import os
import sqlite3
import tempfile
import time
from collections import defaultdict

from astra_exchange import ExchangeError, to_bybit_symbol

DAY = 86_400_000
STABLE = ("USDT", "USDC")
PROTECTED = ("trades", "exchange_fills", "order_intents", "ledger_entries", "recovery_checkpoint", "recovery_orders")


class Incomplete(ExchangeError):
    pass


# ---------- exchange (GET only) ----------
def _num(row, key):
    try:
        return float(row[key])
    except (KeyError, TypeError, ValueError):
        raise Incomplete("Bybit's answer lacks a usable '%s'" % key)


def wallet(client):
    res = client._request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    try:
        coins = res["list"][0]["coin"]
    except (KeyError, IndexError, TypeError):
        raise Incomplete("the wallet answer has no coin list")
    out = {}
    for c in coins:
        total, frozen = _num(c, "walletBalance"), float(c.get("locked") or 0)
        out[c["coin"]] = {"total": total, "frozen": frozen, "available": total - frozen}
    return out


def transaction_log(client, start, end):
    """Every balance change, in the 7-day windows Bybit allows. Returns (entries, duplicates seen)."""
    out, dups = {}, 0
    while start < end:
        stop = min(start + 7 * DAY, end)
        for e in client._pages("/v5/account/transaction-log", {"accountType": "UNIFIED", "startTime": start, "endTime": stop,
                                                               "limit": 50}):
            if not e.get("id") or "change" not in e or not e.get("currency"):
                raise Incomplete("a transaction log entry is missing its id, currency or change")
            key = (e["id"], e["currency"], e.get("tradeId", ""), e.get("type", ""), e["change"])
            dups += key in out
            out[key] = e
        start = stop
    return list(out.values()), dups


# ---------- database copy (read-only) ----------
def open_copy(path):
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def table_hashes(conn):
    out = {}
    for t in PROTECTED:
        try:
            rows = sorted(repr(tuple(r)) for r in conn.execute('SELECT * FROM "%s"' % t))
        except sqlite3.OperationalError:
            continue
        out[t] = (len(rows), hashlib.sha256("\n".join(rows).encode()).hexdigest()[:12])
    return out


def rows(conn, sql, args=()):
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    except sqlite3.OperationalError:
        return []


# ---------- orders ----------
def exchange_orders(fills, symbol_of):
    orders = {}
    for f in fills:
        o = orders.setdefault(f["orderId"] or "noid:" + f["exec_id"], {"symbol": symbol_of[f["exec_id"]], "side": f["side"],
                                                                       "link": f["link"], "fills": {}, "time": f["time"]})
        o["fills"][f["exec_id"]] = f
    for o in orders.values():
        v = o["fills"].values()
        o["qty"] = sum(f["qty"] for f in v)
        o["value"] = sum(f["qty"] * f["price"] for f in v)
        fees = defaultdict(float)
        for f in v:
            fees[f["fee_coin"] or (o["symbol"].split("/")[0] if o["side"] == "Buy" else "USDT")] += f["fee"]
        o["fees"] = dict(fees)
    return orders


def records_for(conn, order_id, link):
    """Every internal record naming this exact order id or link id."""
    found = {
        "trade": rows(conn, "SELECT * FROM trades WHERE entry_order_id=? OR exit_order_id=?", (order_id, order_id)),
        "fill": rows(conn, "SELECT * FROM exchange_fills WHERE order_id=?", (order_id,)),
        "ledger": rows(conn, "SELECT * FROM ledger_entries WHERE order_id=?", (order_id,)),
        "intent": rows(conn, "SELECT * FROM order_intents WHERE order_id=? OR (link!='' AND link=?)", (order_id, link or "-")),
        "order log": rows(conn, "SELECT * FROM execution_orders WHERE order_id=?", (order_id,)),
        "stop/target": rows(conn, "SELECT * FROM protection WHERE order_id=? OR link=?", (order_id, link or "-")),
    }
    if link:
        found["demo test"] = rows(conn, "SELECT id, status FROM demotest WHERE instr(data, ?) > 0", ('"%s"' % link,))
    return {k: v for k, v in found.items() if v}


def candidates(conn, o):
    """Older trade rows without an order id that LOOK like this order. Never a match."""
    column, when, price = ("entry_order_id", "opened_at", "entry_price") if o["side"] == "Buy" else (
        "exit_order_id", "closed_at", "exit_price")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(o["time"] / 1000))
    avg = o["value"] / o["qty"] if o["qty"] else 0
    hits = rows(conn, "SELECT id, qty, %s AS p FROM trades WHERE symbol=? AND %s IS NULL AND ABS(julianday(%s)-julianday(?))<0.02"
                % (price, column, when), (o["symbol"], stamp))
    return ["trade #%d (qty %.8g @ %s)" % (h["id"], h["qty"], h["p"]) for h in hits
            if h["p"] and avg and abs(h["p"] - avg) / avg < 0.01]


def judge(conn, order_id, o, since=0):
    """(status, list of differences, records found)."""
    rec = records_for(conn, order_id, o["link"])
    coin = o["symbol"].split("/")[0]
    if not rec:
        return "UNRESOLVED", ["no record carries this order id or link id"], rec
    diffs, missing = [], []
    stored = {r["exec_id"]: r for r in rec.get("fill", [])}
    real = set(o["fills"])
    if real - set(stored):
        missing.append("stored fills for %d of %d executions: %s" % (len(real - set(stored)), len(real),
                                                                     ", ".join(sorted(real - set(stored))[:4])))
    if set(stored) - real:
        diffs.append("stored fill ids Bybit does not list: %s" % ", ".join(sorted(set(stored) - real)[:4]))
    for x in real & set(stored):
        a, b = o["fills"][x], stored[x]
        for k in ("qty", "price", "fee"):
            if abs(a[k] - b[k]) > 1e-8 * max(1.0, abs(a[k])):
                diffs.append("execution %s %s: Bybit %.8g, stored %.8g" % (x, k, a[k], b[k]))
    trades = rec.get("trade", [])
    if not trades:
        missing.append("trade row")
    else:
        net = o["qty"] - o["fees"].get(coin, 0.0) if o["side"] == "Buy" else o["qty"]
        mine = [t for t in trades if t["entry_order_id" if o["side"] == "Buy" else "exit_order_id"] == order_id]
        booked = sum(t["qty"] for t in mine)
        gap = net - booked
        if abs(gap) * (o["value"] / o["qty"]) > 0.01:
            diffs.append("quantity: Bybit net %.8g, trade rows %.8g (difference %+.8g %s)" % (net, booked, gap, coin))
    lines = rec.get("ledger", [])
    if not lines and o["time"] < since:
        pass                                      # older than the ledger: its effect is inside the opening balance
    elif not lines:
        missing.append("ledger entry")
    else:
        sign = 1 if o["side"] == "Buy" else -1
        expect = {coin: sign * o["qty"] - o["fees"].get(coin, 0.0), "USDT": -sign * o["value"] - o["fees"].get("USDT", 0.0)}
        for asset, want in expect.items():
            got = sum(l["qty"] for l in lines if l["asset"] == asset)
            if abs(want - got) > max(1e-8, 0.01 if asset == "USDT" else 1e-7 * abs(want)):
                diffs.append("ledger %s: Bybit %.8g, ledger %.8g (difference %+.8g)" % (asset, want, got, want - got))
        if len({l["tx_id"] for l in lines}) > 1:
            diffs.append("ledger has %d separate postings for this order" % len({l["tx_id"] for l in lines}))
    if diffs:
        return "MISMATCH", diffs + ["missing: " + m for m in missing], rec
    if missing:
        return "MISSING", ["missing: " + m for m in missing], rec
    return "MATCHED", [], rec


# ---------- profit and loss ----------
def recalculate(conn, orders, prices):
    """Realised per closed trade and unrealised per open trade, from Bybit's fills only."""
    realised, open_, skipped = [], [], []
    for t in rows(conn, "SELECT * FROM trades ORDER BY id"):
        coin = t["symbol"].split("/")[0]
        buy = orders.get(t["entry_order_id"] or "")
        sell = orders.get(t["exit_order_id"] or "")
        if not buy or (t["status"] == "closed" and not sell):
            skipped.append(t["id"])
            continue
        net = buy["qty"] - buy["fees"].get(coin, 0.0)
        unit = (buy["value"] + buy["fees"].get("USDT", 0.0)) / net        # cost of one coin actually received
        if t["status"] == "closed":
            sold = min(t["qty"], sell["qty"])
            share = sold / sell["qty"]
            value = sell["value"] * share - sell["fees"].get("USDT", 0.0) * share
            pnl = value - sold * unit
            realised.append({"id": t["id"], "env": t["environment"], "symbol": t["symbol"], "calc": pnl, "stored": t["pnl"] or 0.0,
                             "dust": max(t["qty"] - sold, 0.0), "dust_cost": max(t["qty"] - sold, 0.0) * unit})
        else:
            p = prices.get(coin)
            if p is None:
                skipped.append(t["id"])
                continue
            open_.append({"id": t["id"], "env": t["environment"], "symbol": t["symbol"], "qty": t["qty"], "price": p,
                          "calc": t["qty"] * (p - unit), "astra": (p - t["entry_price"]) * t["qty"] - t["fees"],
                          "exit_fee_estimate": t["qty"] * p * 0.001})
    return realised, open_, skipped


# ---------- the report ----------
def build(client, path, env, price_of, now=None):
    """Returns (summary text, full text). `path` is a COPY of the database."""
    now = int((now or time.time()) * 1000)
    conn = open_copy(path)
    before = table_hashes(conn)
    full, problems = [], []
    say = full.append
    stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now / 1000))
    say("ASTRA /books - read-only reconciliation, %s. Nothing was repaired or changed." % stamp)
    since_row = rows(conn, "SELECT value FROM runtime_state WHERE key=?", ("accounting_since_" + env,))
    since = int(float(since_row[0]["value"])) if since_row else now - 30 * DAY
    say("Period: %s to now (%s)." % (time.strftime("%Y-%m-%d %H:%M", time.gmtime(since / 1000)),
                                     "since the ledger began" if since_row else "30 days; the ledger has no start mark"))

    def attempt(what, fn, empty):
        try:
            return fn()
        except ExchangeError as exc:
            problems.append("%s: %s" % (what, str(exc)[:120]))
            return empty
    first = attempt("wallet", lambda: wallet(client), None)
    symbols = sorted({r["symbol"] for t in ("trades", "exchange_fills", "protection", "recovery_orders")
                      for r in rows(conn, "SELECT DISTINCT symbol FROM %s WHERE symbol IS NOT NULL" % t)}
                     | {c + "/USDT" for c in (first or {}) if c not in STABLE})
    fills, symbol_of, listed, resting = [], {}, set(), []
    for s in symbols:
        got = attempt("fills " + s, lambda: client.execution_history(s, since - DAY, now), None)
        if got is not None:
            listed.add(s)
            for f in got:
                symbol_of[f["exec_id"]] = s
            fills += got
        resting += [dict(o, symbol=s) for o in attempt("open orders " + s, lambda: client.open_orders(s), [])]
    log, dups = attempt("transaction log", lambda: transaction_log(client, since, now), (None, 0))
    prices = {}
    for c in {s.split("/")[0] for s in symbols} | set(first or {}):
        if c not in STABLE:
            p = attempt("price " + c, lambda: price_of(c + "/USDT"), None)
            if p:
                prices[c] = p
    priced_at = time.strftime("%H:%M:%S UTC", time.gmtime())
    second = attempt("second wallet read", lambda: wallet(client), None)

    # orders
    held = {r["order_id"]: r["symbol"] for r in rows(
        conn, "SELECT order_id, symbol FROM recovery_orders WHERE category='unresolved' AND environment=?", (env,))}
    carried = set(held)
    seen = {f["orderId"] for f in fills}
    for s in sorted({sym for oid, sym in held.items() if oid not in seen and sym}):       # older than the ledger: look back 31 days
        for f in attempt("older fills " + s, lambda: client.execution_history(s, now - 31 * DAY, since - DAY), []):
            if f["orderId"] in carried:
                symbol_of[f["exec_id"]] = s
                fills.append(f)
    orders = exchange_orders(fills, symbol_of)
    groups = defaultdict(list)
    for oid, o in sorted(orders.items(), key=lambda kv: kv[1]["time"]):
        status, diffs, rec = judge(conn, oid, o, since)
        if oid in carried:
            status = "UNRESOLVED"
            diffs = ["carried exception from step 3 (stays open until you accept an explanation)"] + diffs
        groups[status].append((oid, o, diffs, rec))
    unseen = [oid for oid in {r["order_id"] for r in rows(conn, "SELECT order_id FROM ledger_entries WHERE environment=? AND order_id IS NOT NULL AND order_id!=''", (env,))}
              if oid not in orders and not oid.startswith("sim-")]
    say("\n== ORDERS: matched %d, mismatched %d, missing records %d, unresolved %d ==" % tuple(
        len(groups[k]) for k in ("MATCHED", "MISMATCH", "MISSING", "UNRESOLVED")))
    for status in ("MISMATCH", "MISSING", "UNRESOLVED", "MATCHED"):
        for oid, o, diffs, rec in groups[status]:
            fee = ", ".join("%.8g %s" % (v, k) for k, v in o["fees"].items())
            say("%s | %s %s %s | order %s | link %s | qty %.8g, value %.8g, fees %s | records: %s" % (
                status, o["side"], o["symbol"], time.strftime("%d %b %H:%M:%S", time.gmtime(o["time"] / 1000)), oid,
                o["link"] or "none", o["qty"], o["value"], fee, ", ".join("%s x%d" % (k, len(v)) for k, v in rec.items()) or "none"))
            if status != "MATCHED":
                for d in diffs:
                    say("    " + d)
                say("    executions: " + "; ".join("%s %.8g @ %.8g" % (x, f["qty"], f["price"]) for x, f in list(o["fills"].items())[:6]))
                if status == "UNRESOLVED":
                    say("    origin: %s" % ("link id has Astra's prefix" if o["link"].startswith("astra-") else "no Astra link id"))
                    for c in candidates(conn, o):
                        say("    CANDIDATE only (time and price look alike, not a match): " + c)
    missing_carried = sorted(carried - set(orders))
    for oid in missing_carried:
        say("UNRESOLVED | order %s | carried exception; not in the fills read this time" % oid)
    if unseen:
        say("Ledger names %d order id(s) Bybit did not list in this period: %s" % (len(unseen), ", ".join(sorted(unseen)[:10])))

    # balances
    say("\n== BALANCES per coin (total / frozen / available) ==")
    consistent = first is not None and second is not None and {k: v["total"] for k, v in first.items()} == {k: v["total"] for k, v in second.items()}
    if not consistent:
        say("NOT RECONCILED: the wallet could not be read, or changed while the report ran. Run /books again.")
    ledger = {r["asset"]: r["q"] for r in rows(conn, "SELECT asset, SUM(qty) AS q FROM ledger_entries WHERE environment=? AND asset NOT IN "
                                               "('CAPITAL','FEES','ADJUSTMENT') GROUP BY asset", (env,))}
    by_order = {r["order_id"] for r in rows(conn, "SELECT order_id FROM ledger_entries WHERE environment=? AND order_id IS NOT NULL", (env,))}
    differing = 0
    if second is not None:
        for coin in sorted(set(second) | set(ledger)):
            w = second.get(coin, {"total": 0.0, "frozen": 0.0, "available": 0.0})
            diff = w["total"] - ledger.get(coin, 0.0)
            price = 1.0 if coin in STABLE else prices.get(coin)
            usd = "" if price is None else " = %+.2f USDT" % (diff * price)
            flag = abs(diff) > 1e-9 and (price is None or abs(diff * price) >= 0.01)
            differing += flag and consistent
            say("%s: %.8g / %.8g / %.8g | ledger %.8g | difference %+.8g%s" % (
                coin, w["total"], w["frozen"], w["available"], ledger.get(coin, 0.0), diff, usd))
            if not (flag and log is not None):
                continue
            listed_sum = 0.0
            for e in log:
                if e["currency"] == coin and (e.get("orderId") or "") not in by_order:
                    listed_sum += float(e["change"])
                    say("    not in ledger: %s %+.8g (log id %s, order %s, trade %s)" % (
                        e.get("type"), float(e["change"]), e["id"], e.get("orderId") or "-", e.get("tradeId") or "-"))
            say("    after those entries, unexplained: %+.8g %s" % (diff - listed_sum, coin))
    if log is None:
        say("Deposits, withdrawals and transfers: NOT CHECKED (the transaction log could not be read).")
    else:
        kinds = defaultdict(lambda: defaultdict(float))
        for e in log:
            kinds[e.get("type", "?")][e["currency"]] += float(e["change"])
        say("Transaction log, %d entries (%d duplicates ignored). Totals by type (deposits, withdrawals and transfers appear "
            "here; Bybit demo has no separate endpoint for them):" % (len(log), dups))
        for k, v in sorted(kinds.items()):
            say("    %s: %s" % (k, ", ".join("%+.8g %s" % (q, c) for c, q in sorted(v.items()))))

    # profit and loss
    realised, open_, skipped = recalculate(conn, orders, prices)
    say("\n== PROFIT AND LOSS, recalculated from Bybit fills (entry fees included; buy fee in coin raises cost per coin) ==")
    for label, envs in (("Ordinary trades", (env,)), ("Demo tests", ("demo_test",))):
        r = [x for x in realised if x["env"] in envs]
        say("%s realised: recalculated %+.4f USDT, stored %+.4f, over %d closed rows; dust %.4f USDT of cost" % (
            label, sum(x["calc"] for x in r), sum(x["stored"] for x in r), len(r), sum(x["dust_cost"] for x in r)))
        for x in r:
            if abs(x["calc"] - x["stored"]) > 0.02:
                say("    trade #%d %s: recalculated %+.4f, stored %+.4f (difference %+.4f, dust qty %.8g)" % (
                    x["id"], x["symbol"], x["calc"], x["stored"], x["calc"] - x["stored"], x["dust"]))
    say("Unrealised, valued %s with Bybit last price (market data); exit fee NOT deducted:" % priced_at)
    for x in open_:
        say("    trade #%d %s qty %.8g @ %.8g: recalculated %+.4f, ASTRA's method %+.4f, estimated exit fee %.4f" % (
            x["id"], x["symbol"], x["qty"], x["price"], x["calc"], x["astra"], x["exit_fee_estimate"]))
    if skipped:
        say("Could NOT recalculate (order id or fills missing): trade rows %s" % ", ".join(map(str, skipped[:40])))

    say("\n== RESTING ORDERS (%d) ==" % len(resting))
    for o in resting:
        rec = records_for(conn, o["orderId"], o.get("link"))
        say("%s %s order %s link %s: %s" % (o["symbol"], o.get("side"), o["orderId"], o.get("link") or "none",
                                            "known (%s)" % ", ".join(rec) if rec else "UNKNOWN"))
    after = table_hashes(conn)
    conn.close()
    say("\n== INTEGRITY ==")
    for t, (n, h) in before.items():
        say("%s: %d rows, %s -> %s %s" % (t, n, h, after[t][1], "unchanged" if after[t] == before[t] else "CHANGED"))
    say("\nThe /equity 'unexplained' figure is a separate calculation; nothing here is assigned to it without a record.")
    if problems:
        say("\n❌ INCOMPLETE REPORT. Could not read: " + "; ".join(problems))
    summary = ["📚 Books (read-only), %s" % stamp,
               "❌ INCOMPLETE: %d reads failed; see the file." % len(problems) if problems else "All reads completed.",
               "Orders: matched %d | mismatched %d | missing %d | unresolved %d" % (
                   len(groups["MATCHED"]), len(groups["MISMATCH"]), len(groups["MISSING"]), len(groups["UNRESOLVED"]) + len(missing_carried)),
               "Coins differing from the ledger: %s" % (differing if consistent else "not checked"),
               "Database: %s" % ("unchanged" if before == after else "CHANGED - report this"),
               "Full detail with order and execution ids is in the file. Nothing was repaired."]
    return "\n".join(summary), "\n".join(full)


def run(client, snapshot_bytes, live_path, env, price_of):
    """Analyse a snapshot in a temporary folder and add proof that the live accounting tables did not change."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "books.db")
        with open(path, "wb") as fh:
            fh.write(snapshot_bytes)

        def live():
            if not live_path:
                return {}
            c = open_copy(live_path)
            try:
                return table_hashes(c)
            finally:
                c.close()
        before = live()
        summary, full = build(client, path, env, price_of)
        after = live()
        changed = [t for t in before if before[t] != after.get(t)]
        note = "Live database during the run: %s" % ("accounting tables unchanged" if not changed else
                                                     "changed by normal bot activity: %s" % ", ".join(changed))
        return summary + "\n" + note, full + "\n" + note
