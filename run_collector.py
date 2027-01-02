"""Open in Pydroid 3 and press Run to start collecting BTC. Press Stop to end it. No API keys, no orders."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SYMBOLS = ["BTC/USDT"]          # add coins here; each one uses more mobile data

import astra_collect as col

if __name__ == "__main__":
    folder = os.path.join(HERE, "astra-data")
    for day in (col.summary(folder) if os.path.isdir(folder) else []):
        print(day)
    print("collecting", SYMBOLS, "- one round a minute; only problems are printed")
    col.Collector(folder, SYMBOLS).run()
