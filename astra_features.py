"""Layer 4e: market intelligence. Turns closed candles into a feature snapshot and a regime label.
Only closed candles are used, so nothing here can see the future."""
import math

import astra_indicators as ind


def percentile_rank(values, x):
    values = [v for v in values if v is not None]
    return 100.0 * sum(1 for v in values if v <= x) / len(values) if values else None


def _returns(closes):
    return [(closes[i] - closes[i - 1]) / closes[i - 1] for i in range(1, len(closes)) if closes[i - 1]]


def correlation(a, b):
    n = min(len(a), len(b))
    if n < 10:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    return cov / math.sqrt(va * vb) if va > 0 and vb > 0 else None


def volatility_label(pct):
    if pct is None:
        return "unknown"
    return "extreme" if pct > 95 else "high" if pct > 80 else "calm" if pct < 25 else "normal"


def regime_label(trend_4h, adx_4h):
    if adx_4h is None:
        return "unknown"
    if adx_4h < 20:
        return "range"
    return {"up": "uptrend", "down": "downtrend"}.get(trend_4h, "transition")


def compute_features(c1, c4, btc_closes=None, is_btc=False):
    """c1/c4: closed 1h/4h candles (oldest first). Returns a dict of numbers and labels."""
    if len(c1) < 60 or len(c4) < 60:
        return None
    closes1, closes4 = [c["close"] for c in c1], [c["close"] for c in c4]
    price = closes1[-1]
    e20, e50 = ind.ema(closes1, 20)[-1], ind.ema(closes1, 50)[-1]
    e20_4, e50_4 = ind.ema(closes4, 20)[-1], ind.ema(closes4, 50)[-1]
    atr_series = ind.atr(c1, 14)
    atr = atr_series[-1]
    atr_pct_hist = [a / c * 100 for a, c in zip(atr_series[-100:], closes1[-100:]) if a]
    atr_pct = atr / price * 100 if atr else None
    adx_1h, adx_4h = ind.adx(c1)[-1], ind.adx(c4)[-1]
    if None in (e20_4, e50_4):
        trend = "flat"
    elif closes4[-1] > e50_4 and e20_4 > e50_4:
        trend = "up"
    elif closes4[-1] < e50_4 and e20_4 < e50_4:
        trend = "down"
    else:
        trend = "flat"
    _, _, hist = ind.macd(closes1)
    vw = ind.vwap(c1, 24)
    avg_vol = sum(c["volume"] for c in c1[-21:-1]) / 20.0
    btc_corr = None if is_btc or not btc_closes else correlation(_returns(closes1[-49:]), _returns(btc_closes[-49:]))
    pct_rank = percentile_rank(atr_pct_hist, atr_pct) if atr_pct is not None else None
    return {
        "price": price, "atr": atr, "atr_pct": atr_pct, "atr_percentile": pct_rank,
        "volatility": volatility_label(pct_rank), "trend_4h": trend, "adx_1h": adx_1h, "adx_4h": adx_4h,
        "regime": regime_label(trend, adx_4h), "rsi_1h": ind.rsi(closes1, 14)[-1], "macd_hist": hist[-1],
        "ema20_dist": (price - e20) / price * 100 if e20 else None,
        "ema50_dist": (price - e50) / price * 100 if e50 else None,
        "vwap_dist": (price - vw) / price * 100 if vw else None,
        "volume_ratio": c1[-1]["volume"] / avg_vol if avg_vol > 0 else None,
        "btc_corr": btc_corr, "hour_utc": int((c1[-1]["time"] / 1000 // 3600) % 24),
    }
