"""No lookahead: a signal and stop at bar i must be identical whether or not later bars exist.
Run: python check_lab.py FOLDER_WITH_HISTORY_CSVS"""
import sys
from lab import *


def main(folder):
    full = {s: d for s, d in load(folder, VAL_END).items() if s in ("BTC", "ETH", "SOL", "XRP", "DOGE")}
    cut = full["BTC"].index[-3000] + pd.Timedelta(hours=7)          # deliberately in the middle of a 4h bar and a day
    short = {s: d[d.index < cut] for s, d in full.items()}
    a, b = daily_context(full), daily_context(short)
    bad = []
    for name, tf in LIST:
        for s in full:
            x, y = candidate(name, resample(full[s], tf), a[s]), candidate(name, resample(short[s], tf), b[s])
            n = len(y[0])
            for k in (0, 1, 3):
                if not x[k].iloc[:n].astype(float).equals(y[k].astype(float)):
                    bad.append((name, tf, s, k))
    print("lookahead differences:", bad or "none", "| checked", len(LIST), "variants on", len(full), "coins")


if __name__ == "__main__":
    main(sys.argv[1])
