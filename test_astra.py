"""Offline test suite. Run: python -m unittest -v test_astra   (no internet or keys needed)."""
import os
import random
import tempfile
import unittest
from dataclasses import replace

import astra_backup
import astra_indicators as ind
import astra_market
from astra_bot import Bot
from astra_brokers import DemoBroker, FillUncertain, SimBroker, floor_to_step, fmt_decimal
from astra_config import ConfigError, load_settings
from astra_db import connect, get_state, set_state
from astra_exchange import BybitAPIError, ExchangeError
from astra_risk import can_open, position_size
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
        self.calls = []

    def call(self, method, http_timeout=15, **p):
        self.calls.append(method)
        if method == "sendMessage":
            self.sent.append(p["text"])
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

    def total_equity(self):
        return 50000.0

    def coin_balance(self, coin):
        return 50000.0

    def instrument_rules(self, symbol):
        return {"step": "0.001", "min_qty": 0.001, "min_amt": 1.0}

    def market_order(self, symbol, side, qty, link):
        if self.reject:
            raise BybitAPIError(170131, "Insufficient balance")
        self.orders.append((side, qty))
        return "ord%d" % len(self.orders)

    def find_order(self, symbol, link):
        return None

    def executions(self, symbol, order_id):
        if self.fail_fill:
            return []
        side, qty = self.orders[-1]
        q = float(qty)
        if side == "Buy":
            return [{"qty": q, "price": self.price, "fee": q * 0.001, "fee_coin": symbol.split("/")[0]}]
        return [{"qty": q, "price": self.price, "fee": q * self.price * 0.001, "fee_coin": "USDT"}]


def make_bot(env="sim", market=None, minimum_score=75, client=None):
    s = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"})
    s = replace(s, strategy=replace(s.strategy, minimum_score=minimum_score))
    conn = connect(":memory:")
    broker = SimBroker(conn, "t") if env == "sim" else DemoBroker(conn, "t", client or FakeDemoClient(), sleep=lambda x: None)
    api, backup = FakeAPI(), FakeBackup()
    bot = Bot(s, conn, api, market or FakeMarket(breakout_candles()), broker, backup)
    return bot, api, conn, broker, backup


def send(bot, text, uid=OWNER):
    bot.handle_update({"update_id": 1, "message": {"from": {"id": uid}, "text": text}})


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
        b.open_position(sig, 60)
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
        self.assertTrue(any("TRADE OPENED" in m for m in api.sent))
        self.assertIn("trade opened", backup.reasons)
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
        bot.handle_update({"update_id": 2, "callback_query": {"id": "1", "from": {"id": OWNER}, "data": "ok:%d" % sid}})
        self.assertEqual(len(broker.open_trades()), 1)

    def test_emergency_stop_blocks_new_trades(self):
        bot, api, conn, broker, _ = make_bot()
        send(bot, "/auto on")
        send(bot, "/stop")
        bot.tick()
        self.assertEqual(broker.open_trades(), [])
        send(bot, "/resume")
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
        self.assertEqual(len(broker.open_trades()), 2)          # capped by maximum_open_trades = 2
        send(bot, "/status")
        self.assertIn("Bybit demo account", api.sent[-1])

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
