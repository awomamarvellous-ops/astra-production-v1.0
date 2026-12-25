"""Stage 4: portfolio backtest. One account, one clock, every coin together, under the live sizing and limit rules."""
from bisect import bisect_right

import astra_backtest as bt
from astra_risk import cap_size, check_limits, position_size, too_correlated

H = bt.H
DAY = 24 * H
MIN_ORDER = 5.0          # assumed smallest order in USDT; real minimums differ by coin


def signals(symbol, bars, strategies, cfg, regime_of, allowed=None, warmup=260):
    """The signal live Astra would act on at every closed bar (best score of the accepted ones), whether or not a
    position is open. Keyed by the OPEN TIME OF THE NEXT BAR, which is when it can be bought."""
    all4 = bt.aggregate_4h(bars)
    ends4 = [b["time"] + 4 * H for b in all4]
    out = {}
    for i in range(warmup, len(bars) - 1):
        bar, nxt = bars[i], bars[i + 1]
        if nxt["time"] - bar["time"] != H:
            continue
        c1 = bars[max(0, i - 249):i + 1]
        k = bisect_right(ends4, bar["time"] + H)
        c4 = all4[max(0, k - 250):k]
        if allowed is not None and regime_of(c1, c4) not in allowed:      # checked first: much faster
            continue
        found = [s for s in (fn(symbol, c1, c4, cfg) for fn in strategies.values()) if s.accepted]
        if found:
            s = max(found, key=lambda x: x.score)
            shift = nxt["open"] - s.entry
            out[nxt["time"]] = (s.stop_loss + shift, s.take_profit + shift, s.strategy)
    return out


def blind_signals(symbol, bars, regime_of=None, allowed=None, warmup=260):
    """The yardstick: a signal at every eligible bar with a 1.5xATR stop and a 2R target."""
    atr, all4 = bt.atr_series(bars), bt.aggregate_4h(bars)
    ends4 = [b["time"] + 4 * H for b in all4]
    out = {}
    for i in range(warmup, len(bars) - 1):
        nxt = bars[i + 1]
        if not atr[i] or nxt["time"] - bars[i]["time"] != H:
            continue
        if allowed is not None:
            k = bisect_right(ends4, bars[i]["time"] + H)
            if regime_of(bars[max(0, i - 249):i + 1], all4[max(0, k - 250):k]) not in allowed:
                continue
        risk = 1.5 * atr[i]
        out[nxt["time"]] = (nxt["open"] - risk, nxt["open"] + 2 * risk, "blind")
    return out


def simulate(bars_by_symbol, signals_by_symbol, risk, equity=10_000.0, halt=True, fee=bt.FEE, slip=bt.SLIP):
    """Order within each hour: gap exits at the open, then entries in watchlist order, then exits inside the bar.
    Exits are stop or target only, as live (no time limit). Positions left at the end are valued at the last close."""
    at = {s: {b["time"]: i for i, b in enumerate(bars)} for s, bars in bars_by_symbol.items()}
    clock = sorted({t for sig in signals_by_symbol.values() for t in sig} |
                   {b["time"] for bars in bars_by_symbol.values() for b in bars})
    start = equity
    cash, peak, max_dd, halted_at, max_open, exposure_sum = equity, equity, 0.0, None, 0, 0.0
    held, last_close, closed, refused = {}, {}, [], {}

    def refuse(reason):
        key = reason.split(" (")[0]
        key = "already holding the coin" if key.startswith("already holding ") and "positions" not in key else key
        refused[key] = refused.get(key, 0) + 1

    def sell(sym, t, price, reason):
        nonlocal cash
        p = held.pop(sym)
        fill = price * (1 - slip)
        cash += p["qty"] * fill * (1 - fee)
        pnl = p["qty"] * (fill * (1 - fee) - p["entry"] * (1 + fee))
        closed.append(dict(p, symbol=sym, exit=fill, exit_time=t, reason=reason, pnl=pnl,
                           r=bt.trade_r(p["entry"], p["stop"], fill, fee) or 0.0))

    def value():
        return cash + sum(p["qty"] * last_close[s] for s, p in held.items())

    def bar_of(sym, t):
        i = at[sym].get(t)
        return None if i is None else bars_by_symbol[sym][i]

    for t in clock:
        for sym in list(held):
            b = bar_of(sym, t)
            if b and (b["open"] <= held[sym]["stop"] or b["open"] >= held[sym]["target"]):
                reason, fill = bt._exit(b, held[sym]["stop"], held[sym]["target"], 0.0)
                sell(sym, t, fill, reason)
        for sym, sigs in signals_by_symbol.items():                    # dict order = watchlist order
            if t not in sigs or bar_of(sym, t) is None:
                continue
            if halted_at is not None:
                refuse("max drawdown stop")
                continue
            stop, target, name = sigs[t]
            price = bar_of(sym, t)["open"]
            for s in held:                                             # mark at this hour's open: the close is not known yet
                b = bar_of(s, t)
                if b:
                    last_close[s] = b["open"]
            eq = value()
            if stop <= 0 or stop >= price:
                refuse("stop not below price")
                continue
            qty = position_size(eq, price, stop, risk.risk_per_trade_pct, fee_rate=fee if risk.fee_aware_sizing else 0.0)
            exposure = sum(p["qty"] * p["entry"] for p in held.values())
            qty, why = cap_size(risk, eq, cash, exposure, price, qty)
            if qty <= 0:
                refuse("not enough cash or exposure room")
                continue
            if qty * price < MIN_ORDER:
                refuse("below minimum order size")
                continue
            day = t - t % DAY
            today = sum(c["pnl"] for c in closed[-200:] if c["exit_time"] >= day)
            week = sum(c["pnl"] for c in closed[-800:] if c["exit_time"] >= t - 7 * DAY)
            recent = [(c["pnl"], (t - c["exit_time"]) / H) for c in closed[::-1][:risk.max_consecutive_losses]]
            open_r = sum(max(p["qty"] * (p["entry"] - p["stop"]), 0) for p in held.values())
            ok, why = check_limits(risk, eq, list(held), sym, open_r, qty * (price - stop), today, week, recent)
            if ok and risk.max_correlation > 0:
                def closes(s):
                    j = bisect_right([x["time"] for x in bars_by_symbol[s]], t - H)
                    return [x["close"] for x in bars_by_symbol[s][max(0, j - 169):j]]
                why = too_correlated(risk, closes(sym), [closes(s) for s in held])
                ok = not why
            if not ok:
                refuse(why)
                continue
            fill = price * (1 + slip)
            cash -= qty * fill * (1 + fee)
            held[sym] = {"qty": qty, "entry": fill, "stop": stop, "target": target, "strategy": name, "entry_time": t}
            last_close[sym] = price
        max_open = max(max_open, len(held))
        for sym in list(held):
            b = bar_of(sym, t)
            if b:
                reason, fill = bt._exit(b, held[sym]["stop"], held[sym]["target"], 0.0)
                if reason:
                    sell(sym, t, fill, reason)
        for sym in held:
            b = bar_of(sym, t)
            if b:
                last_close[sym] = b["close"]
        eq = value()
        exposure_sum += 0.0 if eq <= 0 else (eq - cash) / eq
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100 if peak else 0.0
        max_dd = max(max_dd, dd)
        if halt and halted_at is None and dd >= risk.max_drawdown_pct:
            halted_at = t
    for sym in list(held):
        sell(sym, clock[-1], last_close[sym], "end")
    final = cash
    wins = sum(c["pnl"] for c in closed if c["pnl"] > 0)
    losses = -sum(c["pnl"] for c in closed if c["pnl"] <= 0)
    return {"start": start, "final": final, "return_pct": (final / start - 1) * 100, "max_dd_pct": max_dd,
            "halted_at": halted_at, "trades": closed, "refused": refused, "max_open": max_open,
            "avg_exposure_pct": 100 * exposure_sum / len(clock) if clock else 0.0,
            "expectancy_r": sum(c["r"] for c in closed) / len(closed) if closed else 0.0,
            "profit_factor": wins / losses if losses else None}
