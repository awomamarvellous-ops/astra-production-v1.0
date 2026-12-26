"""python leverage_study.py HISTORY_FOLDER BACKTEST_TRADES_CSV   (offline, simulation only)"""
import sys
from dataclasses import replace

from lab import *
import sim_margin as margin
import sim_perp as perp


def signals(folder, csv_path):
    """name -> trades with market prices (slippage removed), lowest price while held, and hours held."""
    raw = load(folder)
    ctx, out = daily_context(raw), {}
    live = pd.read_csv(csv_path)
    live["symbol"] = live.symbol.str.split("/").str[0]
    live["start"] = pd.to_datetime(live.entry_time + 3_600_000, unit="ms")
    live["end"] = pd.to_datetime(live.exit_time + 3_600_000, unit="ms")
    sets = {name: (g, "1h") for name, g in live.groupby("strategy")}
    for name, tf in [("tsmom", "1d"), ("squeeze", "4h"), ("vol_breakout", "4h"), ("breakout", "4h")]:
        t, _ = run(raw, ctx, name, tf)
        step = pd.Timedelta(hours={"4h": 4, "1d": 24}[tf])
        sets[name + "_" + tf] = (t.assign(start=t.entry_time, end=t.exit_time + step), tf)
    for name, (t, tf) in sets.items():
        rows = []
        for sym, g in t.groupby("symbol"):
            low = raw[sym].low
            for r in g.itertuples():
                held = low[(low.index >= r.start) & (low.index < r.end)]
                if len(held):
                    rows.append(dict(start=r.start, end=r.end, entry=r.entry / (1 + SLIP), exit=r.exit / (1 - SLIP),
                                     low=held.min(), hours=(r.end - r.start).total_seconds() / 3600,
                                     stop_pct=(r.entry - r.stop) / r.entry))
        out[name] = pd.DataFrame(rows).sort_values("start")
    return out


def account(t, module, terms, leverage):
    equity, peak, worst, free, liquidations, n = 1.0, 1.0, 0.0, pd.Timestamp.min, 0, 0
    for r in t.itertuples():
        if r.start < free:
            continue
        size = min(0.005 / (r.stop_pct + 0.002), 0.40)                  # unlevered share of equity
        result, liquidated = module.trade(r.entry, r.exit, r.low, r.hours, leverage, terms)
        equity *= max(1 + size * result, 0.0)                           # size x leverage of value, size of own money
        peak = max(peak, equity)
        worst = max(worst, 1 - equity / peak)
        free, liquidations, n = r.end, liquidations + liquidated, n + 1
    return dict(trades=n, return_pct=100 * (equity - 1), max_dd_pct=100 * worst, liquidations=liquidations)


def main(folder, csv_path):
    rows = []
    for name, t in signals(folder, csv_path).items():
        for market, module, base in (("margin", margin, margin.MarginTerms()), ("perp", perp, perp.PerpTerms())):
            stress = replace(base, slip=2 * base.slip, **({"borrow_apr": 0.30} if market == "margin" else {"funding": 0.0005}))
            for case, terms in (("base", base), ("stress", stress)):
                for lev in (1, 2, 3, 5):
                    rows.append(dict(strategy=name, market=market, case=case, leverage=lev, **account(t, module, terms, lev)))
    out = pd.DataFrame(rows)
    out.to_csv("leverage_results.csv", index=False)
    for market in ("margin", "perp"):
        for col in ("return_pct", "max_dd_pct"):
            x = out[(out.market == market) & (out.case == "base")]
            print("\n%s %s (base)" % (market, col))
            print(x.pivot(index="strategy", columns="leverage", values=col).round(1).to_string())
    x = out[out.case == "stress"]
    print("\nstress return_pct")
    print(x.pivot_table(index="strategy", columns=["market", "leverage"], values="return_pct").round(1).to_string())
    print("liquidations total", int(out.liquidations.sum()))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
