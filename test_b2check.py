"""/bybitcheck: the B2 download test run from inside the bot. Stand-in Bybit and bot."""
import json
import unittest

import astra_b2check as check

H = 3_600_000


def bybit(params):
    rows = [[str(t), "10", "12", "9", "11", "5", "55"] for t in range(params["end"], params["start"] - 1, -H)]
    return "api.bybit.com", json.dumps({"retCode": 0, "result": {"symbol": params["symbol"], "list": rows[:1000]}})


def down(params):
    raise check.st.Temporary("Bybit unreachable: timed out")


class Bot:
    def __init__(self):
        self.said = []

    def say(self, text):
        self.said.append(text)


def run(get):
    bot = Bot()
    first = check.command(bot, get=get, sleep=lambda s: None)
    check.RUNNING["thread"].join(30)
    return first, bot.said


class B2Check(unittest.TestCase):
    def test_success_is_reported(self):
        first, said = run(bybit)
        self.assertIn("started", first)
        self.assertIn("RESULT: finished", said[0])
        self.assertIn("second rebuild matches: True", said[0])

    def test_failure_is_reported_not_raised(self):
        said = run(down)[1]
        self.assertIn("RESULT: FAILED", said[0])
        self.assertIn("timed out", said[0])

    def test_only_one_at_a_time(self):
        import threading
        release = threading.Event()

        def slow(params):
            release.wait(10)
            return bybit(params)
        bot = Bot()
        check.command(bot, get=slow, sleep=lambda s: None)
        self.assertIn("already running", check.command(bot, get=slow))
        release.set()
        check.RUNNING["thread"].join(30)

    def test_the_bot_knows_the_command(self):
        import astra_bot
        self.assertIn("/bybitcheck", astra_bot.HELP)
        with open(astra_bot.__file__, encoding="utf-8") as fh:
            self.assertIn('"/bybitcheck": lambda a: astra_b2check.command(self)', fh.read())


if __name__ == "__main__":
    unittest.main()
