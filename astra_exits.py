"""Stage 7: exit methods as pure calculations (rules in STAGE7_PREREGISTRATION.md). Places no orders.
The same code is used for the historical study and for the shadow record on open demo positions."""
import astra_backtest as bt

METHODS = ("fixed", "break_even", "trail", "partial", "momentum", "reversal", "time", "combined")


def indicators(bars):
    """ATR, EMA20 and RSI14 for every bar, each using that bar and earlier ones only."""
    atr, ema, rsi = [], [], []
    a = e = up = down = None
    for i, b in enumerate(bars):
        pc = bars[i - 1]["close"] if i else b["close"]
        tr = max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc))
        move = b["close"] - pc
        a = tr if a is None else a + (tr - a) / 14
        e = b["close"] if e is None else e + (b["close"] - e) * 2 / 21
        up = max(move, 0) if up is None else up + (max(move, 0) - up) / 14
        down = max(-move, 0) if down is None else down + (max(-move, 0) - down) / 14
        atr.append(a)
        ema.append(e)
        rsi.append(100 - 100 / (1 + up / down) if down else 100.0 if up else 50.0)
    return atr, ema, rsi


def simulate(bars, ind, start, entry, stop, target, method, max_bars=300, trail=0.0, leave=None):
    """Follow one long position. `start` is the first bar held; `entry` includes slippage. Returns a dict with status
    'open' or 'closed', the stop now in force, the net result in R, and whether half was already sold."""
    atr, ema, rsi = ind
    unit = entry - stop
    goal = target if target else float("inf")
    own_trail = trail
    if method == "trail":
        trail = 2.0 if own_trail else 3.0
        goal = float("inf")
    breakeven = entry * (1 + bt.FEE) / (1 - bt.FEE) * (1 + bt.SLIP)
    half_at = entry + unit if method in ("partial", "combined") else None
    level, peak = stop, entry
    reached, half, pending, weak = 0.0, None, None, 0

    def result(price, size):
        return size * bt.trade_r(entry, stop, price)

    def done(j, price, reason):
        r = result(price, 1.0) if half is None else half + result(price, 0.5)
        return {"status": "closed", "index": j, "price": price, "reason": reason, "r": r, "stop": level, "half": half is not None}

    for j in range(start, len(bars)):
        b, held = bars[j], j - start + 1
        if pending:
            return done(j, b["open"] * (1 - bt.SLIP), pending)
        if b["open"] <= level:
            return done(j, b["open"] * (1 - bt.SLIP), "gap stop")
        if b["open"] >= goal:
            return done(j, goal * (1 - bt.SLIP), "target")
        if b["low"] <= level:
            return done(j, level * (1 - bt.SLIP), "stop")
        if half_at and half is None and b["high"] >= half_at:
            half = result(max(half_at, b["open"]) * (1 - bt.SLIP), 0.5)
        if b["high"] >= goal:
            return done(j, goal * (1 - bt.SLIP), "target")
        if held >= max_bars:
            return done(j, b["close"] * (1 - bt.SLIP), "time limit")
        reached = max(reached, (b["high"] - entry) / unit)
        peak = max(peak, b["close"])
        # decisions at the close, acting from the next bar; a stop only ever moves up
        if method in ("break_even", "combined") and reached >= 1 and breakeven < b["close"]:
            level = max(level, breakeven)
        if trail:
            level = max(level, peak - trail * atr[j])
        weak = weak + 1 if b["close"] < ema[j] and rsi[j] < 45 else 0
        if leave is not None and leave[j]:
            pending = "strategy signal"
        elif method == "momentum" and weak >= 2:
            pending = "momentum"
        elif method in ("reversal", "combined") and j >= 10 and b["close"] < min(x["low"] for x in bars[j - 10:j]):
            pending = "reversal"
        elif method == "time" and held >= 24 and reached < 0.5:
            pending = "no progress"
    last = bars[-1]["close"] * (1 - bt.SLIP)
    r = result(last, 1.0) if half is None else half + result(last, 0.5)
    return {"status": "open", "index": len(bars) - 1, "price": last, "reason": pending or "", "r": r, "stop": level,
            "half": half is not None}
