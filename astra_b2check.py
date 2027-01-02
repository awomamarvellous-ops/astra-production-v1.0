"""/bybitcheck: runs the Phase B download test where the bot runs. Public Bybit candles only: no orders, no account data.

It works in a temporary folder that is deleted afterwards, and does not touch astra.db or history.db."""
import tempfile
import threading
import time

import astra_quality as quality
import astra_store as st

SYMBOL, INTERVAL, HOURS = "BTC/USDT", "1h", 2160          # 90 days
RUNNING = {"thread": None}


def run(get, sleep):
    lines = ["ASTRA B2 check"]
    try:
        with tempfile.TemporaryDirectory() as root:
            lines.append("requests: %d" % st.backfill(root, SYMBOL, INTERVAL, HOURS, get=get, sleep=sleep))
            lines.append("verify: %s" % ("; ".join(st.verify(root)) or "OK"))
            first, second = st.rebuild(root), st.rebuild(root)
            lines += ["checksum: %s" % first, "second rebuild matches: %s" % (first == second)]
            lines += quality.lines(quality.scorecard(root))
            lines.append("RESULT: finished")
    except Exception as exc:                              # the reply is the evidence, whatever went wrong
        lines.append("RESULT: FAILED. %s: %s" % (type(exc).__name__, str(exc)[:300]))
    return "\n".join(lines)[:3900]                         # Telegram's message limit


def command(bot, get=None, sleep=time.sleep):
    if RUNNING["thread"] is not None and RUNNING["thread"].is_alive():
        return "A B2 check is already running. I will message you when it finishes."
    RUNNING["thread"] = threading.Thread(target=lambda: bot.say(run(get or st.bybit_get, sleep)), daemon=True)
    RUNNING["thread"].start()
    return "B2 check started: 90 days of public BTC candles. No orders. I will message you with the result."
