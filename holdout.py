"""ONE holdout run for the candidates that advanced. Do not use its output to change any rule."""
import sys
from lab import *

ADVANCED = [("tsmom", "1d"), ("vol_trend", "1d"), ("squeeze", "4h"), ("breakout", "4h"), ("breakout", "1d"),
            ("vol_breakout", "4h"), ("reclaim", "4h")]


def main(folder):
    raw, ctx = load(folder), None
    ctx = daily_context(raw)
    btc = resample(raw["BTC"], "1d").close
    bull = (btc > btc.rolling(100).mean()).shift(1, fill_value=False)
    rows = []
    for name, tf in ADVANCED:
        t, b = run(raw, ctx, name, tf)
        h, bl = t[t.entry_time >= VAL_END], stats(b[b.entry_time >= VAL_END])
        s = stats(h)
        lo, hi = week_ci(h, 1 - 0.05 / len(ADVANCED))
        halves = h.groupby([h.entry_time.dt.year, h.entry_time.dt.month > 6]).r.agg(["mean", "count"])
        halves = halves[halves["count"] >= 20]
        coins = h.groupby("symbol").r.agg(["mean", "count"])
        coins = coins[coins["count"] >= 20]
        e2, x2 = h.entry / (1 + SLIP) * (1 + 2 * SLIP), h.exit / (1 - SLIP) * (1 - 2 * SLIP)
        double = float(net_r(e2, h.stop, x2).mean())
        p = portfolio(h, raw, VAL_END)
        checks = {"trades": s["n"] >= (100 if tf == "1d" else 200), "expectancy": s["exp"] >= 0.10, "lower_bound": lo > 0,
                  "profit_factor": s["pf"] >= 1.15, "beats_blind": s["exp"] - bl["exp"] >= 0.10,
                  "half_years": len(halves) > 0 and (halves["mean"] > 0).mean() >= 2 / 3,
                  "coins": len(coins) > 0 and (coins["mean"] > 0).mean() >= 0.6, "double_slippage": double > 0,
                  "portfolio": p["ret"] > 0 and p["dd"] <= 15}
        when = h.entry_time.dt.normalize()
        up = bull.reindex(when).to_numpy(dtype=bool)
        rows.append(dict(name=name, tf=tf, n=s["n"], exp=s["exp"], win=s["win"], avg_win=s["avg_win"], avg_loss=s["avg_loss"],
                         pf=s["pf"], lo=lo, hi=hi, blind=bl["exp"], double=double, port_ret=p["ret"], port_dd=p["dd"], use=p["use"],
                         btc_up="%+.2f (%d)" % (h.r[up].mean(), up.sum()), btc_down="%+.2f (%d)" % (h.r[~up].mean(), (~up).sum()),
                         failed=",".join(k for k, v in checks.items() if not v) or "NONE"))
        h.to_csv(os.path.join(folder, "holdout_%s_%s.csv" % (name, tf)), index=False)
    res = pd.DataFrame(rows)
    res.to_csv(os.path.join(folder, "results_holdout.csv"), index=False)
    print(res.round(3).to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1])
