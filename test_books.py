"""Phase A step 4a: /books is read-only and reports honestly. SIMULATED exchange. Run: python -m unittest -v test_books"""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import astra_books as books
import astra_manifest
from astra_exchange import DemoClient, ExchangeError
from astra_db import connect
from test_astra import make_bot
from test_bybit_stops import SIG, Venue

NOW = 2_000_000_000.0
MS = int(NOW * 1000) - 3_600_000


class Bybit(DemoClient):
    """The real paging code over a fixed set of answers. Records every request method."""
    def __init__(self):
        self.fills, self.log, self.coins, self.open, self.methods = [], [], {"USDT": 10_000.0}, [], []
        self.fail, self.drop_key, self.moving = "", False, False

    def _request(self, method, path, params=None, body=None, signed=True):
        p = params or {}
        self.methods.append(method)
        if self.fail and self.fail in path:
            raise ExchangeError("connection lost")
        if path.endswith("wallet-balance"):
            if self.moving:
                self.coins["USDT"] += 1
            coins = [{"coin": c, "walletBalance": str(q), "locked": "0"} for c, q in self.coins.items()]
            if self.drop_key:
                del coins[0]["walletBalance"]
            return {"list": [{"coin": coins}]}
        if path.endswith("execution/list"):
            rows = [f for f in self.fills if f["symbol"] == p["symbol"] and p["startTime"] <= int(f["execTime"]) <= p["endTime"]]
        elif path.endswith("transaction-log"):
            rows = [e for e in self.log if p["startTime"] <= int(e["transactionTime"]) <= p["endTime"]]
        else:
            rows = [o for o in self.open if p.get("orderFilter") == "StopOrder" and o["symbol"] == p["symbol"]]
        first, limit = int(p.get("cursor") or 0), min(int(p.get("limit", 20)), 50 if "log" in path else 100)
        return {"list": rows[first:first + limit], "nextPageCursor": str(first + limit) if first + limit < len(rows) else ""}

    def trade(self, oid, side, qty, price, fee, fee_coin, parts=1, link="astra-x", coin="BTC", logged=True):
        for i in range(parts):
            ex = "%s-e%d" % (oid, i)
            self.fills.append({"symbol": coin + "USDT", "execId": ex, "orderId": oid, "orderLinkId": link, "side": side,
                               "execQty": repr(qty / parts), "execPrice": repr(price), "execFee": repr(fee / parts),
                               "feeCurrency": fee_coin, "execTime": str(MS + i)})
            sign = 1 if side == "Buy" else -1
            for cur, change in ((coin, sign * qty / parts - (fee / parts if fee_coin == coin else 0)),
                                ("USDT", -sign * qty * price / parts - (fee / parts if fee_coin == "USDT" else 0))):
                if logged:
                    self.log.append({"id": "%s-%s" % (ex, cur), "currency": cur, "change": repr(change), "type": "TRADE",
                                     "orderId": oid, "tradeId": ex, "transactionTime": str(MS + i)})
                self.coins[cur] = self.coins.get(cur, 0.0) + change


def database():
    path = os.path.join(tempfile.mkdtemp(), "a.db")
    c = connect(path)
    c.execute("INSERT INTO runtime_state(key,value) VALUES('accounting_since_exchange_demo', ?)", (str(MS - 86_400_000),))
    c.execute("INSERT INTO ledger_entries(environment,tx_id,event,asset,qty,usd_value) VALUES('exchange_demo','o','opening','USDT',10000,10000)")
    c.commit()
    return c, path


def book(c, oid, side, qty, price, fee, fee_coin, env="exchange_demo", coin="BTC", parts=1, ledger=True, fills=True, trade=None):
    sign = 1 if side == "Buy" else -1
    for i in range(parts if fills else 0):
        c.execute("INSERT INTO exchange_fills(environment,exec_id,order_id,link_id,symbol,side,qty,price,fee,fee_coin,exec_time) "
                  "VALUES('exchange_demo',?,?,?,?,?,?,?,?,?,?)",
                  ("%s-e%d" % (oid, i), oid, "astra-x", coin + "/USDT", side, qty / parts, price, fee / parts, fee_coin, MS))
    if ledger:
        for asset, q in ((coin, sign * qty - (fee if fee_coin == coin else 0)), ("USDT", -sign * qty * price - (fee if fee_coin == "USDT" else 0))):
            c.execute("INSERT INTO ledger_entries(environment,tx_id,event,asset,qty,usd_value,order_id) VALUES('exchange_demo',?,?,?,?,?,?)",
                      ("tx" + oid, side.lower(), asset, q, 0, oid))
    c.commit()


def buy_and_sell(c, x, env="exchange_demo", prefix="", ledger=True, sell_qty=0.999):
    """Buy 1 BTC @100 (fee 0.001 BTC), sell sell_qty @110 (fee in USDT)."""
    b, s = prefix + "B", prefix + "S"
    fee = sell_qty * 110 * 0.001
    x.trade(b, "Buy", 1.0, 100.0, 0.001, "BTC", parts=2)
    x.trade(s, "Sell", sell_qty, 110.0, fee, "USDT")
    book(c, b, "Buy", 1.0, 100.0, 0.001, "BTC", parts=2, ledger=ledger)
    book(c, s, "Sell", sell_qty, 110.0, fee, "USDT", ledger=ledger)
    pnl = sell_qty * 110 - fee - sell_qty * (100 / 0.999)
    c.execute("INSERT INTO trades(symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,status,pnl,fees,"
              "entry_order_id,exit_order_id,exit_price,closed_at) VALUES('BTC/USDT',?,'1','buy',?,?,90,120,'closed',?,0,?,?,110,datetime('now'))",
              (env, sell_qty, 100 / 0.999, pnl, b, s))
    c.commit()


def run(x, path):
    return books.build(x, path, "exchange_demo", lambda s: 110.0, now=NOW)


class Books(unittest.TestCase):
    def check(self, expected, actual, what=""):
        out = os.environ.get("BOOKS_RESULTS")
        if out:
            with open(out, "a") as fh:
                fh.write("%s | %s | expected %r | actual %r | %s\n" % (self.id().split(".")[-1], what, expected, actual,
                                                                      "PASS" if expected == actual else "FAIL"))
        self.assertEqual(expected, actual, what)

    def first_line(self, summary):
        return [l for l in summary.split("\n") if l.startswith("Orders:")][0]

    def test_clean_books_match_to_the_coin(self):
        c, path = database()
        x = Bybit()
        buy_and_sell(c, x)
        summary, full = run(x, path)
        self.check("Orders: matched 2 | mismatched 0 | missing 0 | unresolved 0", self.first_line(summary), "orders")
        self.check(True, "Coins differing from the ledger: 0" in summary, "balances")

    def test_database_is_byte_for_byte_unchanged_and_only_get_requests(self):
        c, path = database()
        x = Bybit()
        buy_and_sell(c, x, ledger=False)
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with open(path, "rb") as fh:
            before = fh.read()
        hashes = books.table_hashes(c)
        summary, _ = books.run(x, astra_manifest.snapshot(c), path, "exchange_demo", lambda s: 110.0)
        with open(path, "rb") as fh:
            self.check(True, fh.read() == before, "file bytes")
        self.check(hashes, books.table_hashes(c), "table hashes")
        self.check({"GET"}, set(x.methods), "request methods")

    def test_the_copy_cannot_be_written_even_by_mistake(self):
        c, path = database()
        ro = books.open_copy(path)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("DELETE FROM ledger_entries")
        self.check(True, True, "write refused")

    def test_missing_ledger_and_wrong_fee_are_reported_with_amounts(self):
        c, path = database()
        x = Bybit()
        buy_and_sell(c, x, ledger=False)
        c.execute("UPDATE exchange_fills SET fee=fee+0.5 WHERE order_id='S'")
        c.commit()
        summary, full = run(x, path)
        self.check(True, "missing: ledger entry" in full, "missing ledger")
        self.check(True, "execution S-e0 fee" in full, "fee difference with id")

    def test_unknown_order_stays_unresolved_and_lookalikes_are_only_candidates(self):
        c, path = database()
        x = Bybit()
        x.trade("U", "Buy", 1.0, 100.0, 0.001, "BTC", link="astra-lost")
        stamp = "datetime(%d,'unixepoch')" % (MS // 1000)
        c.execute("INSERT INTO trades(symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,opened_at) "
                  "VALUES('BTC/USDT','exchange_demo','old','buy',0.999,100,90,120,%s)" % stamp)
        c.commit()
        summary, full = run(x, path)
        self.check("Orders: matched 0 | mismatched 0 | missing 0 | unresolved 1", self.first_line(summary), "orders")
        self.check(True, "CANDIDATE only" in full, "labelled candidate")

    def test_carried_exception_stays_unresolved_even_with_records(self):
        c, path = database()
        x = Bybit()
        buy_and_sell(c, x)
        c.execute("INSERT INTO recovery_orders VALUES('exchange_demo','B','BTC/USDT','unresolved','x',0)")
        c.execute("INSERT INTO recovery_orders VALUES('exchange_demo','GONE','BTC/USDT','unresolved','x',0)")
        c.commit()
        summary, full = run(x, path)
        self.check("Orders: matched 1 | mismatched 0 | missing 0 | unresolved 2", self.first_line(summary), "orders")

    def test_pagination_partial_fills_and_duplicates(self):
        c, path = database()
        x = Bybit()
        x.trade("P", "Buy", 1.2, 100.0, 0.0012, "BTC", parts=120)
        book(c, "P", "Buy", 1.2, 100.0, 0.0012, "BTC", parts=120)
        c.execute("INSERT INTO trades(symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,entry_order_id) "
                  "VALUES('BTC/USDT','exchange_demo','1','buy',1.1988,100.1,90,120,'P')")
        c.commit()
        x.fills += x.fills[:3]
        x.log += x.log[:3]
        summary, full = run(x, path)
        self.check("Orders: matched 1 | mismatched 0 | missing 0 | unresolved 0", self.first_line(summary), "120 fills")
        self.check(True, "240 entries (3 duplicates ignored)" in full, "log pages and duplicates")

    def test_transfers_and_unexplained_amounts_are_shown_not_forced(self):
        c, path = database()
        x = Bybit()
        x.coins["USDT"] += 59.26
        x.log.append({"id": "T1", "currency": "USDT", "change": "50", "type": "TRANSFER_IN", "transactionTime": str(MS)})
        summary, full = run(x, path)
        self.check(True, "TRANSFER_IN +50" in full, "transfer listed with id")
        self.check(True, "unexplained: +9.26 USDT" in full, "remainder left unexplained")

    def test_realised_unrealised_dust_and_demo_tests(self):
        c, path = database()
        x = Bybit()
        buy_and_sell(c, x, sell_qty=0.99)
        buy_and_sell(c, x, env="demo_test", prefix="D")
        x.trade("O", "Buy", 2.0, 100.0, 0.002, "BTC")
        book(c, "O", "Buy", 2.0, 100.0, 0.002, "BTC")
        c.execute("INSERT INTO trades(symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,entry_order_id,fees) "
                  "VALUES('BTC/USDT','exchange_demo','1','buy',1.998,100,90,120,'O',0.2)")
        c.commit()
        _, full = run(x, path)
        self.check(True, "Demo tests realised: recalculated" in full, "demo tests separate")
        unit = 100 / 0.999
        self.check(True, "recalculated %+.4f, ASTRA's method %+.4f" % (1.998 * (110 - unit), 10 * 1.998 - 0.2) in full, "unrealised")
        self.check(True, "Bybit last price" in full and "exit fee NOT deducted" in full, "source and fee treatment")

    def test_resting_orders_known_and_unknown(self):
        c, path = database()
        x = Bybit()
        x.open = [{"symbol": "BTCUSDT", "orderId": "R1", "orderLinkId": "astra-p-1", "side": "Sell"},
                  {"symbol": "BTCUSDT", "orderId": "R2", "orderLinkId": "", "side": "Sell"}]
        x.coins["BTC"] = 0.5
        c.execute("INSERT INTO protection(trade_id,environment,symbol,kind,link,order_id,trigger,qty,status) "
                  "VALUES(1,'exchange_demo','BTC/USDT','stop','astra-p-1','R1',90,1,'live')")
        c.commit()
        _, full = run(x, path)
        self.check(True, "order R1 link astra-p-1: known" in full and "order R2 link none: UNKNOWN" in full, "resting")

    def test_api_failure_marks_the_report_incomplete(self):
        for part in ("transaction-log", "execution/list", "wallet-balance", "order/realtime"):
            c, path = database()
            x = Bybit()
            buy_and_sell(c, x)
            x.fail = part
            summary, full = run(x, path)
            self.check(True, "INCOMPLETE" in summary, part)

    def test_incomplete_answers_and_a_moving_wallet_are_not_reconciled(self):
        c, path = database()
        for attr in ("drop_key", "moving"):
            x = Bybit()
            setattr(x, attr, True)
            summary, full = run(x, path)
            self.check(True, "Coins differing from the ledger: not checked" in summary, attr)

    def test_command_in_the_bot_changes_nothing(self):
        x = Venue()
        x.execution_history = lambda *a: []
        x._request = lambda method, path, params=None, **k: {"list": [{"coin": [{"coin": "USDT", "walletBalance": "1"}]}]}
        x._pages = lambda *a, **k: []
        bot, api, conn, br, _ = make_bot("demo", client=x)
        br.open_position(SIG, 1.0)
        before, orders = conn.total_changes, len(x.orders)
        with mock.patch("astra_bot.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            self.check(True, "Reading Bybit" in bot.cmd_books([]), "reply")
        self.check(True, any("Books (read-only)" in m for m in api.sent), "summary sent")
        self.check((before, orders), (conn.total_changes, len(x.orders)), "no writes, no orders")


class LedgerStart(unittest.TestCase):
    check = Books.check

    def test_older_order_needs_no_ledger_entry_and_old_carried_orders_are_fetched(self):
        c, path = database()
        x = Bybit()
        x.trade("OLD", "Buy", 1.0, 100.0, 0.001, "BTC")
        x.trade("LOST", "Buy", 1.0, 100.0, 0.001, "BTC", link="astra-gone")
        for f in x.fills:
            f["execTime"] = str(MS - 10 * 86_400_000)
        book(c, "OLD", "Buy", 1.0, 100.0, 0.001, "BTC", ledger=False)
        c.execute("UPDATE exchange_fills SET exec_time=?", (MS - 10 * 86_400_000,))
        c.execute("INSERT INTO trades(symbol,environment,strategy_version,side,qty,entry_price,stop_loss,take_profit,entry_order_id) "
                  "VALUES('BTC/USDT','exchange_demo','1','buy',0.999,100.1,90,120,'OLD')")
        c.execute("INSERT INTO recovery_orders VALUES('exchange_demo','LOST','BTC/USDT','unresolved','x',0)")
        c.commit()
        c.execute("UPDATE runtime_state SET value=? WHERE key='accounting_since_exchange_demo'", (str(MS - 9 * 86_400_000),))
        c.execute("INSERT INTO recovery_orders VALUES('exchange_demo','OLD','BTC/USDT','already','x',0) ON CONFLICT DO NOTHING")
        c.commit()
        _, full = run(x, path)
        self.check(True, "order LOST" in full and "executions: LOST-e0" in full, "old carried order has details")
        self.check(False, "missing: ledger" in full, "no false ledger gap")


class Schema(unittest.TestCase):
    def test_every_record_type_searched_really_exists(self):
        conn = connect(":memory:")
        for table, columns in (("trades", ("entry_order_id", "exit_order_id")), ("exchange_fills", ("order_id", "exec_id")),
                               ("ledger_entries", ("order_id", "tx_id", "asset", "qty")), ("order_intents", ("order_id", "link")),
                               ("execution_orders", ("order_id",)), ("protection", ("order_id", "link")), ("demotest", ("data",)),
                               ("recovery_orders", ("category", "order_id"))):
            have = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
            self.assertTrue(set(columns) <= have, "%s lacks %s" % (table, set(columns) - have))


if __name__ == "__main__":
    unittest.main()
