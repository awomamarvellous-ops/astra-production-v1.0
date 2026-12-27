"""Offline test suite. Run: python -m unittest -v test_astra   (no internet or keys needed)."""
import os
import random
import sqlite3
import tempfile
import time
import itertools
import time
import unittest
from dataclasses import replace

import astra_backup
import astra_indicators as ind
import astra_market
from astra_bot import Bot
from astra_brokers import DemoBroker, FillUncertain, SimBroker, floor_to_step, fmt_decimal
from astra_config import ConfigError, load_settings
from astra_db import connect, get_state, set_state
import io
import json
from datetime import datetime, timezone
import zipfile

import astra_accounting
import astra_universe
from unittest import mock
import astra_adopt
import astra_charts
import astra_ledger as led
import astra_data
import astra_features
import astra_insights
from astra_exchange import BybitAPIError, ExchangeError
from astra_guard import AccountGuard
from astra_reconcile import reconcile
from astra_stats import format_stats, strategy_stats, wilson
from astra_risk import can_open, fit_size, position_size
from astra_safety import is_owner, validate_safety
from astra_strategies import STRATEGIES, Signal

OWNER = 6218630803


def candle(i, o, c, v, spread=0.002):
    return {"time": i, "open": o, "high": max(o, c) * (1 + spread), "low": min(o, c) * (1 - spread),
            "close": c, "volume": v}


def agg4(c1):
    return [{"time": i, "open": c1[i * 4]["open"], "high": max(x["high"] for x in c1[i * 4:i * 4 + 4]),
             "low": min(x["low"] for x in c1[i * 4:i * 4 + 4]), "close": c1[i * 4 + 3]["close"],
             "volume": sum(x["volume"] for x in c1[i * 4:i * 4 + 4])} for i in range(len(c1) // 4)]


def breakout_candles():
    rnd, c1, p = random.Random(1), [], 100.0
    for i in range(259):
        o = p
        p *= 1 + 0.0008 + rnd.uniform(-0.002, 0.002)
        c1.append(candle(i, o, p, 1000))
    o = p
    p *= 1.02
    c1.append(candle(259, o, p, 3000))
    return c1


class FakeAPI:
    def __init__(self):
        self.sent, self.docs, self.pinned = [], [], None
        self.calls, self.photos, self.edits, self.last_markup = [], [], [], None

    def send_photo(self, chat_id, filename, content, caption=""):
        self.photos.append((filename, content))
        return {"message_id": 1}

    def call(self, method, http_timeout=15, **p):
        self.calls.append(method)
        if method == "sendMessage":
            self.sent.append(p["text"])
            self.last_markup = p.get("reply_markup")
        if method == "editMessageText":
            self.edits.append(p)
        if method == "getChat":
            return {"pinned_message": self.pinned} if self.pinned else {}
        if method == "pinChatMessage":
            self.pinned = self.docs[-1]
        return {}

    def send_document(self, chat_id, filename, content, caption=""):
        msg = {"message_id": len(self.docs) + 100, "document": {"file_id": "f%d" % len(self.docs)}, "_bytes": content}
        self.docs.append(msg)
        return msg

    def download_file(self, file_id):
        return next(d["_bytes"] for d in self.docs if d["document"]["file_id"] == file_id)


class FakeMarket:
    def __init__(self, c1):
        self.c1, self.c4 = c1, agg4(c1)

    def get_price(self, symbol):
        return self.c1[-1]["close"]

    def get_candles(self, symbol, timeframe="1h", limit=200):
        base = {"1h": self.c1, "4h": self.c4}.get(timeframe, self.c1[-4:])
        return base + [base[-1]]          # last candle plays the role of the unfinished one


class FakeBackup:
    enabled, last_ok, last_error = True, None, ""

    def __init__(self):
        self.reasons = []

    def due(self, every=0):
        return False

    def backup(self, conn, reason=""):
        self.reasons.append(reason)
        return True


class FakeDemoClient:
    def __init__(self, fail_fill=False, reject=False):
        self.orders, self.fail_fill, self.reject = [], fail_fill, reject
        self.price = 100.0
        self.holdings = {"USDT": 50000.0}
        self.history = []              # executions Bybit "remembers"
        self.extra_open_orders = []
        self.key = {"readOnly": 0, "uta": 1, "userID": 777001,
                    "permissions": {"Spot": ["SpotTrade"], "Wallet": ["AccountTransfer"]}}
        self.unreachable = False

    def apply_funds(self, coin, amount):
        return {}

    def api_key_info(self):
        if self.unreachable:
            raise ExchangeError("Network error: timed out")
        return dict(self.key)

    def wallet_balances(self):
        return dict(self.holdings)

    def open_orders(self, symbol):
        return [o for o in self.extra_open_orders if o["symbol"] == symbol]

    def recent_executions(self, symbol, hours=24):
        return [e for e in self.history if e["symbol"] == symbol]

    def total_equity(self):
        return 50000.0

    def coin_balance(self, coin):
        return max(self.holdings.get(coin, 0.0), 0.0)

    def instrument_rules(self, symbol):
        return {"step": "0.001", "min_qty": 0.001, "min_amt": 1.0}

    def market_order(self, symbol, side, qty, link):
        if self.reject:
            raise BybitAPIError(170131, "Insufficient balance")
        self.orders.append((side, qty, symbol, link))
        return "ord%d" % len(self.orders)

    def find_order(self, symbol, link):
        return None

    def executions(self, symbol, order_id):
        if self.fail_fill:
            return []
        if order_id in [h["orderId"] for h in self.history]:
            return []
        side, qty, sym, link = self.orders[-1]
        q = float(qty)
        base = sym.split("/")[0]
        self.history.append({"orderId": order_id, "link": link, "side": side, "qty": q, "symbol": sym,
                             "time": int(time.time() * 1000) + 1, "exec_id": order_id + "-x"})
        if side == "Buy":
            self.holdings[base] = self.holdings.get(base, 0.0) + q * 0.999
            self.holdings["USDT"] = self.holdings.get("USDT", 0.0) - q * self.price
            return [{"qty": q, "price": self.price, "fee": q * 0.001, "fee_coin": base, "exec_id": order_id + "-x", "time": 1}]
        self.holdings[base] = self.holdings.get(base, 0.0) - q
        self.holdings["USDT"] = self.holdings.get("USDT", 0.0) + q * self.price * 0.999
        return [{"qty": q, "price": self.price, "fee": q * self.price * 0.001, "fee_coin": "USDT", "exec_id": order_id + "-x", "time": 1}]


def make_bot(env="sim", market=None, minimum_score=75, client=None):
    s = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"})
    s = replace(s, strategy=replace(s.strategy, minimum_score=minimum_score), strategy_entries=True)
    conn = connect(":memory:")
    guard = None
    if env == "sim":
        broker = SimBroker(conn, "t")
    else:
        client = client or FakeDemoClient()
        guard = AccountGuard(conn, client)
        broker = DemoBroker(conn, "t", client, sleep=lambda x: None, guard=guard)
    api, backup = FakeAPI(), FakeBackup()
    bot = Bot(s, conn, api, market or FakeMarket(breakout_candles()), broker, backup, guard)
    return bot, api, conn, broker, backup


_UPDATE_IDS = itertools.count(1)


def send(bot, text, uid=OWNER):
    bot.handle_update({"update_id": next(_UPDATE_IDS), "message": {"from": {"id": uid}, "text": text, "date": int(time.time())}})


def confirm(bot, api):
    """Tap the first button of the confirmation that was just shown."""
    data = api.last_markup["inline_keyboard"][0][0]["callback_data"]
    n = next(_UPDATE_IDS)
    bot.handle_update({"update_id": n, "callback_query": {"id": "q%d" % n, "from": {"id": OWNER}, "data": data,
                       "message": {"message_id": n, "date": int(time.time())}}})


def round_trip(broker):
    """A buy and immediate sell made directly through the broker (there is no chat command that does this any more)."""
    tid = broker.open_position(Signal("BTC/USDT", "1h", 0.0, 100.0, 98.0, 104.0, 2.0, "test", "t", True, "", "test"), 0.25)
    broker.close_trade(tid, 100.0, "manual")


class ConfigAndSafety(unittest.TestCase):
    def test_defaults_load(self):
        s = load_settings(env={})
        validate_safety(s)
        self.assertEqual(s.exchange.market, "spot")
        self.assertTrue(is_owner(s, OWNER) and not is_owner(s, 1) and not is_owner(s, None))

    def test_env_overrides(self):
        s = load_settings(env={"ASTRA_ENV": "exchange_demo", "ASTRA_OWNER_ID": "42", "PORT": "10000"})
        self.assertEqual((s.exchange.environment, s.owner_id, s.port), ("exchange_demo", 42, 10000))

    def test_live_trading_is_refused(self):
        s = load_settings(env={})
        for bad in (replace(s, safety=replace(s.safety, allow_live_trading=True)),
                    replace(s, safety=replace(s.safety, allow_withdrawals=True)),
                    replace(s, safety=replace(s.safety, require_stop_loss=False)),
                    replace(s, exchange=replace(s.exchange, environment="live"))):
            with self.assertRaises(ConfigError):
                validate_safety(bad)


class Indicators(unittest.TestCase):
    def test_ema_rsi_atr_basics(self):
        closes = [float(i) for i in range(1, 60)]
        self.assertAlmostEqual(ind.ema(closes, 10)[-1], 54.5, places=3)
        self.assertEqual(ind.rsi(closes, 14)[-1], 100.0)
        self.assertIsNone(ind.ema(closes, 100)[-1])
        c = [candle(i, 100, 101, 10) for i in range(30)]
        self.assertIsNotNone(ind.atr(c, 14)[-1])


class Strategies(unittest.TestCase):
    def setUp(self):
        self.cfg = load_settings(env={}).strategy

    def test_breakout_fires(self):
        c1 = breakout_candles()
        r = STRATEGIES["breakout"]("T/USDT", c1, agg4(c1), self.cfg)
        self.assertTrue(r.accepted, r.reject_reason)
        self.assertGreater(r.entry, r.stop_loss)
        self.assertAlmostEqual((r.take_profit - r.entry) / (r.entry - r.stop_loss), 2.0, places=6)

    def test_pullback_fires(self):
        rnd, c1, p = random.Random(1), [], 100.0
        for _ in range(247):
            o = p
            p *= 1 + 0.003 + rnd.uniform(-0.002, 0.002)
            c1.append(candle(len(c1), o, p, 1000))
        for _ in range(3):
            o = p
            p *= 1 - 0.012
            c1.append(candle(len(c1), o, p, 900))
        o = p
        p *= 1.008
        c1.append(candle(len(c1), o, p, 1100))
        r = STRATEGIES["pullback"]("T/USDT", c1, agg4(c1), self.cfg)
        self.assertTrue(r.accepted, r.reject_reason)

    def test_oversold_bounce_fires(self):
        rnd, c1, p = random.Random(2), [], 100.0
        for _ in range(232):
            o = p
            p *= 1 + rnd.uniform(-0.004, 0.0045)
            c1.append(candle(len(c1), o, p, 1000))
        for _ in range(8):
            o = p
            p *= 1 - 0.01
            c1.append(candle(len(c1), o, p, 1500))
        o = p
        p *= 1.02
        c1.append(candle(len(c1), o, p, 2500))
        r = STRATEGIES["oversold_bounce"]("T/USDT", c1, agg4(c1), self.cfg)
        self.assertTrue(r.accepted, r.reject_reason)

    def test_no_crash_on_random_data(self):
        for seed in range(30):
            rr, c1, p = random.Random(seed), [], 100.0
            for i in range(250):
                o = p
                p *= 1 + rr.uniform(-0.02, 0.02)
                c1.append(candle(i, o, p, 500 + rr.uniform(0, 1500)))
            for fn in STRATEGIES.values():
                self.assertIsInstance(fn("T/USDT", c1, agg4(c1), self.cfg), Signal)

    def test_short_history_rejected(self):
        c1 = breakout_candles()[:30]
        for fn in STRATEGIES.values():
            self.assertFalse(fn("T/USDT", c1, agg4(c1), self.cfg).accepted)


class RiskAndSim(unittest.TestCase):
    def test_position_size_risks_half_percent(self):
        qty = position_size(10000, 100.0, 97.0, 0.5)
        self.assertAlmostEqual(qty * 3.0, 50.0, places=6)

    def test_position_size_cap_and_bad_stop(self):
        self.assertAlmostEqual(position_size(10000, 100.0, 99.99, 0.5), 40.0, places=6)
        self.assertEqual(position_size(10000, 100.0, 101.0, 0.5), 0.0)

    def test_sim_trade_lifecycle_and_limits(self):
        s = load_settings(env={})
        conn = connect(":memory:")
        b = SimBroker(conn, "t")
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "breakout")
        qty = position_size(b.equity({}), 100.0, 97.0, 0.5)
        tid = b.open_position(sig, qty)
        self.assertIsNotNone(tid)
        ok, why = can_open(conn, s, 10000, "X/USDT", "simulation")
        self.assertFalse(ok)
        done = b.check_exits("X/USDT", {"low": 99, "high": 107})
        self.assertEqual(done[0][2], "take_profit")
        t = conn.execute("SELECT * FROM trades").fetchone()
        self.assertGreater(t["pnl"], 90)
        self.assertEqual(t["strategy"], "breakout")
        self.assertAlmostEqual(b.equity({}), 10000 + t["pnl"], places=4)

    def test_stop_wins_when_both_touched(self):
        conn = connect(":memory:")
        b = SimBroker(conn, "t")
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True)
        b.open_position(sig, 10)
        self.assertEqual(b.check_exits("X/USDT", {"low": 90, "high": 120})[0][2], "stop_loss")
        self.assertLess(conn.execute("SELECT pnl FROM trades").fetchone()[0], 0)

    def test_daily_loss_limit_blocks(self):
        s = load_settings(env={})
        conn = connect(":memory:")
        b = SimBroker(conn, "t")
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True)
        b.open_position(sig, 80)
        b.check_exits("X/USDT", {"low": 90, "high": 100})
        ok, why = can_open(conn, s, 10000, "Y/USDT", "simulation")
        self.assertFalse(ok)
        self.assertIn("daily loss", why)


class DemoBrokerTests(unittest.TestCase):
    def sig(self):
        return Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "pullback")

    def test_rounding_helpers(self):
        self.assertEqual(fmt_decimal(floor_to_step(0.123456, "0.001")), "0.123")
        self.assertEqual(fmt_decimal(floor_to_step(150, "1")), "150")

    def test_open_and_close_round_trip(self):
        conn = connect(":memory:")
        client = FakeDemoClient()
        b = DemoBroker(conn, "t", client, sleep=lambda x: None)
        tid = b.open_position(self.sig(), 10.0)
        self.assertIsNotNone(tid)
        t = conn.execute("SELECT * FROM trades").fetchone()
        self.assertEqual(t["environment"], "exchange_demo")
        self.assertAlmostEqual(t["qty"], 10.0 - 0.01, places=6)      # buy fee is taken in the coin bought
        client.price = 106.0
        pnl = b.close_trade(tid, 106.0, "take_profit")
        self.assertGreater(pnl, 50)
        self.assertEqual(client.orders[1][0], "Sell")
        self.assertEqual(conn.execute("SELECT status FROM trades").fetchone()[0], "closed")

    def test_exchange_refusal_is_a_skip(self):
        b = DemoBroker(connect(":memory:"), "t", FakeDemoClient(reject=True), sleep=lambda x: None)
        self.assertIsNone(b.open_position(self.sig(), 10.0))
        self.assertIn("Insufficient", b.last_error)

    def test_below_minimum_size_is_a_skip(self):
        b = DemoBroker(connect(":memory:"), "t", FakeDemoClient(), sleep=lambda x: None)
        self.assertIsNone(b.open_position(self.sig(), 0.0001))

    def test_unconfirmed_fill_raises(self):
        b = DemoBroker(connect(":memory:"), "t", FakeDemoClient(fail_fill=True), sleep=lambda x: None)
        with self.assertRaises(FillUncertain):
            b.open_position(self.sig(), 10.0)

    def test_zero_starting_equity_is_replaced_by_first_funded_balance(self):
        conn = connect(":memory:")
        client = FakeDemoClient()
        client.total_equity = lambda: 0.0
        b = DemoBroker(conn, "t", client, sleep=lambda x: None)
        self.assertEqual(float(get_state(conn, "demo_start_equity")), 0.0)
        client.total_equity = lambda: 9991.10
        self.assertAlmostEqual(b.start_equity(), 9991.10)
        client.total_equity = lambda: 12000.0          # later changes must not move the baseline
        self.assertAlmostEqual(b.start_equity(), 9991.10)

    def test_demo_trades_are_invisible_to_sim_broker(self):
        conn = connect(":memory:")
        d = DemoBroker(conn, "t", FakeDemoClient(), sleep=lambda x: None)
        d.open_position(self.sig(), 10.0)
        s = SimBroker(conn, "t")
        self.assertEqual(s.open_trades(), [])
        self.assertIsNone(s.close_trade(1, 100.0, "manual"))


class BotTests(unittest.TestCase):
    def test_stranger_ignored(self):
        bot, api, *_ = make_bot()
        send(bot, "/status", uid=111)
        self.assertEqual(api.sent, [])

    def test_auto_opens_trade_and_backs_up(self):
        bot, api, conn, broker, backup = make_bot()
        send(bot, "/auto on")
        bot.tick()
        self.assertTrue(any(m.startswith("ORDER FILLED") for m in api.sent))
        self.assertIn("trade opened", backup.reasons)
        order = [m.split(":")[0] for m in api.sent if m.startswith("ORDER")]
        self.assertEqual(order[:2], ["ORDER SUBMITTED", "ORDER FILLED"])
        self.assertTrue(any("Stop-loss ARMED" in m for m in api.sent))
        send(bot, "/status")
        send(bot, "/positions")
        send(bot, "/strategies")
        send(bot, "/signals")
        send(bot, "/report")
        self.assertTrue(all(isinstance(m, str) and m for m in api.sent))

    def test_manual_mode_asks_then_approves(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto off")
        bot.tick()
        self.assertTrue(any(m.startswith("SIGNAL") for m in api.sent))
        sid = conn.execute("SELECT id FROM signals WHERE status='pending'").fetchone()[0]
        bot.handle_update({"update_id": 2, "callback_query": {"id": "1", "from": {"id": OWNER}, "data": "ok:%d" % sid,
                           "message": {"message_id": 4, "date": int(time.time())}}})
        self.assertEqual(len(broker.open_trades()), 1)

    def test_emergency_stop_blocks_new_trades(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        send(bot, "/stop")
        bot.tick()
        self.assertEqual(broker.open_trades(), [])
        send(bot, "/resume")
        confirm(bot, api)
        self.assertFalse(bot.halted())

    def test_strategy_toggle_and_watchlist(self):
        bot, api, conn, *_ = make_bot()
        send(bot, "/strategy off breakout")
        self.assertEqual(get_state(conn, "strat_breakout"), "0")
        send(bot, "/watch add DOGE")
        self.assertIn("DOGE/USDT", bot.watchlist())
        send(bot, "/watch remove DOGE")
        self.assertNotIn("DOGE/USDT", bot.watchlist())

    def test_demo_mode_trade_and_fund(self):
        bot, api, conn, broker, backup = make_bot(env="demo")
        send(bot, "/auto on")
        bot.tick()
        self.assertGreaterEqual(len(broker.open_trades()), 2)
        self.assertLessEqual(len(broker.open_trades()), 4)      # capped by maximum_open_trades and combined risk
        send(bot, "/status")
        self.assertIn("Bybit demo account", api.sent[-1])
        self.assertIn("Realised", api.sent[-1])

    def test_testtrade_is_disabled(self):
        for env in ("demo", "sim"):
            bot, api, conn, broker, _ = make_bot(env=env)
            send(bot, "/testtrade BTC")
            self.assertIn("DISABLED", api.sent[-1])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)

    def test_unconfirmed_fill_halts_trading(self):
        bot, api, conn, broker, _ = make_bot(env="demo", client=FakeDemoClient(fail_fill=True))
        send(bot, "/auto on")
        bot.tick()
        self.assertTrue(bot.halted())
        self.assertTrue(any("ALERT" in m for m in api.sent))

    def test_trade_closes_by_target_via_tick(self):
        market = FakeMarket(breakout_candles())
        bot, api, conn, broker, _ = make_bot(market=market)
        send(bot, "/auto on")
        bot.tick()
        t = broker.open_trades()[0]
        conn.execute("UPDATE trades SET opened_at='2020-01-01 00:00:00'")
        market.c1[-1]["close"] = t["take_profit"] * 1.01      # price jumps through the target
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(broker.open_trades(), [])
        self.assertTrue(any("TRADE CLOSED" in m for m in api.sent))


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.client = FakeDemoClient()
        self.guard = AccountGuard(self.conn, self.client)

    def test_good_demo_key_passes_and_pins_account(self):
        self.assertTrue(self.guard.verify())
        self.assertEqual(get_state(self.conn, "demo_account_uid"), "777001")
        self.assertEqual(self.guard.can_open(), (True, ""))

    def test_changed_account_is_refused_until_confirmed(self):
        self.guard.verify()
        self.client.key["userID"] = 999002
        self.assertFalse(self.guard.verify())
        self.assertEqual(self.guard.state, "mismatch")
        self.assertFalse(self.guard.can_open()[0])
        self.assertFalse(self.guard.can_close()[0])
        self.assertTrue(self.guard.accept_new_account())
        self.assertTrue(self.guard.can_open()[0])

    def test_unsafe_keys_are_refused(self):
        self.client.key["readOnly"] = 1
        self.assertFalse(self.guard.verify())
        self.client.key.update(readOnly=0, permissions={"Spot": ["SpotTrade"], "Wallet": ["Withdraw"]})
        self.assertFalse(self.guard.verify())
        self.assertIn("withdraw", self.guard.detail)
        self.client.key.update(permissions={"Spot": []})
        self.assertFalse(self.guard.verify())
        self.client.key.update(permissions={"Spot": ["SpotTrade"]}, uta=0)
        self.assertFalse(self.guard.verify())

    def test_unreachable_blocks_opening_but_not_closing(self):
        self.client.unreachable = True
        self.assertFalse(self.guard.verify())
        self.assertEqual(self.guard.state, "unreachable")
        self.assertFalse(self.guard.can_open()[0])
        self.assertTrue(self.guard.can_close()[0])

    def test_broker_places_no_order_when_unverified(self):
        self.client.key["readOnly"] = 1
        b = DemoBroker(self.conn, "t", self.client, sleep=lambda x: None, guard=self.guard)
        sig = Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True)
        self.assertIsNone(b.open_position(sig, 10.0))
        self.assertEqual(self.client.orders, [])
        self.assertIn("not verified", b.last_error)


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.bot, self.api, self.conn, self.broker, _ = make_bot(env="demo")
        self.client = self.broker.client
        sig = Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "pullback")
        self.tid = self.broker.open_position(sig, 10.0)
        self.prices = {"BTC/USDT": 100.0}

    def run_rec(self):
        return reconcile(self.conn, self.client, "exchange_demo", ["BTC/USDT"], self.prices)[0]

    def test_clean_when_database_matches_exchange(self):
        self.assertEqual(self.run_rec(), [])

    def test_missing_holdings_is_critical(self):
        self.client.holdings["BTC"] = 0.0
        self.assertTrue(any(i.level == "CRITICAL" and "wallet holds only" in i.text for i in self.run_rec()))

    def test_untracked_holdings_is_a_warning(self):
        self.client.holdings["BTC"] += 5.0
        issues = self.run_rec()
        self.assertTrue(issues and all(i.level == "WARNING" for i in issues))

    def test_unknown_astra_order_is_critical(self):
        self.client.history.append({"orderId": "mystery", "link": "astra-xyz", "side": "Buy", "qty": 1.0, "symbol": "BTC/USDT",
                                    "time": int(time.time() * 1000) + 5})
        self.assertTrue(any(i.level == "CRITICAL" and "not in the database" in i.text for i in self.run_rec()))

    def test_astra_orders_from_before_the_upgrade_are_ignored(self):
        self.client.history.append({"orderId": "old", "link": "astra-old", "side": "Buy", "qty": 1.0, "symbol": "BTC/USDT", "time": 5})
        self.assertEqual(self.run_rec(), [])

    def test_manual_orders_not_made_by_astra_are_ignored(self):
        self.client.history.append({"orderId": "m", "link": "", "side": "Buy", "qty": 1.0, "symbol": "BTC/USDT"})
        self.assertEqual(self.run_rec(), [])

    def test_open_order_is_a_warning(self):
        self.client.extra_open_orders.append({"symbol": "BTC/USDT", "orderId": "o1", "link": "", "side": "Buy", "status": "New"})
        self.assertEqual([i.level for i in self.run_rec()], ["WARNING"])

    def test_price_through_stop_is_critical(self):
        self.prices["BTC/USDT"] = 90.0
        self.assertTrue(any("below its stop" in i.text for i in self.run_rec()))

    def test_bot_halts_on_critical_mismatch_and_reports_clean_later(self):
        self.client.holdings["BTC"] = 0.0
        out = self.bot.run_reconcile(auto=True)
        self.assertIn("CRITICAL", out)
        self.assertTrue(self.bot.halted())
        self.assertTrue(any(m.startswith("ALERT") for m in self.api.sent))
        self.client.holdings["BTC"] = 9.99
        self.assertIn("CLEAN", self.bot.run_reconcile(auto=True))
        self.assertTrue(any("clean again" in m for m in self.api.sent))


class UpgradeCompatibility(unittest.TestCase):
    def test_v1_0_database_is_migrated_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            c = sqlite3.connect(path)
            c.executescript("""CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER, symbol TEXT NOT NULL,
                environment TEXT NOT NULL, strategy_version TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, entry_price REAL NOT NULL,
                stop_loss REAL NOT NULL, take_profit REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open');
                INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit)
                VALUES('BTC/USDT','simulation','1.0','buy',1,100,97,106);""")
            c.commit()
            c.close()
            conn = connect(path)
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(trades)")]
            self.assertTrue({"strategy", "entry_order_id", "exit_order_id"} <= set(cols))
            self.assertEqual(conn.execute("SELECT symbol FROM trades").fetchone()[0], "BTC/USDT")

    def test_old_config_without_new_risk_fields_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            text = open("config.yaml").read().replace("  max_open_risk_pct: 2.0       # all open stops combined may lose at most this much\n", "") \
                .replace("  leverage: 1                  # spot only: no borrowing, must stay 1\n", "")
            p = os.path.join(d, "old.yaml")
            open(p, "w").write(text)
            s = load_settings(p, env={})
            validate_safety(s)
            self.assertEqual((s.risk.max_open_risk_pct, s.risk.leverage), (2.0, 1))


class RiskV11(unittest.TestCase):
    def test_combined_open_risk_cap(self):
        s = load_settings(env={})
        conn = connect(":memory:")
        b = SimBroker(conn, "t")
        for sym in ("A/USDT", "B/USDT", "C/USDT"):
            sig = Signal(sym, "1h", 80, 100.0, 50.0, 200.0, 2.0, "t", "r", True)
            self.assertIsNotNone(b.open_position(sig, 1.0))       # about $50 risk each
        ok, why = can_open(conn, s, 10000, "D/USDT", "simulation", new_risk=49.0)
        self.assertTrue(ok, why)                           # a 4th trade keeps the total under 2%
        ok, why = can_open(conn, s, 10000, "D/USDT", "simulation", new_risk=60.0)
        self.assertFalse(ok)
        self.assertIn("combined open risk", why)

    def test_config_limits_and_leverage_guard(self):
        s = load_settings(env={})
        self.assertEqual((s.risk.maximum_open_trades, s.risk.max_open_risk_pct, s.risk.daily_loss_limit_pct, s.risk.leverage),
                         (4, 2.0, 2.0, 1))
        with self.assertRaises(ConfigError):
            validate_safety(replace(s, risk=replace(s.risk, leverage=3)))

    def test_risk_command(self):
        bot, api, *_ = make_bot()
        send(bot, "/risk")
        self.assertIn("leverage 1x", api.sent[-1])
        self.assertIn("Combined open risk", api.sent[-1])


class EquityAndStats(unittest.TestCase):
    def test_status_breaks_down_pnl(self):
        bot, api, conn, broker, _ = make_bot()
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "breakout")
        broker.open_position(sig, 10)
        broker.check_exits("X/USDT", {"low": 99, "high": 107})
        s = bot.summary()
        self.assertAlmostEqual(s["change"], s["realised"] + s["unrealised"] + s["other"], places=6)
        self.assertGreater(s["realised"], 0)
        self.assertAlmostEqual(s["equity"] - s["baseline"], s["realised"], places=4)
        send(bot, "/status")
        self.assertIn("Realised", api.sent[-1])
        self.assertIn("Unrealised", api.sent[-1])
        self.assertIn("Fees paid", api.sent[-1])

    def test_fund_after_baseline_is_not_counted_as_profit(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        set_state(conn, "demo_start_equity", "50000.0")
        send(bot, "/fund 5000")
        self.assertEqual(float(get_state(conn, "demo_deposits")), 5000.0)

    def test_strategy_statistics(self):
        conn = connect(":memory:")
        for pnl, strat in ((100, "breakout"), (-50, "breakout"), (100, "breakout"), (-50, "pullback")):
            conn.execute("INSERT INTO trades(symbol, environment, strategy_version, strategy, side, qty, entry_price, stop_loss, "
                         "take_profit, status, pnl, fees, closed_at, r_multiple) VALUES('X/USDT','simulation','t',?,'buy',1,10,9,12,"
                         "'closed',?,1.0,datetime('now'),0)", (strat, pnl))
        conn.execute("INSERT INTO signals(symbol, timeframe, strategy_version, strategy, score, status) VALUES('X','1h','t','breakout',10,'rejected')")
        conn.commit()
        s = strategy_stats(conn, "simulation", "breakout", 10000)
        self.assertEqual((s["n"], s["wins"], s["losses"]), (3, 2, 1))
        self.assertAlmostEqual(s["win_rate"], 66.666, places=2)
        self.assertEqual((s["avg_win"], s["avg_loss"], s["net"], s["fees"]), (100.0, -50.0, 150.0, 3.0))
        self.assertAlmostEqual(s["profit_factor"], 4.0)
        self.assertEqual((s["max_dd"], s["rejected"]), (50.0, 1))
        self.assertIn("too few to judge", format_stats("breakout", s))
        self.assertIn("no closed trades", format_stats("x", strategy_stats(conn, "simulation", "oversold_bounce")))


class AlertTests(unittest.TestCase):
    def test_connection_lost_then_restored(self):
        class Down(FakeMarket):
            ok = False

            def get_price(self, symbol):
                if not Down.ok:
                    raise ExchangeError("down")
                return super().get_price(symbol)

            def get_candles(self, *a, **k):
                if not Down.ok:
                    raise ExchangeError("down")
                return super().get_candles(*a, **k)
        bot, api, *_ = make_bot(market=Down(breakout_candles()))
        for _ in range(3):
            bot.last_scan = 0
            bot.tick()
        self.assertEqual(sum("CONNECTION LOST" in m for m in api.sent), 1)
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(sum("CONNECTION LOST" in m for m in api.sent), 1)     # not repeated
        Down.ok = True
        bot.last_scan = 0
        bot.tick()
        self.assertTrue(any("Connection restored" in m for m in api.sent))

    def test_daily_loss_limit_alert_sent_once(self):
        bot, api, conn, broker, _ = make_bot()
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True)
        broker.open_position(sig, 90)
        broker.check_exits("X/USDT", {"low": 90, "high": 100})          # a big loss
        bot.check_daily_limit()
        bot.check_daily_limit()
        self.assertEqual(sum("DAILY LOSS LIMIT" in m for m in api.sent), 1)

    def test_verify_failure_halts_and_bybit_outage_only_warns(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        broker.client.key["readOnly"] = 1
        bot.run_verify()
        self.assertTrue(bot.halted())
        self.assertTrue(any("account verification failed" in m for m in api.sent))
        bot2, api2, conn2, broker2, _ = make_bot(env="demo")
        broker2.client.unreachable = True
        bot2.run_verify()
        self.assertFalse(bot2.halted())
        self.assertTrue(any("API CONNECTION LOST" in m for m in api2.sent))

    def test_stop_command_wording(self):
        bot, api, *_ = make_bot()
        send(bot, "/stop")
        self.assertIn("EMERGENCY STOP ACTIVATED", api.sent[-1])

    def test_new_order_id_columns_exist_and_are_filled(self):
        conn = connect(":memory:")
        b = DemoBroker(conn, "t", FakeDemoClient(), sleep=lambda x: None)
        sig = Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True)
        tid = b.open_position(sig, 10.0)
        b.close_trade(tid, 100.0, "manual")
        row = conn.execute("SELECT entry_order_id, exit_order_id FROM trades").fetchone()
        self.assertTrue(row[0] and row[1] and row[0] != row[1])


def candles_hlc(*rows):
    return [{"time": 1000 + i, "open": c, "high": h, "low": l, "close": c, "volume": 1} for i, (h, l, c) in enumerate(rows)]


def add_decision(conn, n, symbol="X/USDT", outcome="target", reason="4h trend is not up", regime="range", risk_pct=0.015):
    """Inserts a judged decision plus a rejected signal pointing at it."""
    conn.execute("INSERT INTO decision_points(symbol, candle_time, price, atr, regime, volatility, trend_4h, adx_4h, rsi_1h, hour_utc) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?)", (symbol, n * 3_600_000 * 49, 100.0, 1.0, regime, "normal", "flat", 15.0, 55.0, 3))
    did = conn.execute("SELECT id FROM decision_points WHERE symbol=? AND candle_time=?", (symbol, n * 3_600_000 * 49)).fetchone()[0]
    final = {"target": 2.0, "stop": -1.0, "time": 0.2}[outcome]
    conn.execute("INSERT INTO signal_outcomes(decision_id, status, entry, stop, target, risk_pct, rr, horizon_bars, outcome, "
                 "bars_to_hit, mfe_r, mae_r, final_r) VALUES(?, 'resolved', 100, 98.5, 103, ?, 2.0, 48, ?, 5, 1.0, 0.5, ?)",
                 (did, risk_pct, outcome, final))
    conn.execute("INSERT INTO signals(symbol, timeframe, strategy_version, strategy, score, status, reject_reason, decision_id) "
                 "VALUES(?, '1h', 't', 'breakout', 0, 'rejected', ?, ?)", (symbol, reason, did))
    conn.commit()


class RegressionFromLiveRun(unittest.TestCase):
    """Bugs seen on the real Bybit demo deployment of v1.1.0."""

    def test_testtrade_orders_do_not_trigger_a_reconcile_mismatch(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        round_trip(broker)
        issues = reconcile(conn, broker.client, "exchange_demo", ["BTC/USDT"], {"BTC/USDT": 100.0})[0]
        self.assertEqual([i for i in issues if i.level == "CRITICAL"], [])

    def test_changing_amounts_do_not_repeat_the_same_alert(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        set_state(conn, "watchlist", "DOGE/USDT")
        broker.client.holdings["DOGE"] = 1000.0
        bot.run_reconcile(auto=True)
        broker.client.holdings["DOGE"] = 1001.0
        bot.run_reconcile(auto=True)
        bot.run_reconcile(auto=True)
        self.assertEqual(sum("Reconciliation notice" in m for m in api.sent), 1)
        self.assertTrue(any("Not explained by Astra" in m for m in api.sent))
        self.assertFalse(bot.halted())


class DecisionData(unittest.TestCase):
    def test_scan_records_features_and_links_every_signal(self):
        bot, api, conn, broker, _ = make_bot()
        bot.tick()
        rows = conn.execute("SELECT * FROM decision_points").fetchall()
        self.assertGreaterEqual(len(rows), 1)
        for col in ("regime", "volatility", "trend_4h", "adx_4h", "rsi_1h", "atr_pct", "atr_percentile", "volume_ratio"):
            self.assertIsNotNone(rows[0][col], col)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM signals WHERE decision_id IS NULL").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM signal_outcomes WHERE status='pending'").fetchone()[0], len(rows))
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decision_points").fetchone()[0], len(rows))   # same candle, no duplicate

    def test_model_version_is_recorded(self):
        bot, api, conn, *_ = make_bot()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0], 1)
        send(bot, "/models")
        self.assertIn("v1.0.0", api.sent[-1])

    def test_features_and_regime(self):
        c1 = breakout_candles()
        f = astra_features.compute_features(c1, agg4(c1))
        self.assertEqual(f["trend_4h"], "up")
        self.assertIn(f["regime"], ("uptrend", "range", "transition"))
        self.assertGreater(f["atr_pct"], 0)
        self.assertIsNone(astra_features.compute_features(c1[:30], agg4(c1[:30])))
        self.assertAlmostEqual(astra_features.correlation([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], [2, 4, 6, 8, 10, 12, 14, 16, 18, 20]), 1.0)

    def test_triple_barrier_labels(self):
        W = astra_data.walk_barriers
        r = W(candles_hlc((101, 99.5, 100), (105, 100, 104)), 100, 98, 104, 5, 2.0)
        self.assertEqual((r["outcome"], r["bars"], r["final_r"]), ("target", 2, 2.0))
        self.assertAlmostEqual(r["mfe"], 2.5)
        self.assertEqual(W(candles_hlc((100.5, 97.9, 98)), 100, 98, 104, 5, 2.0)["outcome"], "stop")
        self.assertEqual(W(candles_hlc((105, 97, 100)), 100, 98, 104, 5, 2.0)["outcome"], "stop")      # both touched: stop first
        quiet = candles_hlc(*[(101, 99.5, 100.4)] * 5)
        r = W(quiet, 100, 98, 104, 5, 2.0)
        self.assertEqual(r["outcome"], "time")
        self.assertAlmostEqual(r["final_r"], 0.2)
        self.assertIsNone(W(candles_hlc(*[(101, 99.5, 100)] * 3), 100, 98, 104, 5, 2.0))

    def test_outcomes_are_resolved_from_later_closed_candles_only(self):
        conn = connect(":memory:")
        feats = {"price": 100.0, "atr": 1.0}
        did = astra_data.record_decision(conn, "X/USDT", 500, feats, "t")
        later = [{"time": 501, "open": 100, "high": 101, "low": 99.5, "close": 100.5, "volume": 1},
                 {"time": 502, "open": 100.5, "high": 104, "low": 100, "close": 103.5, "volume": 1},
                 {"time": 503, "open": 103, "high": 200, "low": 1, "close": 150, "volume": 1}]       # unfinished candle: ignored

        class M:
            def get_candles(self, *a, **k):
                return later
        self.assertEqual(astra_data.resolve_outcomes(conn, M()), 1)
        row = conn.execute("SELECT * FROM signal_outcomes WHERE decision_id=?", (did,)).fetchone()
        self.assertEqual((row["status"], row["outcome"], row["bars_to_hit"]), ("resolved", "target", 2))

    def test_orders_and_risk_events_are_recorded(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        bot.tick()
        orders = conn.execute("SELECT * FROM execution_orders WHERE side='Buy'").fetchall()
        self.assertTrue(orders and orders[0]["status"] == "filled" and orders[0]["slippage_pct"] > 0)
        send(bot, "/close BTC")
        confirm(bot, api)
        self.assertTrue(conn.execute("SELECT COUNT(*) FROM execution_orders WHERE side='Sell'").fetchone()[0] >= 1)
        send(bot, "/stop")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='manual_stop'").fetchone()[0], 1)
        bot2, api2, conn2, broker2, _ = make_bot(env="demo", client=FakeDemoClient(reject=True))
        send(bot2, "/auto on")
        bot2.tick()
        self.assertTrue(conn2.execute("SELECT COUNT(*) FROM execution_orders WHERE status='rejected'").fetchone()[0] >= 1)

    def test_snapshots_record_portfolio_state(self):
        bot, api, conn, *_ = make_bot()
        bot.tick()
        row = conn.execute("SELECT * FROM portfolio_snapshots").fetchone()
        self.assertEqual(row["environment"], "simulation")
        self.assertGreater(row["equity"], 0)

    def test_v1_1_database_gets_decision_link_column(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "v11.db")
            c = sqlite3.connect(path)
            c.executescript("CREATE TABLE signals (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, timeframe TEXT NOT NULL, "
                            "strategy_version TEXT NOT NULL, score REAL NOT NULL, status TEXT NOT NULL);")
            c.commit()
            c.close()
            conn = connect(path)
            self.assertIn("decision_id", [r["name"] for r in conn.execute("PRAGMA table_info(signals)")])


class InsightsTests(unittest.TestCase):
    def test_wilson_interval(self):
        lo, hi = wilson(5, 10)
        self.assertAlmostEqual(lo, 0.237, places=2)
        self.assertAlmostEqual(hi, 0.763, places=2)
        self.assertEqual(wilson(0, 0), (0.0, 1.0))

    def test_rejection_verdicts_need_enough_data(self):
        conn = connect(":memory:")
        for i in range(40):
            add_decision(conn, i, outcome="target" if i < 24 else "stop", reason="4h trend is not up")        # 60% hit rate
        for i in range(40):
            add_decision(conn, 100 + i, outcome="target" if i < 8 else "stop", reason="RSI not oversold")      # 20% hit rate
        for i in range(10):
            add_decision(conn, 200 + i, outcome="target", reason="no pullback to EMA20")
        text = astra_insights.rejection_report(conn)
        lines = {l.split(":")[0]: l for l in text.splitlines()}
        self.assertIn("clearly above break-even", lines["- 4h trend is not up"])
        self.assertIn("clearly below break-even", lines["- RSI not oversold"])
        self.assertIn("too few to judge", lines["- no pullback to EMA20"])

    def test_overlapping_hourly_decisions_are_not_counted_as_independent(self):
        conn = connect(":memory:")
        for i in range(120):                               # 120 consecutive hours: all share nearly the same future
            add_decision(conn, 0, symbol="S%d/USDT" % i, outcome="target" if i < 80 else "stop", reason="RSI not oversold")
            conn.execute("UPDATE decision_points SET candle_time=? WHERE symbol=?", (i * 3_600_000, "S%d/USDT" % i))
        conn.commit()
        text = astra_insights.rejection_report(conn)
        self.assertIn("120 cases (~3 independent)", text)
        self.assertIn("too few to judge", text)

    def test_reason_numbers_are_normalised(self):
        self.assertEqual(astra_insights.normalize_reason("score 65 below minimum 75"), "score # below minimum #")

    def test_insights_flag_only_well_supported_patterns_and_warn_about_chance(self):
        conn = connect(":memory:")
        for i in range(60):
            add_decision(conn, i, outcome="target" if i < 40 else "stop", regime="range")
        text = astra_insights.insights_report(conn)
        self.assertIn("regime=range", text)
        self.assertIn("not proof", text)
        self.assertIn("below 200", text)
        self.assertIn("No decisions", astra_insights.insights_report(connect(":memory:")))

    def test_strategy_stats_include_expectancy_and_confidence(self):
        conn = connect(":memory:")
        for pnl, r in ((100, 2.0), (-50, -1.0), (100, 2.0), (-50, -1.0)):
            conn.execute("INSERT INTO trades(symbol, environment, strategy_version, strategy, side, qty, entry_price, stop_loss, take_profit, "
                         "status, pnl, fees, closed_at, r_multiple) VALUES('X','simulation','t','breakout','buy',1,10,9,12,'closed',?,1,datetime('now'),?)", (pnl, r))
        conn.commit()
        s = strategy_stats(conn, "simulation", "breakout")
        self.assertAlmostEqual(s["expectancy_r"], 0.5)
        self.assertIsNotNone(s["sqn"])
        self.assertLess(s["win_ci"][0], 50.0)
        self.assertGreater(s["win_ci"][1], 50.0)
        self.assertIn("expectancy +0.50R", format_stats("breakout", s))


class NewRiskControls(unittest.TestCase):
    def setUp(self):
        self.s = load_settings(env={})
        self.conn = connect(":memory:")

    def add_closed(self, pnl, when):
        self.conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status, "
                          "pnl, fees, closed_at, r_multiple) VALUES('X/USDT','simulation','t','buy',1,10,9,12,'closed',?,0,datetime('now', ?),0)",
                          (pnl, when))
        self.conn.commit()

    def test_weekly_loss_limit(self):
        self.add_closed(-300, "-3 days")
        self.add_closed(-300, "-4 days")                      # -6% over the week, nothing today
        ok, why = can_open(self.conn, self.s, 10000, "Y/USDT", "simulation")
        self.assertEqual((ok, why), (False, "weekly loss limit reached"))

    def test_old_losses_do_not_count_for_the_week(self):
        self.add_closed(-600, "-9 days")
        self.assertTrue(can_open(self.conn, self.s, 10000, "Y/USDT", "simulation")[0])

    def test_consecutive_loss_pause_and_expiry(self):
        for _ in range(3):
            self.add_closed(-10, "-1 hours")
        ok, why = can_open(self.conn, self.s, 10000, "Y/USDT", "simulation")
        self.assertFalse(ok)
        self.assertIn("consecutive-loss pause", why)
        conn2 = connect(":memory:")
        self.conn = conn2
        for _ in range(3):
            self.add_closed(-10, "-7 hours")
        self.assertTrue(can_open(conn2, self.s, 10000, "Y/USDT", "simulation")[0])

    def test_a_win_breaks_the_streak(self):
        self.add_closed(-10, "-3 hours")
        self.add_closed(+10, "-2 hours")
        self.add_closed(-10, "-1 hours")
        self.assertTrue(can_open(self.conn, self.s, 10000, "Y/USDT", "simulation")[0])

    def test_max_drawdown_triggers_emergency_stop_until_resumed(self):
        bot, api, conn, *_ = make_bot()
        set_state(conn, "peak_equity_simulation", "12000")
        bot.check_drawdown()
        self.assertTrue(bot.halted())
        self.assertTrue(any("MAX DRAWDOWN" in m for m in api.sent))
        n = len(api.sent)
        bot.check_drawdown()
        self.assertEqual(len(api.sent), n)                    # not repeated
        send(bot, "/resume")
        confirm(bot, api)
        self.assertIn("reference was reset", api.sent[-1])
        bot.check_drawdown()
        self.assertFalse(bot.halted())


class DashboardTests(unittest.TestCase):
    def test_menu_shows_buttons_and_state(self):
        bot, api, conn, *_ = make_bot()
        send(bot, "/menu")
        self.assertIn("ASTRA v", api.sent[-1])
        labels = [b["text"] for row in api.last_markup["inline_keyboard"] for b in row]
        for want in ("📊 Status", "🛡 Risk", "📤 Export data", "🛑 STOP"):
            self.assertIn(want, labels)

    def test_button_edits_the_same_message_with_navigation(self):
        bot, api, conn, *_ = make_bot()
        bot.handle_update({"update_id": 1, "callback_query": {"id": "c", "from": {"id": OWNER}, "data": "m:status",
                                                              "message": {"message_id": 77}}})
        edit = api.edits[-1]
        self.assertEqual(edit["message_id"], 77)
        self.assertIn("Realised", edit["text"])
        nav = [b["callback_data"] for row in edit["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(nav, ["m:menu", "m:status"])

    def test_auto_and_stop_buttons(self):
        bot, api, conn, *_ = make_bot()
        before = bot.mode()
        bot.handle_update({"update_id": 1, "callback_query": {"id": "c1", "from": {"id": OWNER}, "data": "m:auto",
                           "message": {"message_id": 5, "date": int(time.time())}}})
        self.assertNotEqual(bot.mode(), before)
        bot.handle_update({"update_id": 2, "callback_query": {"id": "c2", "from": {"id": OWNER}, "data": "m:stop",
                           "message": {"message_id": 5, "date": int(time.time())}}})
        self.assertTrue(bot.halted())
        labels = [b["text"] for row in api.edits[-1]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("▶ Resume", labels)

    def test_stranger_cannot_press_buttons(self):
        bot, api, conn, *_ = make_bot()
        bot.handle_update({"update_id": 1, "callback_query": {"id": "c", "from": {"id": 1}, "data": "m:stop", "message": {"message_id": 5}}})
        self.assertFalse(bot.halted())

    def test_charts_are_real_png_images(self):
        conn = connect(":memory:")
        for i, eq in enumerate((10000, 10050, 10020, 10120, 10080)):
            conn.execute("INSERT INTO portfolio_snapshots(environment, equity, open_trades) VALUES('simulation', ?, 0)", (eq,))
        conn.commit()
        for png in (astra_charts.equity_chart(conn, "simulation"), astra_charts.drawdown_chart(conn, "simulation"),
                    astra_charts.strategy_chart(conn, "simulation", list(STRATEGIES))):
            self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNone(astra_charts.equity_chart(connect(":memory:"), "simulation"))

    def test_chart_command_sends_a_photo(self):
        bot, api, conn, *_ = make_bot()
        for eq in (10000, 10100, 10050):
            conn.execute("INSERT INTO portfolio_snapshots(environment, equity, open_trades) VALUES('simulation', ?, 0)", (eq,))
        conn.commit()
        send(bot, "/chart equity")
        self.assertEqual(len(api.photos), 1)
        send(bot, "/chart nonsense")
        self.assertIn("Use /chart", api.sent[-1])

    def test_export_contains_every_dataset_and_a_readme(self):
        bot, api, conn, *_ = make_bot()
        bot.tick()
        send(bot, "/export")
        z = zipfile.ZipFile(io.BytesIO(api.docs[-1]["_bytes"] if "_bytes" in api.docs[-1] else b""))
        names = set(z.namelist())
        self.assertTrue({"README.txt", "decisions.csv", "signals.csv", "trades.csv", "orders.csv", "risk_events.csv", "portfolio.csv"} <= names)
        self.assertIn("HYPOTHETICAL", z.read("README.txt").decode())
        self.assertGreater(len(z.read("decisions.csv").decode().splitlines()), 1)

    def test_information_commands_all_answer(self):
        bot, api, conn, *_ = make_bot()
        bot.tick()
        for cmd in ("/regime", "/intelligence", "/health", "/drawdown", "/insights", "/rejected", "/models", "/performance", "/kill"):
            before = len(api.sent)
            send(bot, cmd)
            self.assertEqual(len(api.sent), before + 1, cmd)
            self.assertTrue(api.sent[-1].strip(), cmd)
        self.assertTrue(bot.halted())                         # /kill is the emergency stop


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")

    def test_buy_and_sell_balance_with_fees_in_either_coin(self):
        led.post_opening(self.conn, "e", {"USDT": (10000.0, 10000.0)})
        led.post_buy(self.conn, "e", "DOGE/USDT", 100.0, 0.05, 0.1, 0.0, trade_id=1)       # fee taken in DOGE
        led.post_sell(self.conn, "e", "DOGE/USDT", 99.9, 0.06, 0.0, 0.005994, trade_id=1)   # fee taken in USDT
        n, bad = led.verify(self.conn, "e")
        self.assertEqual((n, bad), (3, 0))
        bal = led.balances(self.conn, "e")
        self.assertAlmostEqual(bal["USDT"], 10000 - 5.0 + 99.9 * 0.06 - 0.005994, places=6)
        self.assertNotIn("DOGE", bal)                      # fully sold, nothing left over

    def test_database_refuses_to_edit_or_delete_ledger_rows(self):
        led.post_deposit(self.conn, "e", "USDT", 100.0, 100.0)
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE ledger_entries SET qty = 999")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM ledger_entries")
        self.assertEqual(led.balances(self.conn, "e")["USDT"], 100.0)

    def test_unbalanced_transaction_is_refused_and_writes_nothing(self):
        with self.assertRaises(led.LedgerError):
            led.post(self.conn, "e", "bad", [("USDT", 5.0, 5.0), ("DOGE", -1.0, -1.0)])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0], 0)

    def test_unexplained_ignores_rounding_but_sees_real_differences(self):
        led.post_opening(self.conn, "e", {"USDT": (1000.0, 1000.0), "BTC": (0.5, 30000.0)})
        self.assertEqual(led.unexplained(self.conn, "e", {"USDT": 1000.0, "BTC": 0.5}), {})
        self.assertEqual(led.unexplained(self.conn, "e", {"USDT": 1000.0000001, "BTC": 0.5}), {})
        d = led.unexplained(self.conn, "e", {"USDT": 900.0, "BTC": 0.5, "DOGE": 40.0})
        self.assertEqual(set(d), {"USDT", "DOGE"})
        self.assertAlmostEqual(d["USDT"], -100.0)

    def test_recent_transactions_newest_first(self):
        led.post_deposit(self.conn, "e", "USDT", 1.0, 1.0, "first")
        led.post_deposit(self.conn, "e", "USDT", 2.0, 2.0, "second")
        txs = led.recent_transactions(self.conn, "e", 5)
        self.assertEqual(txs[0][0]["note"], "second")


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.bot, self.api, self.conn, self.broker, _ = make_bot(env="demo")
        self.client = self.broker.client
        self.assertTrue(self.bot.init_accounting())

    def sig(self):
        return Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "pullback")

    def test_opening_balance_comes_from_the_wallet(self):
        self.assertEqual(led.balances(self.conn, "exchange_demo"), {"USDT": 50000.0})
        self.assertEqual(led.verify(self.conn, "exchange_demo"), (1, 0))
        self.assertTrue(self.bot.init_accounting())            # second call changes nothing
        self.assertEqual(led.verify(self.conn, "exchange_demo"), (1, 0))

    def test_a_full_trade_keeps_ledger_equal_to_the_exchange_wallet(self):
        tid = self.broker.open_position(self.sig(), 10.0)
        self.assertEqual(led.unexplained(self.conn, "exchange_demo", self.client.wallet_balances()), {})
        self.client.price = 106.0
        self.broker.close_trade(tid, 106.0, "take_profit")
        self.assertEqual(led.unexplained(self.conn, "exchange_demo", self.client.wallet_balances()), {})
        n, bad = led.verify(self.conn, "exchange_demo")
        self.assertEqual((n, bad), (3, 0))
        fills = self.conn.execute("SELECT exec_id, side FROM exchange_fills").fetchall()
        self.assertEqual(sorted(f["side"] for f in fills), ["Buy", "Sell"])
        self.assertEqual(len({f["exec_id"] for f in fills}), 2)

    def test_recording_the_same_fills_twice_never_duplicates(self):
        self.broker.open_position(self.sig(), 10.0)
        execs = [{"qty": 1.0, "price": 100.0, "fee": 0.1, "fee_coin": "USDT", "exec_id": "ord1-x", "time": 1}]
        for _ in range(3):
            astra_accounting.record_fills(self.conn, "exchange_demo", "BTC/USDT", "Buy", "ord1", "", execs)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM exchange_fills WHERE exec_id='ord1-x'").fetchone()[0], 1)

    def test_testtrade_leaves_everything_reconciled(self):
        round_trip(self.bot.broker)
        self.assertEqual(led.unexplained(self.conn, "exchange_demo", self.client.wallet_balances()), {})
        issues = reconcile(self.conn, self.client, "exchange_demo", ["BTC/USDT"], {"BTC/USDT": 100.0})[0]
        self.assertEqual(issues, [])

    def test_outside_holdings_warn_and_accept_is_explicit_and_audited(self):
        self.client.holdings["DOGE"] = 1000.0                  # bought by hand, outside Astra
        issues = reconcile(self.conn, self.client, "exchange_demo", ["DOGE/USDT"], {"DOGE/USDT": 0.06})[0]
        self.assertEqual([i.level for i in issues], ["WARNING"])
        self.assertIn("/accept", issues[0].text)
        send(self.bot, "/accept")                              # preview only
        self.assertIn("DOGE", self.api.sent[-1])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM account_adjustments").fetchone()[0], 0)
        self.assertIn("DOGE", led.unexplained(self.conn, "exchange_demo", self.client.wallet_balances()))
        send(self.bot, "/accept confirm bought by hand in the Bybit app")
        self.assertIn("1 audited adjustment", self.api.sent[-1])
        adj = self.conn.execute("SELECT * FROM account_adjustments").fetchone()
        self.assertEqual((adj["asset"], adj["reason"]), ("DOGE", "bought by hand in the Bybit app"))
        self.assertEqual(led.unexplained(self.conn, "exchange_demo", self.client.wallet_balances()), {})
        self.assertEqual(led.verify(self.conn, "exchange_demo")[1], 0)
        send(self.bot, "/audit")
        self.assertIn("bought by hand", self.api.sent[-1])
        send(self.bot, "/accept")
        self.assertIn("Nothing to accept", self.api.sent[-1])

    def test_an_astra_fill_missing_from_the_database_is_critical_until_recorded(self):
        self.client.history.append({"orderId": "orphan", "link": "astra-zz", "side": "Buy", "qty": 1.0, "symbol": "BTC/USDT",
                                    "time": int(time.time() * 1000) + 50, "exec_id": "orphan-x"})
        issues = reconcile(self.conn, self.client, "exchange_demo", ["BTC/USDT"], {"BTC/USDT": 100.0})[0]
        self.assertTrue(any(i.level == "CRITICAL" and "not in the database" in i.text for i in issues))
        astra_accounting.record_fills(self.conn, "exchange_demo", "BTC/USDT", "Buy", "orphan", "astra-zz",
                                      [{"qty": 1.0, "price": 100.0, "exec_id": "orphan-x", "time": 1}])
        issues = reconcile(self.conn, self.client, "exchange_demo", ["BTC/USDT"], {"BTC/USDT": 100.0})[0]
        self.assertFalse(any(i.level == "CRITICAL" for i in issues))

    def test_reconciliation_runs_are_kept_for_the_audit_trail(self):
        self.bot.run_reconcile(auto=True)
        self.assertGreaterEqual(self.conn.execute("SELECT COUNT(*) FROM reconciliation_runs").fetchone()[0], 1)
        send(self.bot, "/audit")
        self.assertIn("clean", self.api.sent[-1].lower())


class EquityExplanation(unittest.TestCase):
    def test_every_dollar_of_change_is_attributed(self):
        conn = connect(":memory:")
        led.post_opening(conn, "e", {"USDT": (10000.0, 10000.0), "DOGE": (1000.0, 50.0)})   # DOGE at $0.05 when ledger began
        wallet = {"USDT": 10000.0, "DOGE": 1000.0}
        b = astra_accounting.breakdown(conn, "e", wallet, {"DOGE": 0.06}, exchange_equity=10060.0, baseline=10050.0, deposits=0.0)
        self.assertAlmostEqual(b["change"], 10.0)
        self.assertAlmostEqual(b["untracked_move"], 10.0)         # coins Astra did not trade went up 10 cents each... x1000
        self.assertAlmostEqual(b["realised"], 0.0)
        self.assertAlmostEqual(b["unexplained"], 0.0, places=6)
        self.assertEqual(b["rows"][0]["asset"], "USDT")

    def test_open_fees_and_realised_pnl_are_not_double_counted(self):
        conn = connect(":memory:")
        conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status, fees) "
                     "VALUES('BTC/USDT','e','t','buy',2,100,95,110,'open',0.4)")
        conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status, fees, pnl, closed_at) "
                     "VALUES('ETH/USDT','e','t','buy',1,50,45,60,'closed',0.2,9.0,datetime('now'))")
        conn.commit()
        wallet = {"USDT": 10000 - 200 + 9, "BTC": 2.0}
        b = astra_accounting.breakdown(conn, "e", wallet, {"BTC": 104.0}, exchange_equity=9809 + 208, baseline=10000.0, deposits=0.0)
        self.assertAlmostEqual(b["unrealised_gross"], 8.0)
        self.assertAlmostEqual(b["unrealised"], 8.0 - 0.4)
        self.assertAlmostEqual(b["realised"], 9.0)
        self.assertAlmostEqual(b["change"], 17.0)
        self.assertAlmostEqual(b["other"], 17.0 - 9.0 - 7.6)


class CashAwareSizing(unittest.TestCase):
    def setUp(self):
        self.s = load_settings(env={})
        self.conn = connect(":memory:")

    def test_enough_cash_changes_nothing(self):
        self.assertEqual(fit_size(self.conn, self.s, 10000, 10000, 100.0, 10.0, "simulation"), (10.0, ""))

    def test_partial_cash_scales_the_trade_down(self):
        qty, why = fit_size(self.conn, self.s, 10000, 700, 100.0, 10.0, "simulation")
        self.assertAlmostEqual(qty, 700 * 0.99 / 100.0)
        self.assertIn("sized down", why)

    def test_too_little_cash_skips_instead_of_a_tiny_trade(self):
        qty, why = fit_size(self.conn, self.s, 10000, 200, 100.0, 10.0, "simulation")
        self.assertEqual(qty, 0.0)
        self.assertIn("not enough", why)

    def test_exposure_cap_leaves_cash_free(self):
        self.conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status) "
                          "VALUES('X/USDT','simulation','t','buy',75,100,90,120,'open')")
        self.conn.commit()                                           # $7,500 already open; cap is 80% of $10,000
        qty, why = fit_size(self.conn, self.s, 10000, 10000, 100.0, 10.0, "simulation")
        self.assertAlmostEqual(qty, 5.0)
        self.assertIn("exposure cap", why)

    def test_low_free_usdt_skips_quietly_and_never_sends_an_order(self):
        client = FakeDemoClient()
        client.holdings["USDT"] = 300.0                                          # almost all of the account is tied up elsewhere
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        set_state(conn, "watchlist", "BTC/USDT,ETH/USDT,SOL/USDT,XRP/USDT,ADA/USDT,DOGE/USDT")
        send(bot, "/auto on")
        bot.tick()
        self.assertEqual(client.orders, [])                          # nothing reached the exchange
        self.assertFalse(any(m.startswith("ORDER SUBMITTED") for m in api.sent))
        self.assertLessEqual(sum(m.startswith("Skipped") for m in api.sent), 1)          # one notice, not one per coin
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM signals WHERE reject_reason LIKE 'not enough%'").fetchone()[0], 2)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='insufficient_cash'").fetchone()[0], 2)

    def test_partial_cash_places_a_smaller_order_that_fits(self):
        client = FakeDemoClient()
        client.holdings["USDT"] = 15000.0
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        send(bot, "/auto on")
        bot.tick()
        spent = sum(float(q) * client.price for side, q, *_ in client.orders if side == "Buy")
        self.assertGreater(len(client.orders), 0)
        self.assertLessEqual(spent, 15000.0 + 1e-6)

    def test_an_exchange_balance_refusal_does_not_flood_the_chat(self):
        bot, api, conn, broker, _ = make_bot(env="demo", client=FakeDemoClient(reject=True))
        bot.init_accounting()
        set_state(conn, "watchlist", "BTC/USDT,ETH/USDT,SOL/USDT,XRP/USDT")
        send(bot, "/auto on")
        bot.tick()
        self.assertFalse(any(m.startswith("ORDER NOT PLACED") for m in api.sent))
        self.assertLessEqual(sum(m.startswith("Skipped") for m in api.sent), 1)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='insufficient_cash'").fetchone()[0], 1)


class AccountingCommands(unittest.TestCase):
    CMDS = ("/account", "/equity", "/balances", "/pnl", "/fees", "/ledger", "/audit", "/funnel", "/status")

    def run_all(self, bot, api):
        for cmd in self.CMDS:
            before = len(api.sent)
            send(bot, cmd)
            self.assertEqual(len(api.sent), before + 1, cmd)
            self.assertNotIn("went wrong", api.sent[-1], cmd)
            self.assertTrue(api.sent[-1].strip(), cmd)

    def test_all_accounting_commands_answer_in_simulation(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        bot.tick()
        self.run_all(bot, api)
        send(bot, "/ledger")
        self.assertIn("buy", api.sent[-1].lower())

    def test_all_accounting_commands_answer_in_demo_mode(self):
        client = FakeDemoClient()
        client.holdings["DOGE"] = 500.0
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        send(bot, "/auto on")
        bot.tick()
        self.run_all(bot, api)

    def test_fee_report_matches_the_trades(self):
        bot, api, conn, broker, _ = make_bot()
        sig = Signal("X/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "breakout")
        broker.open_position(sig, 10)
        broker.check_exits("X/USDT", {"low": 99, "high": 107})
        total = conn.execute("SELECT SUM(fees) FROM trades WHERE status='closed'").fetchone()[0]
        send(bot, "/fees")
        self.assertIn("%.2f" % total, api.sent[-1])
        ledger_fees = conn.execute("SELECT SUM(usd_value) FROM ledger_entries WHERE asset='FEES' AND environment='simulation'").fetchone()[0]
        self.assertAlmostEqual(ledger_fees, total, places=6)               # ledger and trades agree to the cent

    def test_simulation_ledger_always_matches_the_simulated_cash(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        for _ in range(3):
            bot.last_scan = 0
            bot.tick()
        bal = led.balances(conn, "simulation")
        self.assertAlmostEqual(bal["USDT"], broker.cash(), places=4)
        self.assertEqual(led.verify(conn, "simulation")[1], 0)


class HistoryCommand(unittest.TestCase):
    def test_history_marks_astra_fills_recorded_and_unrecorded_and_manual(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        client = broker.client
        bot.init_accounting()
        sig = Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "pullback")
        broker.open_position(sig, 10.0)                                  # recorded Astra buy
        now = int(time.time() * 1000)
        client.history.append({"orderId": "orphan", "link": "astra-lost", "side": "Buy", "qty": 7.0, "symbol": "BTC/USDT",
                               "time": now - 7_200_000, "exec_id": "orphan-x", "price": 100.0})          # Astra order never saved
        client.history.append({"orderId": "hand", "link": "", "side": "Buy", "qty": 3.0, "symbol": "BTC/USDT",
                               "time": now + 9, "exec_id": "hand-x", "price": 100.0})            # placed in the Bybit app
        send(bot, "/history BTC")
        text = api.sent[-1]
        self.assertIn("NOT in Astra's database", text)
        self.assertIn("recorded in Astra's database", text)
        self.assertIn("NOT placed by Astra", text)
        self.assertIn("Astra bought 17", text)                          # 10 recorded + 7 orphan
        self.assertIn("Other orders bought 3", text)
        self.assertIn("Wallet holds", text)

    def test_history_usage_empty_and_simulation(self):
        bot, api, *_ = make_bot(env="demo")
        send(bot, "/history")
        self.assertIn("Use /history", api.sent[-1])
        send(bot, "/history ETH 5")
        self.assertIn("no fills", api.sent[-1])
        bot2, api2, *_ = make_bot()
        send(bot2, "/history BTC")
        self.assertIn("only works in Bybit demo mode", api2.sent[-1])


class RecoveryAndAdoption(unittest.TestCase):
    def test_unconfirmed_buy_is_recovered_automatically_and_trading_resumes(self):
        client = FakeDemoClient(fail_fill=True)
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        send(bot, "/auto on")
        bot.tick()
        self.assertTrue(bot.halted())
        self.assertEqual(len(bot.pending()), 1)
        self.assertTrue(any("keeps checking" in m for m in api.sent))
        self.assertEqual(broker.open_trades(), [])
        client.fail_fill = False                                  # Bybit's fill list catches up
        bot.last_scan = 0
        bot.tick()
        self.assertTrue(any(m.startswith("RECOVERED") for m in api.sent))
        self.assertEqual(bot.pending(), [])
        self.assertGreaterEqual(len(broker.open_trades()), 1)
        self.assertTrue(any("Trading resumed" in m for m in api.sent))
        n = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        bot.recover_pending()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], n)      # never recorded twice

    def test_unconfirmed_sell_is_finished_later_and_not_sold_twice(self):
        client = FakeDemoClient()
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        sig = Signal("BTC/USDT", "1h", 80, 100.0, 97.0, 106.0, 2.0, "t", "r", True, "", "pullback")
        broker.open_position(sig, 10.0)
        client.fail_fill = True
        send(bot, "/close BTC")
        confirm(bot, api)
        self.assertEqual([p["kind"] for p in bot.pending()], ["sell"])
        sells = [o for o in client.orders if o[0] == "Sell"]
        bot.last_scan = 0
        bot.tick()
        self.assertEqual([o for o in client.orders if o[0] == "Sell"], sells)       # no second sell while one is pending
        client.fail_fill = False
        bot.last_scan = 0
        bot.tick()
        self.assertEqual(conn.execute("SELECT status FROM trades").fetchone()[0], "closed")
        self.assertEqual(bot.pending(), [])
        self.assertEqual(led.unexplained(conn, "exchange_demo", client.wallet_balances()), {})

    def orphan_setup(self, held=334.142):
        client = FakeDemoClient()
        client.holdings["LINK"] = held
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        bot.init_accounting()
        when = int(time.time() * 1000) - 3 * 3600 * 1000
        client.history.append({"orderId": "o1", "link": "astra-abc", "side": "Buy", "qty": 334.476, "price": 9.204, "fee": 0.334476,
                               "fee_coin": "LINK", "symbol": "LINK/USDT", "time": when, "exec_id": "o1-x"})
        stamp = astra_adopt._utc(when)
        conn.execute("INSERT INTO signals(symbol, timeframe, strategy_version, strategy, score, status, reject_reason, entry, stop_loss, take_profit, created_at) "
                     "VALUES('LINK/USDT','1h','t','breakout',90,'rejected','fill not confirmed',9.2,9.05,9.51,?)", (stamp,))
        conn.commit()
        return bot, api, conn, broker, client

    def test_adopt_previews_then_takes_over_an_unrecorded_astra_buy(self):
        bot, api, conn, broker, client = self.orphan_setup()
        send(bot, "/adopt")
        self.assertIn("LINK/USDT", api.sent[-1])
        self.assertIn("stop 9.05", api.sent[-1])
        self.assertEqual(broker.open_trades(), [])                          # a preview changes nothing
        send(bot, "/adopt confirm")
        t = conn.execute("SELECT * FROM trades").fetchone()
        self.assertEqual((t["symbol"], t["status"], t["entry_order_id"]), ("LINK/USDT", "open", "o1"))
        self.assertAlmostEqual(t["qty"], 334.142, places=3)
        self.assertEqual((t["stop_loss"], t["take_profit"]), (9.05, 9.51))
        self.assertLess(t["opened_at"], astra_adopt._utc(int(time.time() * 1000) - 2 * 3600 * 1000))
        self.assertEqual(led.unexplained(conn, "exchange_demo", client.wallet_balances()), {})   # ledger already had the coins
        self.assertEqual(led.verify(conn, "exchange_demo")[1], 0)
        send(bot, "/adopt confirm")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 1)           # never adopted twice
        self.assertIn("Nothing to adopt", api.sent[-1])

    def test_adopt_refuses_when_the_wallet_is_not_explained_by_astra_buys(self):
        bot, api, conn, broker, client = self.orphan_setup(held=900.0)
        send(bot, "/adopt confirm")
        self.assertEqual(broker.open_trades(), [])
        self.assertIn("not adopting", api.sent[-1])

    def test_a_neighbouring_trade_cannot_hide_an_unrecorded_buy(self):
        conn = connect(":memory:")
        conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status, opened_at) "
                     "VALUES('DOGE/USDT','exchange_demo','t','buy',33719.1,0.05737,0.056,0.06,'open','2026-11-30 01:00:07')")
        conn.commit()
        ms = lambda s: int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
        lost = {"order_id": "a", "side": "Buy", "price": 0.05747, "time_ms": ms("2026-11-30 00:00:02")}
        kept = {"order_id": "b", "side": "Buy", "price": 0.05737, "time_ms": ms("2026-11-30 01:00:02")}
        self.assertFalse(astra_adopt.is_recorded(conn, "DOGE/USDT", lost))      # one hour earlier: genuinely missing
        self.assertTrue(astra_adopt.is_recorded(conn, "DOGE/USDT", kept))       # the trade made before order ids existed

    def test_fill_confirmation_falls_back_to_the_order_summary(self):
        client = FakeDemoClient(fail_fill=True)
        client.order_summary = lambda sym, oid: {"status": "Filled", "qty": 5.0, "avg": 100.0, "fee": 0.005, "side": "Buy"}
        b = DemoBroker(connect(":memory:"), "t", client, sleep=lambda x: None)
        execs = b.confirm_order("BTC/USDT", "Buy", "ord1")
        self.assertEqual((execs[0]["qty"], execs[0]["fee_coin"]), (5.0, "BTC"))


class ClarityAndFeeAware(unittest.TestCase):
    def test_fee_aware_size_makes_the_loss_at_the_stop_match_the_risk_budget(self):
        qty = position_size(10000, 100.0, 98.0, 0.5, fee_rate=0.001)
        loss_at_stop = qty * (100.0 - 98.0) + 0.001 * qty * (100.0 + 98.0)
        self.assertAlmostEqual(loss_at_stop, 50.0, places=6)           # price move plus both fees = exactly the 0.5% budget
        self.assertLess(qty, position_size(10000, 100.0, 98.0, 0.5))

    def test_tradable_now_is_free_cash_or_the_exposure_room(self):
        client = FakeDemoClient()
        client.holdings["USDT"] = 900.0
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        send(bot, "/tradable")
        self.assertIn("Tradable now  $891.00", api.sent[-1])             # 99% of the free USDT
        send(bot, "/status")
        self.assertIn("Tradable now", api.sent[-1])
        send(bot, "/menu")
        self.assertIn("Tradable now", api.sent[-1])

    def test_exposure_cap_can_be_the_limit(self):
        client = FakeDemoClient()
        client.holdings["USDT"] = 40000.0
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        conn.execute("INSERT INTO trades(symbol, environment, strategy_version, side, qty, entry_price, stop_loss, take_profit, status) "
                     "VALUES('X/USDT','exchange_demo','t','buy',390,100,90,120,'open')")
        conn.commit()                                                    # $39,000 already in trades against a $50,000 account
        send(bot, "/tradable")
        self.assertIn("exposure cap", api.sent[-1])

    def test_account_separates_real_holdings_from_dust(self):
        client = FakeDemoClient()
        client.holdings.update({"DOGE": 1000.0, "BTC": 2e-06})
        bot, api, conn, broker, _ = make_bot(env="demo", client=client)
        send(bot, "/account")
        text = api.sent[-1]
        self.assertIn("dust coin(s)", text)
        self.assertIn("Tradable now", text)

    def test_baseline_can_be_shown_corrected_and_is_audited(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        send(bot, "/baseline")
        self.assertIn("Started with", api.sent[-1])
        send(bot, "/baseline abc")
        self.assertIn("Use /baseline", api.sent[-1])
        send(bot, "/baseline 9991.10")
        self.assertIn("9991.10", api.sent[-1])
        self.assertAlmostEqual(broker.start_equity(), 9991.10)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='baseline_changed'").fetchone()[0], 1)
        bot2, api2, *_ = make_bot()
        send(bot2, "/baseline 5")
        self.assertIn("simulation", api2.sent[-1])


def retime(candles, last_close_age_minutes):
    """Gives candles real millisecond timestamps so that the newest finished one closed this many minutes ago."""
    last_open = int(time.time() * 1000 - last_close_age_minutes * 60000 - 3_600_000)
    for i, c in enumerate(candles):
        c["time"] = last_open - (len(candles) - 1 - i) * 3_600_000
    return candles


class UniverseAndGates(unittest.TestCase):
    def test_order_book_walk_gives_average_price_and_slippage(self):
        avg, slip, filled = astra_universe.simulate_buy([(100.0, 1.0), (101.0, 1.0), (102.0, 10.0)], 150.0)
        self.assertAlmostEqual(filled, 150.0)
        self.assertAlmostEqual(avg, 150.0 / (1.0 + 50.0 / 101.0), places=6)
        self.assertAlmostEqual(slip, (avg - 100.0) / 100.0 * 100, places=6)
        self.assertEqual(astra_universe.simulate_buy([], 100.0), (0.0, 0.0, 0.0))

    def test_screen_keeps_only_liquid_tight_tradable_usdt_markets(self):
        def fake(path, params):
            if "tickers" in path:
                def tk(sym, bid, ask, turn):
                    return {"symbol": sym, "bid1Price": str(bid), "ask1Price": str(ask), "turnover24h": str(turn)}
                return {"list": [tk("BTCUSDT", 100.00, 100.01, 9e8), tk("HYPEUSDT", 30.00, 30.003, 2.8e7), tk("USDCUSDT", 1.0, 1.0001, 5e9),
                                 tk("BTC3LUSDT", 5.0, 5.001, 9e7), tk("WIDEUSDT", 10.0, 10.2, 9e7), tk("LOWUSDT", 1.0, 1.0002, 1e6),
                                 tk("SUSPUSDT", 2.0, 2.0002, 9e7)]}
            ins = lambda sym, base, status="Trading": {"symbol": sym, "baseCoin": base, "quoteCoin": "USDT", "status": status}
            return {"list": [ins("BTCUSDT", "BTC"), ins("HYPEUSDT", "HYPE"), ins("USDCUSDT", "USDC"), ins("BTC3LUSDT", "BTC3L"),
                             ins("WIDEUSDT", "WIDE"), ins("LOWUSDT", "LOW"), ins("SUSPUSDT", "SUSP", "PreLaunch")]}
        with mock.patch.object(astra_universe, "bybit_public", fake):
            rows, seen = astra_universe.screen()
        self.assertEqual([r["symbol"] for r in rows], ["BTC/USDT", "HYPE/USDT"])
        self.assertEqual(seen, 4)                                      # stablecoin, leveraged token and non-trading pair never counted

    def test_shadow_commands_validate_against_bybit(self):
        bot, api, conn, *_ = make_bot()
        ok = lambda sym: (sym != "FAKE/USDT", "Bybit has no spot market called FAKE/USDT")
        with mock.patch.object(astra_universe, "instrument_ok", ok):
            send(bot, "/shadow add hype")
            send(bot, "/shadow add FAKE")
            self.assertIn("Not added", api.sent[-1])
            send(bot, "/shadow add BTC")
            self.assertIn("already a trading coin", api.sent[-1])
        send(bot, "/shadow list")
        self.assertIn("HYPE/USDT", api.sent[-1])
        send(bot, "/shadow remove HYPE")
        self.assertEqual(bot.shadow_list(), [])

    def test_shadow_coin_is_recorded_but_never_traded(self):
        bot, api, conn, broker, _ = make_bot()
        set_state(conn, "watchlist", "")
        set_state(conn, "shadow", "HYPE/USDT")
        send(bot, "/auto on")
        bot.tick()
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM decision_points WHERE symbol='HYPE/USDT'").fetchone()[0], 1)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM signals WHERE status='shadow'").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM execution_orders").fetchone()[0], 0)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM signal_outcomes WHERE status='pending'").fetchone()[0], 1)

    def test_stale_market_data_is_refused_and_reported_once(self):
        market = FakeMarket(retime(breakout_candles(), 300))
        bot, api, conn, broker, _ = make_bot(market=market)
        send(bot, "/auto on")
        for _ in range(2):
            bot.last_scan = 0
            bot.tick()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decision_points").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 0)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='stale_data'").fetchone()[0], 1)
        self.assertEqual(sum("looks stale" in m for m in api.sent), 1)

    def test_fresh_market_data_passes_the_gate(self):
        bot, api, conn, *_ = make_bot(market=FakeMarket(retime(breakout_candles(), 20)))
        bot.tick()
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM decision_points").fetchone()[0], 1)

    def test_orders_need_bybit_data_not_a_fallback_exchange(self):
        class Fallback(FakeMarket):
            source = "binance"
        bot, api, conn, broker, _ = make_bot(env="demo", market=Fallback(breakout_candles()))
        bot.init_accounting()
        send(bot, "/auto on")
        bot.tick()
        self.assertEqual(broker.client.orders, [])
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM signals WHERE reject_reason LIKE '%not from Bybit%'").fetchone()[0], 1)
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM risk_events WHERE kind='non_bybit_data'").fetchone()[0], 1)

    def test_every_order_decision_leaves_a_receipt(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        bot.tick()
        r = conn.execute("SELECT * FROM decision_receipts WHERE passed=1").fetchone()
        d = json.loads(r["detail"])
        self.assertEqual((d["app_version"], r["environment"]), (astra_config_version(), "simulation"))
        self.assertIn("max_open_risk_pct", d["limits"])
        client = FakeDemoClient()
        client.holdings["USDT"] = 300.0
        bot2, api2, conn2, broker2, _ = make_bot(env="demo", client=client)
        bot2.init_accounting()
        send(bot2, "/auto on")
        bot2.tick()
        self.assertGreaterEqual(conn2.execute("SELECT COUNT(*) FROM decision_receipts WHERE passed=0").fetchone()[0], 1)

    def test_execution_report_incidents_and_screen_commands(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/execution")
        self.assertIn("No orders recorded", api.sent[-1])
        send(bot, "/auto on")
        bot.tick()
        send(bot, "/close BTC")
        confirm(bot, api)
        send(bot, "/execution")
        self.assertIn("Execution quality", api.sent[-1])
        bot.risk_event("startup", "v-test started")
        send(bot, "/incidents")
        self.assertIn("startup", api.sent[-1])
        rows = [{"symbol": "HYPE/USDT", "turnover": 2.8e7, "spread_pct": 0.01}, {"symbol": "BTC/USDT", "turnover": 9e8, "spread_pct": 0.001}]
        with mock.patch.object(astra_universe, "screen", lambda: (rows, 400)):
            send(bot, "/screen")
        self.assertIn("HYPE", api.sent[-1])
        self.assertIn("[trading]", api.sent[-1])
        slow = {"best_ask": 10.0, "best_bid": 9.99, "spread_pct": 0.1, "avg_price": 10.02, "slippage_pct": 0.2, "filled_usd": 4000, "depth_1pct_usd": 8000, "complete": True}
        with mock.patch.object(astra_universe, "book_slippage", lambda sym, usd: slow):
            send(bot, "/coin LINK 4000")
        self.assertIn("costly", api.sent[-1])

    def test_daily_audit_is_sent_once_per_day(self):
        bot, api, conn, *_ = make_bot()
        set_state(conn, "last_daily_audit", "2000-01-01")
        fixed = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        with mock.patch("astra_bot.datetime") as dt:
            dt.now.return_value = fixed
            bot.maybe_daily_audit()
            n = len(api.sent)
            bot.maybe_daily_audit()
        self.assertTrue(any("Daily audit" in m for m in api.sent))
        self.assertEqual(len(api.sent), n)

    def test_export_includes_receipts(self):
        bot, api, conn, *_ = make_bot()
        send(bot, "/auto on")
        bot.tick()
        send(bot, "/export")
        z = zipfile.ZipFile(io.BytesIO(api.docs[-1]["_bytes"]))
        self.assertIn("receipts.csv", z.namelist())
        self.assertGreater(len(z.read("receipts.csv").decode().splitlines()), 1)


def astra_config_version():
    from astra_config import VERSION
    return VERSION


class DustIsNotADifference(unittest.TestCase):
    def test_a_few_billionths_of_a_coin_is_ignored_but_real_amounts_are_not(self):
        conn = connect(":memory:")
        led.post_opening(conn, "e", {"BTC": (2.607e-06, 0.15), "USDT": (100.0, 100.0)})
        wallet = {"BTC": 2.61e-06, "USDT": 100.0}
        self.assertIn("BTC", led.unexplained(conn, "e", wallet))                          # old behaviour without prices
        self.assertEqual(led.unexplained(conn, "e", wallet, {"BTC": 59000.0}), {})         # worth $0.0002: noise
        self.assertIn("BTC", led.unexplained(conn, "e", {"BTC": 0.001, "USDT": 100.0}, {"BTC": 59000.0}))   # $59 is real
        self.assertIn("USDT", led.unexplained(conn, "e", {"BTC": 2.607e-06, "USDT": 101.0}, {"BTC": 59000.0}))
        self.assertEqual(led.unexplained(conn, "e", {"BTC": 2.607e-06, "USDT": 100.2}, {"BTC": 59000.0}), {})   # 20 cents

    def test_reconcile_account_and_accept_stay_quiet_about_dust(self):
        bot, api, conn, broker, _ = make_bot(env="demo")
        client = broker.client
        bot.init_accounting()
        client.holdings["BTC"] = 3e-09                                   # appears in the wallet only, worth nothing
        issues = reconcile(conn, client, "exchange_demo", ["BTC/USDT"], {"BTC/USDT": 59000.0})[0]
        self.assertEqual(issues, [])
        send(bot, "/accept")
        self.assertIn("Nothing to accept", api.sent[-1])
        send(bot, "/account")
        self.assertIn("all explained", api.sent[-1])


class HealthWatchdog(unittest.TestCase):
    def test_health_fails_when_the_main_loop_goes_silent_and_recovers(self):
        import astra_health
        astra_health.beat()
        self.assertEqual(astra_health.health_status()[0], 200)
        code, text = astra_health.health_status(time.time() + astra_health.STALL_AFTER + 5)
        self.assertEqual(code, 503)
        self.assertIn("stalled", text)
        astra_health.beat()
        self.assertEqual(astra_health.health_status()[0], 200)

    def test_every_pass_of_the_main_loop_sends_a_heartbeat(self):
        import astra_health
        bot, api, *_ = make_bot()
        astra_health._last_beat = time.time() - 3600
        bot.api.call = lambda method, **p: [] if method == "getUpdates" else {}
        bot.poll()
        self.assertEqual(astra_health.health_status()[0], 200)


class BackupTests(unittest.TestCase):
    def test_backup_then_restore_on_fresh_disk(self):
        api = FakeAPI()
        conn = connect(":memory:")
        set_state(conn, "marker", "hello")
        conn.execute("INSERT INTO equity_snapshots(equity, open_trades) VALUES(123.0, 0)")
        conn.commit()
        mgr = astra_backup.BackupManager(api, OWNER)
        self.assertTrue(mgr.backup(conn, "test"))
        self.assertIsNotNone(api.pinned)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fresh.db")
            mgr2 = astra_backup.BackupManager(api, OWNER)
            self.assertIn("restored", mgr2.restore_if_missing(path))
            restored = connect(path)
            self.assertEqual(get_state(restored, "marker"), "hello")
            self.assertEqual(restored.execute("SELECT equity FROM equity_snapshots").fetchone()[0], 123.0)
            self.assertIn("local database", mgr2.restore_if_missing(path))   # existing file is never overwritten

    def test_garbage_backup_is_refused(self):
        api = FakeAPI()
        api.docs.append({"message_id": 1, "document": {"file_id": "f0"}, "_bytes": b"not a database"})
        api.pinned = api.docs[0]
        with tempfile.TemporaryDirectory() as d:
            note = astra_backup.BackupManager(api, OWNER).restore_if_missing(os.path.join(d, "x.db"))
            self.assertIn("failed validation", note)
            self.assertFalse(os.path.exists(os.path.join(d, "x.db")))

    def test_failed_backup_is_not_retried_every_minute(self):
        class Broken(FakeAPI):
            def send_document(self, *a, **k):
                raise ExchangeError("network down")
        mgr = astra_backup.BackupManager(Broken(), OWNER)
        self.assertTrue(mgr.due())
        self.assertFalse(mgr.backup(connect(":memory:"), "x"))
        self.assertFalse(mgr.due())            # waits before trying again
        self.assertIn("network down", mgr.last_error)

    def test_no_backup_found_is_a_fresh_start(self):
        with tempfile.TemporaryDirectory() as d:
            note = astra_backup.BackupManager(FakeAPI(), OWNER).restore_if_missing(os.path.join(d, "x.db"))
            self.assertIn("fresh start", note)


class MarketFallback(unittest.TestCase):
    def test_falls_back_to_binance(self):
        real = astra_market._get
        calls = []

        def fake(url, params, timeout=8):
            calls.append(url.split("/")[2])
            if "bybit" in url or "bytick" in url:
                raise ExchangeError("handshake timed out")
            if "ticker/price" in url:
                return {"price": "91234.5"}
            return [[1000, "1", "2", "0.5", "1.5", "10", 0], [2000, "1.5", "2.5", "1", "2", "12", 0]]
        astra_market._get = fake
        try:
            c = astra_market.MultiSourceClient()
            self.assertEqual(c.get_price("BTC/USDT"), 91234.5)
            self.assertEqual(c.get_candles("BTC/USDT", "1h", 2)[-1]["close"], 2.0)
            self.assertEqual(c.source, "binance")
            n = len(calls)
            c.get_price("ETH/USDT")
            self.assertEqual(calls[n:], ["data-api.binance.vision"])
        finally:
            astra_market._get = real

    def test_all_sources_down_raises(self):
        real = astra_market._get
        astra_market._get = lambda *a, **k: (_ for _ in ()).throw(ExchangeError("down"))
        try:
            with self.assertRaises(ExchangeError):
                astra_market.MultiSourceClient().get_price("BTC/USDT")
        finally:
            astra_market._get = real


if __name__ == "__main__":
    unittest.main()
