"""Stage 6: deterministic market regime classification (specification: docs/REGIMES.md). No orders, no network."""
import math
from bisect import bisect_left, bisect_right, insort

VERSION = "r1"
TF_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
PARAMS = {"adx_trend": 20.0, "adx_strong": 25.0, "slope_bars": 10, "confirm": 2, "vol_window": 180, "vol_low": 0.2,
          "vol_high": 0.8, "expand": 1.25, "contract": 0.8, "breadth_high": 0.7, "breadth_low": 0.3, "min_coins": 6}
MIN_BARS = 110


def _sma(values, n):
    out, total = [None] * len(values), 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def _atr_adx(bars, n=14):
    atr, adx, tr_s, up_s, dn_s, dx_s, a = [], [], 0.0, 0.0, 0.0, None, 1.0 / n
    for i, b in enumerate(bars):
        p = bars[i - 1] if i else b
        tr = max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"]))
        up, down = b["high"] - p["high"], p["low"] - b["low"]
        up, down = (up if up > down and up > 0 else 0.0), (down if down > up and down > 0 else 0.0)
        tr_s = tr if not i else tr_s + a * (tr - tr_s)
        up_s, dn_s = up_s + a * (up - up_s), dn_s + a * (down - dn_s)
        pdi, mdi = (100 * up_s / tr_s, 100 * dn_s / tr_s) if tr_s else (0.0, 0.0)
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0
        dx_s = dx if dx_s is None else dx_s + a * (dx - dx_s)
        atr.append(tr_s)
        adx.append(dx_s)
    return atr, adx


def _raw_trend(close, s50, s100, slope, adx, p):
    if adx < p["adx_trend"]:
        return "sideways"
    if close > s50 and slope > 0:
        return "strong_up" if s50 > s100 and adx >= p["adx_strong"] else "weak_up"
    if close < s50 and slope < 0:
        return "strong_down" if s50 < s100 and adx >= p["adx_strong"] else "weak_down"
    return "sideways"


def classify(bars, tf, params=None):
    """One record per completed bar (None while there is too little history). A record never depends on later bars."""
    p = dict(PARAMS, **(params or {}))
    closes = [b["close"] for b in bars]
    s50, s100 = _sma(closes, 50), _sma(closes, 100)
    atr, adx = _atr_adx(bars)
    ratio = [atr[i] / closes[i] for i in range(len(bars))]
    step = TF_MS[tf]
    out, window, label, waiting, streak, last_gap = [], [], None, None, 0, -10 ** 9
    for i, b in enumerate(bars):
        if i and b["time"] - bars[i - 1]["time"] != step:
            last_gap = i
        insort(window, ratio[i])
        if len(window) > p["vol_window"]:
            del window[bisect_left(window, ratio[i - p["vol_window"]])]
        if i < MIN_BARS - 1:
            out.append(None)
            continue
        slope = s50[i] - s50[i - p["slope_bars"]]
        raw = _raw_trend(closes[i], s50[i], s100[i], slope, adx[i], p)
        if label is None or raw == label:
            label, waiting, streak = raw, None, 0
        else:
            streak = streak + 1 if raw == waiting else 1
            waiting = raw
            if streak >= p["confirm"]:
                label, waiting, streak = raw, None, 0
        rank = bisect_right(window, ratio[i]) / len(window)
        change = ratio[i] / ratio[i - 10] if ratio[i - 10] else 1.0
        level = "compression" if rank <= p["vol_low"] else "high" if rank >= p["vol_high"] else "normal"
        direction = "expanding" if change >= p["expand"] else "contracting" if change <= p["contract"] else "stable"
        true_range = max(b["high"] - b["low"], abs(b["high"] - closes[i - 1]), abs(b["low"] - closes[i - 1]))
        width = 0.0
        recent = closes[i - 19:i + 1]
        mean = sum(recent) / 20
        width = 4 * math.sqrt(sum((x - mean) ** 2 for x in recent) / 19) / mean
        out.append({
            "time": b["time"], "trend": label, "raw_trend": raw, "vol": level, "vol_direction": direction,
            "shock": true_range > 3 * atr[i - 1], "data_ok": i - last_gap >= 100,
            "features": {"close": closes[i], "sma50": s50[i], "sma100": s100[i], "adx": round(adx[i], 1),
                         "atr_pct": round(100 * ratio[i], 3), "atr_rank": round(rank, 2), "bb_width": round(width, 4),
                         "momentum_30": round(closes[i] / closes[i - 30] - 1, 4),
                         "volume_ratio": round(b["volume"] / (sum(x["volume"] for x in bars[i - 20:i]) / 20 or 1), 2)}})
    return out


def explain(r):
    if not r:
        return "not enough history"
    f = r["features"]
    return ("%s: close %.6g vs SMA50 %.6g and SMA100 %.6g, ADX %.0f%s. Volatility %s and %s (ATR %.2f%%, rank %.0f%%).%s%s" % (
        r["trend"], f["close"], f["sma50"], f["sma100"], f["adx"],
        "" if r["raw_trend"] == r["trend"] else " (this bar reads %s, awaiting confirmation)" % r["raw_trend"],
        r["vol"], r["vol_direction"], f["atr_pct"], 100 * f["atr_rank"],
        " SHOCK bar." if r["shock"] else "", "" if r["data_ok"] else " Data gap nearby."))


def market(daily, params=None):
    """daily = {coin: (bars, records)} with daily bars; returns {day open time: market record}. Needs 'BTC/USDT'."""
    p = dict(PARAMS, **(params or {}))
    days = {}
    for sym, (bars, recs) in daily.items():
        for i, r in enumerate(recs):
            if r:
                days.setdefault(r["time"], {})[sym] = (r, bars[i]["close"] / bars[i - 30]["close"] - 1)
    out, history, previous, changed_at, was_above = {}, [], None, None, None
    for t in sorted(days):
        coins = days[t]
        btc = coins.get("BTC/USDT")
        if btc is None or len(coins) < p["min_coins"]:
            continue
        breadth = sum(r["features"]["close"] > r["features"]["sma50"] for r, _ in coins.values()) / len(coins)
        alts = sorted(m for s, (_, m) in coins.items() if s != "BTC/USDT")
        alt_median = alts[len(alts) // 2] if alts else 0.0
        up = btc[0]["trend"].endswith("_up")
        if breadth <= p["breadth_low"] and not up:
            label = "broad_weakness"
        elif breadth >= p["breadth_high"] and alt_median > btc[1]:
            label = "alt_strength"
        elif breadth >= p["breadth_high"] and up:
            label = "broad_strength"
        elif up and breadth < 0.5:
            label = "btc_led"
        elif not up and breadth >= 0.5:
            label = "divergent"
        else:
            label = "mixed"
        if previous is not None and label != previous:
            changed_at = t
        above = btc[0]["features"]["close"] > btc[0]["features"]["sma50"]
        warnings = []
        if was_above and not above:
            warnings.append("btc_break")
        if history and max(history[-3:]) - breadth >= 0.3:
            warnings.append("breadth_drop")
        out[t] = {"time": t, "label": label, "from": previous if changed_at == t else None, "breadth": round(breadth, 2),
                  "coins": len(coins), "btc_trend": btc[0]["trend"], "btc_vol": btc[0]["vol"], "warnings": warnings,
                  "transition": changed_at is not None and t - changed_at < 3 * TF_MS["1d"]}
        history.append(breadth)
        previous, was_above = label, above
    return out


def latest_closed(records_by_time, sorted_times, tf, at_ms):
    """The newest record whose bar had closed by at_ms, or None."""
    i = bisect_right(sorted_times, at_ms - TF_MS[tf])
    return records_by_time[sorted_times[i - 1]] if i else None


def combined(four_hour, daily):
    if not four_hour or not daily:
        return "unknown"
    a, b = four_hour["trend"], daily["trend"]
    if a.endswith("_up") and b.endswith("_up"):
        return "bullish"
    if a.endswith("_down") and b.endswith("_down"):
        return "bearish"
    if (a.endswith("_up") and b.endswith("_down")) or (a.endswith("_down") and b.endswith("_up")):
        return "conflict"
    return "neutral"
