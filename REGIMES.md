# Regime classification specification (version r1)

Written on 2026-12-25 before any performance-by-regime figure was computed. Every label uses completed candles only.
These are descriptions of the market, not predictions. There is no "true" regime to score accuracy against.

## Trend (per coin, on 1h, 4h and daily bars)
SMA50, SMA100, ADX14. Slope = SMA50 now against 10 bars earlier.
| Raw label | Rule |
|---|---|
| sideways | ADX < 20, or none of the rules below |
| strong_up | close > SMA50 > SMA100, slope up, ADX >= 25 |
| weak_up | close > SMA50, slope up (not strong) |
| strong_down | close < SMA50 < SMA100, slope down, ADX >= 25 |
| weak_down | close < SMA50, slope down (not strong) |

Confirmation: the reported label changes only after the new raw label appears on 2 bars in a row.

## Volatility (same bars)
Level: rank of ATR% (ATR14 / close) among the last 180 bars. compression <= 0.2, high >= 0.8, otherwise normal.
Direction: ATR% against 10 bars earlier. expanding >= 1.25x, contracting <= 0.8x, otherwise stable.
No confirmation delay.

## Market-wide (daily)
Breadth = share of coins whose daily close is above their SMA50 (at least 6 coins, else unknown). First match wins:
| Label | Rule |
|---|---|
| broad_weakness | breadth <= 0.3 and BTC not in an uptrend |
| alt_strength | breadth >= 0.7 and median altcoin 30-day return above BTC's |
| broad_strength | breadth >= 0.7 and BTC in an uptrend |
| btc_led | BTC in an uptrend and breadth < 0.5 |
| divergent | BTC not in an uptrend and breadth >= 0.5 |
| mixed | anything else |

"transition" is flagged for 3 days after the market label changes.

## Warnings (immediate, never delayed by confirmation)
- shock: a bar's true range above 3x the previous ATR
- btc_break: BTC daily close crosses below its SMA50
- breadth_drop: breadth falls by 0.3 or more within 3 days

## Conflicting timeframes
combined = bullish only if both 4h and daily are uptrends; bearish only if both are downtrends; conflict if they point opposite
ways; otherwise neutral. A 4h uptrend inside a daily downtrend is "conflict", not bullish. 1h is recorded but not combined.
A lower timeframe reads only the higher-timeframe bar that had CLOSED by then.

## What is stored
4h, daily and market records are stored when the label, volatility or shock flag changes, plus the newest; hourly keeps only
the newest. Rows older than 180 days are removed. Every bar can be recalculated from candles.

## Missing or unreliable data
Fewer than 110 bars: unknown. A gap in the last 100 bars: the record is marked data_ok = 0.
