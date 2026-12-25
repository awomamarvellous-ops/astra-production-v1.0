"""The bot's monitor must reproduce lab.py on real history.  python check_monitor.py FOLDER"""
import sys

from lab import *
from regime_study import to_bars
import astra_monitor as mon
from astra_db import connect

COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB")


def main(folder):
    raw = {s: d for s, d in load(folder, VAL_END).items() if s in COINS}
    ctx = daily_context(raw)
    bad, checked = 0, 0
    for name, tf in mon.CANDIDATES.items():
        for s, d in raw.items():
            b = resample(d, tf)
            entry, stop = candidate(name, b, ctx[s])[:2]
            got = mon.signals(name, to_bars(b))
            for i in range(260, len(b)):
                checked += 1
                bad += bool(entry.iloc[i]) != got[i][0] or (got[i][0] and abs(stop.iloc[i] - got[i][1]) > 1e-6 * got[i][1])
    print("signal check: %d bars, %d differences" % (checked, bad))

    start = pd.Timestamp("2025-01-01")
    data = {s + "/USDT": {tf: to_bars(resample(d, tf)) for tf in mon.FRAMES} for s, d in raw.items()}
    now = int(VAL_END.value // 10 ** 6)
    conn = connect(":memory:")
    mon.Monitor(start=int(start.value // 10 ** 6), background=False).process(conn, data, load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).risk, now)
    late = start + pd.Timedelta(days=45)                     # after this both walks have synchronised
    for name, tf in mon.CANDIDATES.items():
        t, _ = run(raw, ctx, name, tf)
        last = resample(raw["BTC"], tf).index[-1]
        ref = {(r.symbol, int(r.entry_time.value // 10 ** 6)): r.r for r in t.itertuples() if r.entry_time > late and r.exit_time < last}
        got = {(r["symbol"].split("/")[0], r["signal_time"]): r["r"] for r in conn.execute(
            "SELECT * FROM research_signals WHERE strategy=? AND status='closed'", (name,))
            if r["signal_time"] > late.value // 10 ** 6 and r["exit_time"] < last.value // 10 ** 6}
        same = [k for k in ref if k in got and abs(ref[k] - got[k]) < 1e-3]
        print("%s %s: lab %d closed trades, monitor %d, identical %d" % (name, tf, len(ref), len(got), len(same)))


if __name__ == "__main__":
    main(sys.argv[1])
