"""python exit_study.py HISTORY_FOLDER BACKTEST_TRADES_CSV"""
import sys

from lab import *
from regime_study import PARTS, to_bars, diff_range
import astra_exits as ex


def replay(raw, entries, tf, kind):
    cache, rows = {}, []
    for sym, g in entries.groupby("symbol"):
        d = resample(raw[sym], tf)
        bars = to_bars(d)
        ind = ex.indicators(bars)
        at = {b["time"]: i for i, b in enumerate(bars)}
        leave = None
        if kind == "tsmom":
            leave = (d.close.pct_change(30) < 0).to_numpy()
        a = atr(d).to_numpy()
        for t in g.itertuples():
            i = at.get(t.start_ms)
            if i is None:
                continue
            if kind == "live":
                args = dict(target=t.target, max_bars=300)
                use = ind
            else:
                args = dict(target=None, max_bars=10 ** 9 if kind == "tsmom" else 120, trail=3.0, leave=leave)
                use = (a, ind[1], ind[2])
            row = dict(symbol=sym, entry_time=pd.to_datetime(bars[i]["time"], unit="ms"), ref=t.ref)
            for m in ex.METHODS:
                out = ex.simulate(bars, use, i, t.entry, t.stop, method=m, **args)
                row[m] = out["r"]
            rows.append(row)
    return pd.DataFrame(rows)


def seq_dd(r):
    c = r.cumsum()
    return float((c.cummax().clip(lower=0) - c).max())


def pf(r):
    loss = -r[r <= 0].sum()
    return r[r > 0].sum() / loss if loss else np.inf


def main(folder, csv_path):
    raw = load(folder)
    ctx = daily_context(raw)
    sets = {}
    live = pd.read_csv(csv_path)
    live["symbol"] = live.symbol.str.split("/").str[0]
    live["start_ms"] = live.entry_time + 3_600_000              # the CSV stamps the signal bar; held from the next one
    live["ref"] = live.r
    for name, g in live.groupby("strategy"):
        sets[name] = replay(raw, g, "1h", "live")
    for name, tf in [("tsmom", "1d"), ("squeeze", "4h"), ("vol_breakout", "4h"), ("breakout", "4h")]:
        t, _ = run(raw, ctx, name, tf)
        t = t.assign(start_ms=t.entry_time.values.astype("datetime64[ms]").astype("int64"), ref=t.r, target=np.nan)
        sets[name + "_" + tf] = replay(raw, t, tf, "tsmom" if name == "tsmom" else "trail")
    rows, passed = [], []
    for name, t in sets.items():
        print(name, "replay of own exit vs original: mean %.3f vs %.3f, within 0.05R on %.1f%% of %d" % (
            t.fixed.mean(), t.ref.mean(), 100 * ((t.fixed - t.ref).abs() < 0.05).mean(), len(t)))
        t = t.sort_values("entry_time")
        for m in ex.METHODS:
            ok = m != "fixed"
            for label, a, z in PARTS:
                x = t[(t.entry_time >= a) & (t.entry_time < z)]
                diff = x[m] - x.fixed
                winners = x.fixed > 0
                lo = hi = 0.0
                if m != "fixed":
                    y = pd.DataFrame({"entry_time": x.entry_time, "r": diff})
                    g = y.groupby(y.entry_time.dt.strftime("%G%V")).r.agg(["sum", "count"]).to_numpy()
                    i = np.random.default_rng(1).integers(0, len(g), (4000, len(g)))
                    lo, hi = np.percentile(g[i, 0].sum(1) / g[i, 1].sum(1), [5, 95])
                rows.append(dict(strategy=name, method=m, part=label, n=len(x), exp=x[m].mean(), diff=diff.mean(), lo=lo, hi=hi,
                                 pf=pf(x[m]), dd_r=seq_dd(x[m]), win=100 * (x[m] > 0).mean(),
                                 winners_cut=100 * (diff[winners] < -0.25).mean() if winners.any() else 0))
                if label != "old_holdout":
                    ok = ok and diff.mean() >= 0.05 and pf(x[m]) >= pf(x.fixed) and seq_dd(x[m]) <= seq_dd(x.fixed)
                    if label == "valid":
                        ok = ok and lo > 0
            if ok:
                passed.append((name, m))
    out = pd.DataFrame(rows)
    out.to_csv("exit_results.csv", index=False)
    for label in ("train", "valid", "old_holdout"):
        print("\nExpectancy R, " + label)
        print(out[out.part == label].pivot(index="strategy", columns="method", values="exp")[list(ex.METHODS)].round(3).to_string())
    print("\nWinners cut by more than 0.25R (%), valid")
    print(out[out.part == "valid"].pivot(index="strategy", columns="method", values="winners_cut")[list(ex.METHODS)].round(0).to_string())
    print("\nPASSED:", passed or "none")
    for n, m in passed:
        print(out[(out.strategy == n) & (out.method == m)].round(3).to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
