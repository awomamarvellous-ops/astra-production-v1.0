"""Historical regime analysis and strategy suitability.  python regime_study.py HISTORY_FOLDER"""
import sys

from lab import *
import astra_regime as rg

CANDS = [("tsmom", "1d"), ("squeeze", "4h"), ("vol_breakout", "4h"), ("breakout", "4h"), ("reclaim", "4h")]
PARTS = [("train", "2021-01-01", "2024-01-01"), ("valid", "2024-01-01", "2025-07-01"), ("old_holdout", "2025-07-01", "2027-01-01")]


def to_bars(d):
    ms = d.index.values.astype("datetime64[ms]").astype("int64")
    return [dict(time=int(t), open=o, high=h, low=l, close=c, volume=v) for t, o, h, l, c, v in
            zip(ms, d.open, d.high, d.low, d.close, d.volume)]


def classify_all(raw, params=None):
    recs, daily = {}, {}
    for s, d in raw.items():
        for tf in ("1h", "4h", "1d"):
            bars = to_bars(resample(d, tf))
            rows = rg.classify(bars, tf, params)
            recs[s, tf] = ({r["time"]: r for r in rows if r}, [r["time"] for r in rows if r])
            if tf == "1d":
                daily[s + "/USDT"] = (bars, rows)
    m = rg.market(daily, params)
    return recs, (m, sorted(m))


def tag(t, recs, mk, tf):
    step = pd.Timedelta(tf.replace("1d", "24h"))
    rows = []
    for r in t.itertuples():
        at = int(r.entry_time.value // 10 ** 6)                  # entry = the moment the signal bar closed
        own = rg.latest_closed(*recs[r.symbol, tf], tf, at)
        day = rg.latest_closed(*recs[r.symbol, "1d"], "1d", at)
        four = rg.latest_closed(*recs[r.symbol, "4h"], "4h", at)
        m = rg.latest_closed(*mk, "1d", at)
        rows.append(dict(daily_trend=day["trend"] if day else "unknown", vol=own["vol"] if own else "unknown",
                         vol_direction=own["vol_direction"] if own else "unknown", combined=rg.combined(four, day),
                         market=m["label"] if m else "unknown", transition=bool(m and m["transition"])))
    return pd.concat([t.reset_index(drop=True), pd.DataFrame(rows)], axis=1)


def cell(t):
    s = stats(t)
    if not s["n"]:
        return dict(n=0)
    seq = t.sort_values("exit_time").r.cumsum()
    coins = t.groupby("symbol").r.agg(["mean", "count"])
    coins = coins[coins["count"] >= 5]
    return dict(n=s["n"], exp=round(s["exp"], 3), pf=round(s["pf"], 2), cost_r=round(s["cost_r"], 3), bars=s["bars"],
                max_dd_r=round(float((seq.cummax().clip(lower=0) - seq).max()), 1),
                coins_pos="%d/%d" % ((coins["mean"] > 0).sum(), len(coins)))


KEEP = {"F1_daily_up": lambda t: t.daily_trend.str.endswith("_up"),
        "F2_market_strong": lambda t: t.market.isin(["broad_strength", "alt_strength", "btc_led"]),
        "F3_not_high_vol": lambda t: t.vol != "high"}


def diff_range(t, mask):
    week = t.entry_time.dt.strftime("%G%V")
    g = pd.DataFrame({"w": week, "r": t.r, "kr": t.r.where(mask, 0.0), "k": mask.astype(int)}).groupby("w").agg(
        r=("r", "sum"), n=("r", "count"), kr=("kr", "sum"), k=("k", "sum")).to_numpy()
    i = np.random.default_rng(1).integers(0, len(g), (4000, len(g)))
    s = g[i].sum(1)
    d = s[:, 2] / np.maximum(s[:, 3], 1) - s[:, 0] / s[:, 1]
    return np.percentile(d, [5, 95])


def main(folder):
    raw = load(folder)
    ctx = daily_context(raw)
    recs, mk = classify_all(raw)
    cells, filters = [], []
    for name, tf in CANDS:
        t, _ = run(raw, ctx, name, tf)
        t = tag(t, recs, mk, tf)
        for label, a, z in PARTS:
            x = part(t, pd.Timestamp(a), pd.Timestamp(z))
            cells.append(dict(strategy=name + "_" + tf, part=label, by="all", value="all", **cell(x)))
            for col in ("daily_trend", "combined", "vol", "vol_direction", "market", "transition"):
                for value, g in x.groupby(col):
                    cells.append(dict(strategy=name + "_" + tf, part=label, by=col, value=value, **cell(g)))
            if name == "reclaim":
                continue
            for f, rule in KEEP.items():
                mask = rule(x)
                kept = x[mask]
                lo, hi = diff_range(x, mask)
                p_all = portfolio(x, raw, pd.Timestamp(a), min(pd.Timestamp(z), x.exit_time.max()))
                p_kept = portfolio(kept, raw, pd.Timestamp(a), min(pd.Timestamp(z), x.exit_time.max())) if len(kept) else None
                filters.append(dict(strategy=name + "_" + tf, filter=f, part=label, n_all=len(x), n_kept=len(kept),
                                    exp_all=x.r.mean(), exp_kept=kept.r.mean() if len(kept) else np.nan, lo=lo, hi=hi,
                                    port_all=p_all["ret"], dd_all=p_all["dd"], port_kept=p_kept["ret"] if p_kept else 0,
                                    dd_kept=p_kept["dd"] if p_kept else 0))
    c, f = pd.DataFrame(cells), pd.DataFrame(filters)
    c.to_csv("regime_suitability.csv", index=False)
    f.to_csv("regime_filters.csv", index=False)
    print(f.round(3).to_string(index=False))
    passed = []
    for key, g in f.groupby(["strategy", "filter"]):
        g = g.set_index("part")
        if all(g.loc[p, "n_kept"] >= 50 and g.loc[p, "exp_kept"] - g.loc[p, "exp_all"] >= 0.05 for p in ("train", "valid")) \
                and g.loc["valid", "lo"] > 0:
            passed.append(key)
    print("PASSED the preregistered bar:", passed or "none")
    ok = c[(c.part != "old_holdout") & (c.by != "all")]
    wide = ok.pivot_table(index=["strategy", "by", "value"], columns="part", values=["n", "exp"])
    wide = wide[(wide["n"]["train"] >= 50) & (wide["n"]["valid"] >= 50)]
    print("\nCells with 50+ trades in train and valid:")
    print(wide.round(3).to_string())

    print("\nStability (label changes per 100 bars) and agreement with the default settings")
    for label, params in [("default", None), ("confirm=1", {"confirm": 1}), ("confirm=3", {"confirm": 3}),
                          ("adx_trend=15", {"adx_trend": 15.0}), ("adx_trend=25", {"adx_trend": 25.0}),
                          ("breadth 0.6/0.4", {"breadth_high": 0.6, "breadth_low": 0.4})]:
        r2, m2 = classify_all(raw, params) if params else (recs, mk)
        for tf in ("1h", "4h", "1d"):
            changes = total = same = 0
            for s in raw:
                seq = [r2[s, tf][0][k]["trend"] for k in r2[s, tf][1]]
                changes += sum(a != b for a, b in zip(seq, seq[1:]))
                total += len(seq)
                same += sum(r2[s, tf][0][k]["trend"] == recs[s, tf][0][k]["trend"] for k in r2[s, tf][1])
            print(label, tf, "changes/100 %.1f" % (100 * changes / total), "agree %.0f%%" % (100 * same / total))
        seq = [m2[0][k]["label"] for k in m2[1]]
        print(label, "market changes/100 days %.1f" % (100 * sum(a != b for a, b in zip(seq, seq[1:])) / len(seq)),
              "agree %.0f%%" % (100 * sum(m2[0][k]["label"] == mk[0][k]["label"] for k in m2[1]) / len(seq)))
    share = pd.Series([mk[0][k]["label"] for k in mk[1]]).value_counts(normalize=True).round(3)
    print("\nShare of days per market label\n" + share.to_string())


if __name__ == "__main__":
    main(sys.argv[1])
