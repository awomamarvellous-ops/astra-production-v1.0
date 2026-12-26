"""Research harness for the pre-registered candidates. Not imported by the bot and places no orders.
Usage: python lab.py FOLDER_WITH_HISTORY_CSVS [--holdout name@tf,...]"""
import glob, os, sys
import numpy as np, pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from astra_backtest import FEE, SLIP
from astra_config import load_settings
from astra_risk import cap_size, check_limits, position_size

TRAIN_END, VAL_END = pd.Timestamp("2024-01-01"), pd.Timestamp("2025-07-01")


def load(folder, end=None):
    out = {}
    for f in sorted(glob.glob(os.path.join(folder, "*USDT_1h.csv"))):
        d = pd.read_csv(f)
        d.index = pd.to_datetime(d.pop("time"), unit="ms")
        out[os.path.basename(f).split("USDT")[0]] = d if end is None else d[d.index < end]
    return out


def resample(d, tf):
    """Only complete bars; index = bar OPEN time."""
    if tf == "1h":
        return d
    g = d.resample({"4h": "4h", "1d": "1D"}[tf])
    out = g.agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return out[g.close.count() == {"4h": 4, "1d": 24}[tf]]


def atr(d, n=14):
    prev = d.close.shift()
    tr = pd.concat([d.high - d.low, (d.high - prev).abs(), (d.low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def daily_context(raw):
    """Per coin, facts known once a day has finished (stamped at the NEXT midnight)."""
    day = {s: resample(d, "1d") for s, d in raw.items()}
    close = pd.DataFrame({s: d.close for s, d in day.items()})
    strength = (close.pct_change(7, fill_method=None) + close.pct_change(30, fill_method=None)) / 2
    r30 = close.pct_change(30, fill_method=None)
    rank = strength.rank(axis=1, ascending=False)
    count = strength.count(axis=1)
    out = {}
    for s in raw:
        c = day[s].close
        s50, s100 = c.rolling(50).mean(), c.rolling(100).mean()
        t = pd.DataFrame({"structure": (c > s50) & (s50 > s50.shift(10)), "above100": c > s100})
        t["rank"] = rank[s]
        t["leader"] = (rank[s] <= 4) & (r30[s] >= r30["BTC"])
        t["top_half"] = rank[s] <= count / 2
        t["was_weak"] = (rank[s] > count / 2).rolling(14).max() == 1
        t.index = t.index + pd.Timedelta(days=1)
        out[s] = t
    return out


def candidate(name, d, ctx):
    """Returns (entry mask, stop, target, exit mask, trail multiple, max bars)."""
    a, c, h, lo, v = atr(d), d.close, d.high, d.low, d.volume
    va = v.rolling(20).mean().shift()
    none = pd.Series(np.nan, index=d.index)
    never = pd.Series(False, index=d.index)
    step = d.index.to_series().diff().median()
    day = ctx.reindex(d.index + step, method="ffill")          # as known when this bar CLOSES
    day.index = d.index
    flag = lambda col: day[col].fillna(False).astype(bool)
    trig = c > h.shift()
    if name == "tsmom":
        e = (c > c.rolling(100).mean()) & (c.pct_change(30) > 0) & (c.pct_change(90) > 0)
        return e, c - 3 * a, none, c.pct_change(30) < 0, 3, 10 ** 9
    if name == "vol_trend":
        z = c.pct_change(30) / (c.pct_change().rolling(30).std() * np.sqrt(30))
        ap = a / c
        e = (z > 1) & (c > c.rolling(100).mean()) & (ap < ap.rolling(180, min_periods=90).quantile(0.8))
        return e, c - 2.5 * a, none, never, 3, 10 ** 9
    if name in ("breakout", "vol_breakout"):
        e = c > h.rolling(55).max().shift()
        if name == "vol_breakout":
            e = e & (v > 2 * va) & (c >= h - (h - lo) / 3)
        return e, c - 2 * a, none, never, 3, 120
    if name == "squeeze":
        m, sd = c.rolling(20).mean(), c.rolling(20).std()
        width = 4 * sd / m
        tight = (width <= width.rolling(180).quantile(0.2)).rolling(5).max().shift() == 1
        e = tight & (c > m + 2 * sd) & (c > h.rolling(20).max().shift()) & (v > 1.5 * va)
        return e, c - 2 * a, none, never, 3, 120
    if name == "htf_pullback":
        depth = (h.rolling(20).max() - lo.rolling(5).min()) / a
        e = flag("structure") & depth.between(1.5, 4) & (v.rolling(5).mean().shift() < va) & trig
        stop = lo.rolling(10).min() - 0.25 * a
        return e, stop, ("R", 2.5), never, 0, 60
    if name == "retest":
        prior = h.rolling(55).max().shift()
        level = pd.Series(np.nan, index=d.index)
        for k in range(18, 2, -1):                             # most recent breakout wins
            level = level.mask((c > prior).shift(k, fill_value=False), prior.shift(k))
        held = c.rolling(3).min() >= level - 0.5 * a
        e = level.notna() & (lo.rolling(3).min() <= level + 0.5 * a) & held & (c > level) & trig
        return e, level - a, ("R", 2.5), never, 0, 60
    if name == "reclaim":
        support = lo.shift(6).rolling(55).min()
        low3 = lo.rolling(3).min()
        e = (low3 < support - 0.25 * a) & (c > support) & trig & (v > va)
        return e, low3 - 0.25 * a, ("R", 2.0), never, 0, 42
    if name == "meanrev":
        m, sd = c.rolling(20).mean(), c.rolling(20).std()
        stretched = (c < m - 2 * sd).rolling(3).max() == 1
        stop = lo.rolling(5).min() - 0.5 * a
        e = flag("above100") & stretched & trig & (m - c >= c - stop)
        return e, stop, m, never, 0, 30
    if name == "mlr":
        top = h.rolling(30).max()
        depth = (top - lo) / a
        recent = depth.between(1.5, 4).rolling(10).max() == 1
        low10 = lo.rolling(10).min()
        e = (flag("leader") & flag("structure") & recent & (((top - low10) / a) <= 4) & (v.rolling(5).mean().shift() < va)
             & (c > h.rolling(3).max().shift()) & (v > va))
        return e, low10 - 0.25 * a, ("R", 2.5), never, 0, 60
    if name == "leader_only":
        return flag("leader") & flag("structure"), c - 2 * a, ("R", 2.5), never, 0, 60
    if name == "rs_recovery":
        return (day["rank"] <= 4) & flag("was_weak") & flag("structure"), c - 2 * a, ("R", 2.5), never, 0, 60
    raise ValueError(name)


def net_r(entry, stop, exit_):
    risk = entry * (1 + FEE) - stop * (1 - FEE)
    return (exit_ * (1 - FEE) - entry * (1 + FEE)) / risk


def walk(sym, d, rules, blind=False):
    """One position at a time (blind=True: every bar, same exits)."""
    entry_mask, stop_s, target, exit_s, trail, hold = rules
    a = atr(d).to_numpy()
    o, h, lo, c = (d[x].to_numpy() for x in ("open", "high", "low", "close"))
    stops, mask, leave = stop_s.to_numpy(), entry_mask.to_numpy(), exit_s.to_numpy()
    tgt = None if isinstance(target, tuple) else target.to_numpy()
    rr = target[1] if isinstance(target, tuple) else None
    times, out, free = d.index, [], 0
    n = len(d)
    for i in range(200, n - 1):
        if (not blind and (i < free or not mask[i])) or not np.isfinite(a[i]):
            continue
        nxt, stop = o[i + 1], stops[i]
        if blind and not (np.isfinite(stop) and stop < c[i]):          # structural stop undefined here: use 2 ATR
            stop = c[i] - 2 * a[i]
        if not np.isfinite(stop) or stop >= c[i]:
            continue
        stop += nxt - c[i]                                              # levels move with the entry price, as live
        entry = nxt * (1 + SLIP)
        if stop <= 0 or stop >= nxt:
            continue
        if rr:
            goal = nxt + rr * (nxt - stop)
        elif np.isfinite(tgt[i]) and tgt[i] > c[i]:
            goal = tgt[i] + nxt - c[i]
        else:
            goal = np.inf if not blind or trail else nxt + 2 * (nxt - stop)
        first, level, peak, fill, j = stop, stop, c[i], None, i
        for j in range(i + 1, n):
            if o[j] <= level:
                fill = o[j]
            elif o[j] >= goal:
                fill = goal
            elif lo[j] <= level:
                fill = level
            elif h[j] >= goal:
                fill = goal
            elif j - i >= hold:
                fill = c[j]
            elif leave[j] and j + 1 < n:
                j, fill = j + 1, o[j + 1]
            if fill is not None:
                break
            peak = max(peak, c[j])
            if trail:
                level = max(level, peak - trail * a[j])                 # applies from the next bar
        if fill is None:
            j, fill = n - 1, c[n - 1]
        fill *= 1 - SLIP
        out.append((sym, times[i + 1], times[j], entry, first, fill, net_r(entry, first, fill), j - i))
        free = j
    return pd.DataFrame(out, columns=["symbol", "entry_time", "exit_time", "entry", "stop", "exit", "r", "bars"])


def run(raw, ctx, name, tf):
    trades, blind = [], []
    for s, d in raw.items():
        b = resample(d, tf)
        if len(b) < 260:
            continue
        rules = candidate(name, b, ctx[s])
        trades.append(walk(s, b, rules))
        blind.append(walk(s, b, rules, blind=True))
    return pd.concat(trades).sort_values("entry_time"), pd.concat(blind)


def part(t, lo, hi):
    return t[(t.entry_time >= lo) & (t.entry_time < hi)]


def stats(t):
    if len(t) == 0:
        return dict(n=0, exp=np.nan, pf=np.nan, win=np.nan)
    gain, loss = t.r[t.r > 0].sum(), -t.r[t.r <= 0].sum()
    return dict(n=len(t), exp=t.r.mean(), pf=gain / loss if loss else np.inf, win=(t.r > 0).mean() * 100,
                avg_win=t.r[t.r > 0].mean(), avg_loss=t.r[t.r <= 0].mean(), bars=t.bars.median(),
                cost_r=(2 * (FEE + SLIP) * t.entry / (t.entry - t.stop)).mean())


def week_ci(t, level=0.95):
    g = t.groupby(t.entry_time.dt.strftime("%G%V")).r.agg(["sum", "count"]).to_numpy()
    i = np.random.default_rng(1).integers(0, len(g), (5000, len(g)))
    m = g[i, 0].sum(1) / g[i, 1].sum(1)
    return np.percentile(m, [(1 - level) / 2 * 100, (1 + level) / 2 * 100])


def portfolio(trades, raw, start=None, end=None):
    """The account under live sizing and limits (no drawdown stop), marked daily."""
    risk = load_settings(env={"TELEGRAM_BOT_TOKEN": "x"}).risk
    px = pd.DataFrame({s: resample(d, "1d").close for s, d in raw.items()}).ffill()
    cash, held, closed, curve, used = 10000.0, {}, [], [], []
    todo = trades.sort_values("entry_time").to_dict("records")
    days = px.loc[start or trades.entry_time.min().normalize():end or trades.exit_time.max()].index
    k = 0

    def settle(until):
        nonlocal cash
        for s, p in sorted(list(held.items()), key=lambda kv: kv[1]["exit_time"]):
            if p["exit_time"] <= until:
                cash += p["qty"] * p["exit"] * (1 - FEE)
                closed.append((p["exit_time"], p["qty"] * (p["exit"] * (1 - FEE) - p["entry"] * (1 + FEE))))
                del held[s]

    for day in days:
        while k < len(todo) and todo[k]["entry_time"] < day + pd.Timedelta(days=1):
            t = todo[k]
            k += 1
            now = t["entry_time"]
            settle(now)
            eq = cash + sum(p["qty"] * p["entry"] for p in held.values())
            qty = position_size(eq, t["entry"], t["stop"], risk.risk_per_trade_pct, fee_rate=FEE)
            qty, _ = cap_size(risk, eq, cash, sum(p["qty"] * p["entry"] for p in held.values()), t["entry"], qty)
            if qty * t["entry"] < 5:
                continue
            today = sum(x for when, x in closed[-200:] if when >= now.normalize())
            week = sum(x for when, x in closed[-800:] if when >= now - pd.Timedelta(days=7))
            recent = [(x, (now - when).total_seconds() / 3600) for when, x in closed[::-1][:risk.max_consecutive_losses]]
            ok, _ = check_limits(risk, eq, list(held), t["symbol"],
                                 sum(p["qty"] * max(p["entry"] - p["stop"], 0) for p in held.values()),
                                 qty * (t["entry"] - t["stop"]), today, week, recent)
            if ok:
                cash -= qty * t["entry"] * (1 + FEE)
                held[t["symbol"]] = dict(t, qty=qty)
        settle(day + pd.Timedelta(hours=23, minutes=59))
        value = sum(p["qty"] * px.at[day, s] for s, p in held.items())
        curve.append(cash + value)
        used.append(value / (cash + value))
    eq = pd.Series(curve, index=days)
    return dict(ret=(eq.iloc[-1] / 10000 - 1) * 100, dd=((eq.cummax() - eq) / eq.cummax()).max() * 100,
                trades=len(closed), use=100 * float(np.mean(used)), curve=eq)


def rotation(raw, end):
    px = pd.DataFrame({s: resample(d, "1d").close for s, d in raw.items()})
    op = pd.DataFrame({s: resample(d, "1d").open for s, d in raw.items()})
    ret = px.pct_change(fill_method=None)
    score = ((px.pct_change(30, fill_method=None) + px.pct_change(90, fill_method=None)) / 2) / ret.rolling(30).std()
    ok = px.BTC > px.BTC.rolling(100).mean()
    move = op.shift(-1) / op - 1                                   # open to next open
    w = pd.DataFrame(0.0, index=px.index, columns=px.columns)
    cur = pd.Series(0.0, index=px.columns)
    for i, day in enumerate(px.index):
        if day.weekday() == 0 and i > 0:                           # Monday open, decided on Sunday's close
            prev = px.index[i - 1]
            s = score.loc[prev].dropna()
            pick = s[s > 0].nlargest(3).index if ok.loc[prev] else []
            cur = pd.Series(0.0, index=px.columns)
            cur[pick] = 0.8 / 3
        w.loc[day] = cur
    turn = w.diff().abs().sum(axis=1)
    strat = (w * move).sum(axis=1) - turn * (FEE + SLIP)
    equal = move.mean(axis=1) * 0.8
    return pd.DataFrame({"rotation": strat, "equal_weight": equal, "btc": move.BTC * 0.8, "turnover": turn})[:end].iloc[100:]


def perf(r):
    eq = (1 + r.fillna(0)).cumprod()
    return dict(ret=(eq.iloc[-1] - 1) * 100, dd=((eq.cummax() - eq) / eq.cummax()).max() * 100,
                sharpe=r.mean() / r.std() * np.sqrt(365) if r.std() else 0)


LIST = [("tsmom", "1h"), ("tsmom", "4h"), ("tsmom", "1d"), ("vol_trend", "1d"), ("htf_pullback", "4h"), ("squeeze", "4h"),
        ("breakout", "1h"), ("breakout", "4h"), ("breakout", "1d"), ("vol_breakout", "4h"), ("retest", "4h"),
        ("reclaim", "4h"), ("meanrev", "4h"), ("mlr", "4h"), ("leader_only", "4h"), ("rs_recovery", "4h")]


def main(folder):
    raw = load(folder, VAL_END)                                    # the holdout is not even loaded
    ctx = daily_context(raw)
    start = pd.Timestamp("2021-01-01")
    rows = []
    for name, tf in LIST:
        t, b = run(raw, ctx, name, tf)
        tr, va = stats(part(t, start, TRAIN_END)), stats(part(t, TRAIN_END, VAL_END))
        bl = stats(part(b, TRAIN_END, VAL_END))
        need = 50 if tf == "1d" else 100
        ok = bool(tr["n"] and tr["exp"] > 0 and va["n"] >= need and va["exp"] >= 0.10 and va["pf"] >= 1.15
                  and va["exp"] - bl["exp"] >= 0.10)
        pt = portfolio(part(t, start, VAL_END), raw)
        va_t = part(t, TRAIN_END, VAL_END)
        ci = week_ci(va_t)
        coins = va_t.groupby("symbol").r.agg(["mean", "count"])
        coins = coins[coins["count"] >= 5]
        rows.append(dict(name=name, tf=tf, tr_n=tr["n"], tr_exp=tr["exp"], va_n=va["n"], va_exp=va["exp"], va_lo=ci[0], va_hi=ci[1],
                         va_pf=va["pf"], va_win=va["win"], blind=bl["exp"], cost=va["cost_r"], bars=va["bars"],
                         coins_pos="%d/%d" % ((coins["mean"] > 0).sum(), len(coins)), port_ret=pt["ret"], port_dd=pt["dd"],
                         use=pt["use"], advance=ok))
        t.to_csv(os.path.join(folder, "trades_%s_%s.csv" % (name, tf)), index=False)
    res = pd.DataFrame(rows)
    res.to_csv(os.path.join(folder, "results_train_validation.csv"), index=False)
    print(res.round(3).to_string(index=False))
    r = rotation(raw, VAL_END - pd.Timedelta(days=1))
    for label, a, z in (("train", start, TRAIN_END), ("valid", TRAIN_END, VAL_END)):
        x = r[(r.index >= a) & (r.index < z)]
        for col in ("rotation", "equal_weight", "btc"):
            print(label, col, {k: round(float(v), 2) for k, v in perf(x[col]).items()}, x.index[0].date())
    print("rotation weekly turnover", round(r.turnover.sum() / (len(r) / 7), 2))


if __name__ == "__main__":
    main(sys.argv[1])
