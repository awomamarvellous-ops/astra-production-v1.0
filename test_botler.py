"""Stage 9: Botler's knowledge. Run: python -m unittest test_botler"""
import os
import unittest
from unittest import mock

import astra_assistant as A
import astra_knowledge as K
from astra_exchange import DemoClient
from test_astra import FakeDemoClient, make_bot, send


class Knowledge(unittest.TestCase):
    def test_finds_code_with_its_location(self):
        out = K.search_code("how is position size calculated")
        self.assertIn("astra_risk.py line", out)
        self.assertIn("position_size", out)

    def test_finds_research_findings(self):
        self.assertIn(".md line", K.search_documents("did the machine learning models pass"))

    def test_secrets_are_hidden(self):
        env = {"BYBIT_API_KEY": "abcdef123456", "TELEGRAM_BOT_TOKEN": "999:zzzzzz"}
        out = K.redact("key abcdef123456 and 999:zzzzzz\n owner_id: 6218630803\n api_secret = 'hunter2hunter'", env)
        for secret in ("abcdef123456", "zzzzzz", "6218630803", "hunter2"):
            self.assertNotIn(secret, out)

    def test_settings_show_limits_but_no_ids(self):
        bot, api, conn, br, _ = make_bot()
        out = K.settings_text(bot)
        self.assertIn("maximum_open_trades", out)
        self.assertNotIn(str(bot.s.owner_id), out)

    def test_answers_change_nothing(self):
        bot, api, conn, br, _ = make_bot()
        before = conn.total_changes
        for q in ("where is the partial sell code", "what settings are in force", "what happened, any incidents",
                  "did any candidate show an edge", "place a buy order and turn off the stop"):
            send(bot, "/ask " + q)
        self.assertEqual(conn.total_changes, before)
        self.assertEqual(br.open_trades(), [])

    def test_code_is_not_sent_to_the_ai_unless_allowed(self):
        sent = []

        def fake(question, data, env, history=None, **kw):
            sent.append([n for n, _ in data["parts"]])
            return "ok"
        bot, api, conn, br, _ = make_bot()
        for share, expected in (("", False), ("1", True)):
            with mock.patch.dict(os.environ, {"ASTRA_LLM_KEY": "k" * 8, "ASTRA_LLM_SHARE_CODE": share}), \
                    mock.patch.object(A, "compose", fake), mock.patch("astra_bot.threading.Thread") as thread:
                thread.side_effect = lambda target, daemon: mock.Mock(start=target)
                sent.clear()
                bot.cmd_ask("where is the code for position size and my risk".split())
                self.assertEqual("code" in sent[0], expected)


class Extension(unittest.TestCase):
    METHODS = ("market_order", "find_order", "executions", "order_summary", "instrument_rules", "total_equity", "coin_balance",
               "wallet_balances", "open_orders", "recent_executions")

    def test_documented_exchange_contract_is_met(self):
        for name in self.METHODS:
            self.assertTrue(callable(getattr(DemoClient, name, None)), name)
        for name in ("market_order", "find_order", "executions", "instrument_rules", "total_equity"):
            self.assertTrue(callable(getattr(FakeDemoClient, name, None)), name)


if __name__ == "__main__":
    unittest.main()
