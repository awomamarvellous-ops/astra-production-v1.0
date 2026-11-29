"""Layer 4c: four long-only spot strategies. Each returns a Signal (accepted or rejected, with reason)."""
from dataclasses import dataclass

import astra_indicators as ind

FEE_RATE = 0.001  # 0.1% per side


@dataclass
class Signal:
    symbol: str
    timeframe: str
    score: float
    entry: float
    stop_loss: float
    take_profit: float
    risk_reward: float
    regime: str
    reasoning: str
    accepted: bool
    reject_reason: str = ""
    strategy: str = "trend_momentum"


def _rej(name, sym, tf, price, reason, score=0.0, regime="unknown"):
    return Signal(sym, tf, score, price, 0.0, 0.0, 0.0, regime, "", False, reason, name)


def _finish(name, sym, tf, cfg, score, notes, entry, stop, regime):
    risk = entry - stop
    if risk <= 0:
        return _rej(name, sym, tf, entry, "invalid stop", score, regime)
    target = entry + cfg.min_risk_reward * risk
    if entry * FEE_RATE * 2 > 0.2 * (target - entry):
        return _rej(name, sym, tf, entry, "fees too large vs reward", score, regime)
    if score < cfg.minimum_score:
        return _rej(name, sym, tf, entry, "score %.0f below minimum %s" % (score, cfg.minimum_score), score, regime)
    return Signal(sym, tf, score, entry, stop, target, cfg.min_risk_reward, regime, "; ".join(notes), True, "", name)


def _prep(c1, c4):
    closes1 = [c["close"] for c in c1]
    closes4 = [c["close"] for c in c4]
    _, _, hist = ind.macd(closes1)
    return {
        "closes1": closes1, "closes4": closes4,
        "e20": ind.ema(closes1, 20), "e50": ind.ema(closes1, 50), "e200": ind.ema(closes1, 200),
        "e20_4": ind.ema(closes4, 20), "e50_4": ind.ema(closes4, 50), "e200_4": ind.ema(closes4, 200),
        "rsi": ind.rsi(closes1, 14), "rsi4": ind.rsi(closes4, 14),
        "hist": hist, "atr": ind.atr(c1, 14), "vw": ind.vwap(c1, 24),
    }


def _avg_volume(c1):
    return sum(c["volume"] for c in c1[-21:-1]) / 20.0


def trend_momentum(sym, c1, c4, cfg):
    name, tf = "trend_momentum", cfg.timeframe
    if len(c1) < 60 or len(c4) < 60:
        return _rej(name, sym, tf, c1[-1]["close"] if c1 else 0.0, "not enough candle history")
    p = _prep(c1, c4)
    last = c1[-1]
    entry, a = last["close"], p["atr"][-1]
    if None in (p["e20_4"][-1], p["e50_4"][-1], p["e20"][-1], p["e50"][-1], p["rsi"][-1],
                p["hist"][-1], p["hist"][-2], a):
        return _rej(name, sym, tf, entry, "indicators not ready")
    if not (p["closes4"][-1] > p["e50_4"][-1] and p["e20_4"][-1] > p["e50_4"][-1]):
        return _rej(name, sym, tf, entry, "4h trend is not up", regime="not uptrend")
    score, notes = 25.0, ["4h uptrend"]
    if p["e200_4"][-1] is not None and p["e50_4"][-1] > p["e200_4"][-1]:
        score += 5
        notes.append("4h EMA50 above EMA200")
    if p["e20"][-1] > p["e50"][-1] and entry > p["e50"][-1]:
        score += 15
        notes.append("1h trend up")
    if 50 <= p["rsi"][-1] <= 70:
        score += 15
        notes.append("RSI %.0f in healthy range" % p["rsi"][-1])
    if p["hist"][-1] > 0 and p["hist"][-1] > p["hist"][-2]:
        score += 15
        notes.append("MACD momentum rising")
    avg_vol = _avg_volume(c1)
    if avg_vol > 0 and last["volume"] > 1.2 * avg_vol:
        score += 10
        notes.append("volume above average")
    if p["vw"] is not None and entry > p["vw"]:
        score += 10
        notes.append("price above VWAP")
    if entry > max(c["high"] for c in c1[-21:-1]):
        score += 10
        notes.append("breakout above 20-candle high")
    elif last["low"] <= p["e20"][-1] + 0.25 * a and entry > p["e20"][-1]:
        score += 10
        notes.append("pullback bounce off EMA20")
    regime = "strong uptrend" if score >= 75 else "weak uptrend"
    return _finish(name, sym, tf, cfg, score, notes, entry, entry - 1.5 * a, regime)


def breakout(sym, c1, c4, cfg):
    name, tf = "breakout", cfg.timeframe
    if len(c1) < 60 or len(c4) < 60:
        return _rej(name, sym, tf, 0.0, "not enough candle history")
    p = _prep(c1, c4)
    last = c1[-1]
    entry, a = last["close"], p["atr"][-1]
    if a is None or p["rsi"][-1] is None or p["hist"][-1] is None:
        return _rej(name, sym, tf, entry, "indicators not ready")
    if entry <= max(c["high"] for c in c1[-41:-1]):
        return _rej(name, sym, tf, entry, "no breakout above 40-candle high")
    avg_vol = _avg_volume(c1)
    if avg_vol <= 0 or last["volume"] < 1.5 * avg_vol:
        return _rej(name, sym, tf, entry, "breakout without volume")
    score = 50.0
    notes = ["breakout above 40-candle high", "volume %.1fx average" % (last["volume"] / avg_vol)]
    if p["e20_4"][-1] is not None and p["closes4"][-1] > p["e20_4"][-1]:
        score += 15
        notes.append("4h price above EMA20")
    if 55 <= p["rsi"][-1] <= 75:
        score += 15
        notes.append("RSI %.0f has room" % p["rsi"][-1])
    if p["vw"] is not None and entry > p["vw"]:
        score += 10
        notes.append("above VWAP")
    if p["hist"][-1] > 0:
        score += 10
        notes.append("MACD positive")
    return _finish(name, sym, tf, cfg, score, notes, entry, entry - 1.5 * a, "breakout")


def pullback(sym, c1, c4, cfg):
    name, tf = "pullback", cfg.timeframe
    if len(c1) < 60 or len(c4) < 60:
        return _rej(name, sym, tf, 0.0, "not enough candle history")
    p = _prep(c1, c4)
    last = c1[-1]
    entry, a = last["close"], p["atr"][-1]
    e20, e50 = p["e20"][-1], p["e50"][-1]
    if None in (a, e20, e50, p["e50_4"][-1], p["rsi"][-1], p["hist"][-1], p["hist"][-2]):
        return _rej(name, sym, tf, entry, "indicators not ready")
    if p["closes4"][-1] <= p["e50_4"][-1]:
        return _rej(name, sym, tf, entry, "4h trend is not up")
    if e20 <= e50:
        return _rej(name, sym, tf, entry, "1h EMA20 not above EMA50")
    if not (last["low"] <= e20 + 0.3 * a and entry > e20):
        return _rej(name, sym, tf, entry, "no pullback to EMA20")
    ran = max((p["closes1"][i] - p["e20"][i]) for i in range(-10, -1) if p["e20"][i] is not None)
    if ran < a:
        return _rej(name, sym, tf, entry, "no prior run-up to pull back from")
    stop = min(min(c["low"] for c in c1[-5:]) - 0.2 * a, entry - 0.8 * a)
    if entry - stop > 3 * a:
        return _rej(name, sym, tf, entry, "stop too far away")
    score, notes = 45.0, ["pullback to 1h EMA20 in 4h uptrend"]
    if p["e200"][-1] is not None and e50 > p["e200"][-1]:
        score += 15
        notes.append("1h EMA50 above EMA200")
    if entry > last["open"]:
        score += 15
        notes.append("bullish rejection candle")
    if 40 <= p["rsi"][-1] <= 60:
        score += 15
        notes.append("RSI %.0f cooled off" % p["rsi"][-1])
    if p["hist"][-1] > p["hist"][-2]:
        score += 10
        notes.append("MACD turning up")
    return _finish(name, sym, tf, cfg, score, notes, entry, stop, "pullback in uptrend")


def _bollinger(closes, i, n=20, k=2.0):
    window = closes[i - n + 1:i + 1]
    mid = sum(window) / n
    sd = (sum((x - mid) ** 2 for x in window) / n) ** 0.5
    return mid, mid - k * sd


def oversold_bounce(sym, c1, c4, cfg):
    name, tf = "oversold_bounce", cfg.timeframe
    if len(c1) < 60 or len(c4) < 60:
        return _rej(name, sym, tf, 0.0, "not enough candle history")
    p = _prep(c1, c4)
    last = c1[-1]
    entry, a, rsi = last["close"], p["atr"][-1], p["rsi"]
    if a is None or rsi[-1] is None or rsi[-4] is None:
        return _rej(name, sym, tf, entry, "indicators not ready")
    if min(rsi[-4:]) >= 32:
        return _rej(name, sym, tf, entry, "RSI not oversold")
    if not rsi[-1] > rsi[-2]:
        return _rej(name, sym, tf, entry, "RSI still falling")
    if entry <= last["open"]:
        return _rej(name, sym, tf, entry, "no bullish confirmation candle")
    n = len(c1)
    mid, lower_now = _bollinger(p["closes1"], n - 1)
    stop = min(c["low"] for c in c1[-5:]) - 0.2 * a
    risk = entry - stop
    if risk <= 0 or risk > 3 * a:
        return _rej(name, sym, tf, entry, "stop too far away")
    if mid - entry < risk:
        return _rej(name, sym, tf, entry, "not enough room back to the average")
    score, notes = 45.0, ["RSI oversold and turning up", "bullish confirmation candle"]
    if any(p["closes1"][i] < _bollinger(p["closes1"], i)[1] for i in range(n - 4, n)):
        score += 20
        notes.append("closed below lower Bollinger band")
    avg_vol = _avg_volume(c1)
    if avg_vol > 0 and last["volume"] > 1.3 * avg_vol:
        score += 15
        notes.append("volume spike")
    if p["rsi4"][-1] is not None and p["rsi4"][-1] > 30:
        score += 10
        notes.append("4h RSI not crashing")
    if entry > lower_now:
        score += 10
        notes.append("back above lower band")
    return _finish(name, sym, tf, cfg, score, notes, entry, stop, "oversold reversal")


STRATEGIES = {
    "trend_momentum": trend_momentum,
    "breakout": breakout,
    "pullback": pullback,
    "oversold_bounce": oversold_bounce,
}
