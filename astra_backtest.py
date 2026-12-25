"""Layer 13b: replays Astra's strategies over history, bar by bar, with closed candles only, real fees and slippage.
Every trade is measured in R (multiples of the planned loss at the stop, fees included), so results do not depend on account size."""
import math
from bisect import bisect_right

H = 3_600_000
FEE = 0.001            # per side, as on Bybit spot
SLIP = 0.0004          # per side: Astra's measured average slippage on the demo account is about 0.04%


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def aggregate_4h(bars):
    """Complete UTC-aligned 4-hour candles built from hourly ones."""
    groups = {}
    for b in bars:
        groups.setdefault(b["time"] - b["time"] % (4 * H), []).append(b)
    out = []
    for t in sorted(groups):
        g = groups[t]
        if len(g) == 4:
            out.append({"time": t, "open": g[0]["open"], "high": max(x["high"] for x in g), "low": min(x["low"] for x in g),
                        "close": g[-1]["close"], "volume": sum(x["volume"] for x in g)})
    return out


def atr_series(bars, period=14):
    trs = []
    for i, b in enumerate(bars):
        pc = bars[i - 1]["close"] if i else b["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    out, prev = [None] * len(bars), None
    for i, tr in enumerate(trs):
        if i == period - 1:
            prev = sum(trs[:period]) / period
            out[i] = prev
        elif i >= period:
            prev = (prev * (period - 1) + tr) / period
            out[i] = prev
    return out


def trade_r(entry_fill, stop, exit_fill, fee=FEE):
    """Net result in R: price move minus fees on both sides, divided by the planned loss at the stop (fees included)."""
    risk = (entry_fill - stop) + fee * (entry_fill + stop)
    if risk <= 0:
        return None
    return ((exit_fill - entry_fill) - fee * (entry_fill + exit_fill)) / risk


def _exit(bar, stop, target, slip):
    """(reason, fill) if this bar ends a long position, else (None, None). A gap through the stop fills at the open, not at
    the stop. When one bar touches both levels, the stop is assumed to have come first."""
    if bar["open"] <= stop:
        return "stop", bar["open"] * (1 - slip)
    if bar["open"] >= target:
        return "target", target * (1 - slip)              # a gap upwards is deliberately not credited
    if bar["low"] <= stop:
        return "stop", stop * (1 - slip)
    if bar["high"] >= target:
        return "target", target * (1 - slip)
    return None, None


def run_symbol(symbol, bars, strategy_fn, cfg, regime_fn=None, warmup=260, fee=FEE, slip=SLIP, max_hold=300):
    """One strategy on one coin, one position at a time. A signal on a closed bar is bought at the NEXT bar's open, with stop
    and target moved by the same price difference (as the live bot does). Returns (trades, closed_by_end_of_data)."""
    all4 = aggregate_4h(bars)
    ends4 = [b["time"] + 4 * H for b in all4]
    trades, pos, forced = [], None, False

    def close(i, reason, fill):
        r = trade_r(pos["fill"], pos["stop"], fill, fee)
        if r is not None:
            trades.append({"symbol": symbol, "strategy": pos["strategy"], "entry_time": pos["time"], "exit_time": bars[i]["time"],
                           "entry": pos["fill"], "stop": pos["stop"], "target": pos["target"], "exit": fill, "reason": reason,
                           "r": r, "bars": i - pos["i"], "score": pos["score"], "regime": pos["regime"]})

    for i in range(warmup, len(bars)):
        bar = bars[i]
        if pos is not None and i > pos["i"]:                          # pos["i"] is the signal bar; entry is the bar after it
            reason, fill = _exit(bar, pos["stop"], pos["target"], slip)
            if not reason and i - pos["i"] >= max_hold:
                reason, fill = "time", bar["close"] * (1 - slip)
            if reason:
                close(i, reason, fill)
                pos = None
        if pos is None and i < len(bars) - 1 and bars[i + 1]["time"] - bar["time"] == H:      # never enter across a data gap
            c1 = bars[max(0, i - 249):i + 1]
            k = bisect_right(ends4, bar["time"] + H)
            c4 = all4[max(0, k - 250):k]
            sig = strategy_fn(symbol, c1, c4, cfg)
            if sig.accepted:
                nxt = bars[i + 1]["open"]
                shift = nxt - sig.entry
                stop, target, fill = sig.stop_loss + shift, sig.take_profit + shift, nxt * (1 + slip)
                if stop > 0 and fill > stop and trade_r(fill, stop, target, fee) is not None:
                    regime = regime_fn(c1, c4) if regime_fn else ""
                    pos = {"i": i, "time": bars[i + 1]["time"], "fill": fill, "stop": stop, "target": target,
                           "strategy": sig.strategy, "score": sig.score, "regime": regime}
    if pos is not None:                                               # still open: valued at the last close, not dropped
        close(len(bars) - 1, "end", bars[-1]["close"] * (1 - slip))
        forced = True
    return trades, forced


def baseline(symbol, bars, warmup=260, horizon=300, rr=2.0, fee=FEE, slip=SLIP, allowed=None):
    """A blind entry on EVERY bar (every bar `allowed` accepts) with a 1.5xATR stop and a 2R target, using the same entry,
    exit, gap and holding rules as the strategies. This is the yardstick they must beat."""
    atr = atr_series(bars)
    out = []
    for i in range(warmup, len(bars) - 1):
        if not atr[i] or bars[i + 1]["time"] - bars[i]["time"] != H or (allowed and not allowed(bars[i]["time"])):
            continue
        nxt = bars[i + 1]["open"]
        entry, risk = nxt * (1 + slip), 1.5 * atr[i]
        stop, target = nxt - risk, nxt + rr * risk
        if stop <= 0:
            continue
        last = min(i + horizon, len(bars) - 1)
        for j in range(i + 1, last + 1):
            reason, fill = _exit(bars[j], stop, target, slip)
            if reason:
                break
        else:
            j, fill = last, bars[last]["close"] * (1 - slip)
        res = trade_r(entry, stop, fill, fee)
        if res is not None:
            out.append({"symbol": symbol, "exit_time": bars[j]["time"], "r": res})
    return out


def summarize(trades):
    n = len(trades)
    if n == 0:
        return {"n": 0}
    rs = [t["r"] for t in trades]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    cum = peak = dd = 0.0
    for t in sorted(trades, key=lambda x: x["exit_time"]):
        cum += t["r"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    mean = sum(rs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in rs) / (n - 1)) if n > 1 else 0.0
    lo, hi = wilson(len(wins), n)
    return {"n": n, "wins": len(wins), "win_rate": len(wins) / n * 100, "win_ci": (lo * 100, hi * 100),
            "avg_win": sum(wins) / len(wins) if wins else 0.0, "avg_loss": sum(losses) / len(losses) if losses else 0.0,
            "expectancy": mean, "se": sd / math.sqrt(n) if n > 1 else 0.0, "total_r": sum(rs), "max_dd_r": dd,
            "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None}


def folds(trades, t0, t1, parts=4):
    """Expectancy in each equal slice of the period: is any result stable, or did one lucky stretch carry it?"""
    out = []
    span = (t1 - t0) / parts
    for k in range(parts):
        a, b = t0 + span * k, t0 + span * (k + 1)
        sel = [t["r"] for t in trades if a <= t["exit_time"] < b or (k == parts - 1 and t["exit_time"] == t1)]
        out.append((len(sel), sum(sel) / len(sel) if sel else None))
    return out


def verdict(s, fold_list):
    if s["n"] < 30:
        return "too few trades to judge"
    positive = sum(1 for n, e in fold_list if e is not None and e > 0)
    if s["expectancy"] <= 0:
        return "no edge in this period"
    if positive < 3:
        return "positive overall but unstable across the period"
    if s["expectancy"] - 1.96 * s["se"] <= 0:
        return "promising, but not yet statistically distinguishable from zero"
    return "promising - needs confirmation on data it has never seen"
