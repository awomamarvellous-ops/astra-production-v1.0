# Strategy experiments: rules fixed on 2026-12-25 before any candidate was run

One parameter set per candidate. No tuning afterwards. Long only. Signal on a closed bar, buy at the next open.
Costs: 0.10% fee and 0.04% slippage per side. Gap through a stop fills at the open; stop before target in one bar.
Higher-timeframe filters use only completed days. ATR = 14 bars of the strategy's timeframe.

Data: training to 2023-12-31, validation 2024-01-01 to 2025-06-30. The holdout (2025-07-01 onwards) is loaded only for a
candidate that advances. To advance: training expectancy > 0; validation expectancy >= +0.10R; validation profit factor
>= 1.15; validation lead over blind entry (same exits) >= +0.10R; at least 100 validation trades (50 for daily).
Holdout pass rules are in EVALUATION.md.

| Name | TF | Entry | Stop / exit |
|---|---|---|---|
| tsmom | 1h, 4h, 1d | close > SMA100, 30- and 90-bar returns > 0 | 3 ATR stop; 3 ATR trail from highest close; exit if 30-bar return < 0 |
| vol_trend | 1d | 30-bar return / (bar volatility x sqrt 30) > 1, close > SMA100, ATR% below its 180-bar 80th percentile | 2.5 ATR; 3 ATR trail |
| htf_pullback | 4h | daily close > SMA50 and SMA50 above 10 days ago; 1.5-4 ATR below 20-bar high; 5-bar volume < 20-bar; close > prior high | below 10-bar low - 0.25 ATR; 2.5R target; 60 bars |
| squeeze | 4h | Bollinger width in lowest 20% of 180 bars within last 5; close > upper band and 20-bar high; volume > 1.5x | 2 ATR; 3 ATR trail; 120 bars |
| breakout | 1h, 4h, 1d | close > prior 55-bar high | 2 ATR; 3 ATR trail; 120 bars |
| vol_breakout | 4h | breakout, volume > 2x 20-bar, close in top third of bar | same as breakout |
| retest | 4h | 55-bar breakout 3-18 bars ago; low back within 0.5 ATR of level, no close below level - 0.5 ATR; close > level and prior high | level - 1 ATR; 2.5R; 60 bars |
| reclaim | 4h | low broke the 60-to-6-bars-ago support by 0.25 ATR within 3 bars; close back above it and prior high; volume > average | 3-bar low - 0.25 ATR; 2R; 42 bars |
| meanrev | 4h | daily close > SMA100; close below SMA20 - 2 sd within 3 bars; close > prior high; SMA20 at least 1R away | 5-bar low - 0.5 ATR; target SMA20; 30 bars |
| mlr | 4h | leader (top 4 by mean 7d+30d return, 30d >= BTC); daily structure as htf_pullback; 1.5-4 ATR pullback from 30-bar high in last 10; quieter volume; close > prior 3 highs on above-average volume | pullback low - 0.25 ATR; 2.5R; 60 bars |
| leader_only | 4h | leader and daily structure, no pullback needed | 2 ATR; 2.5R; 60 bars |
| rs_recovery | 4h | now top 4, was bottom half within 14 days, daily structure | 2 ATR; 2.5R; 60 bars |

Rotation (portfolio test, not R): each Monday hold up to 3 coins with the best 30+90-day return per unit of volatility, only
with positive momentum and BTC above its 100-day average; 80% of equity. Compared with holding all coins equally and BTC.
It advances only if it is positive in training and beats equal-weight in validation with a smaller drawdown.

Not tested: order flow (no historical order book or trade data), accumulation (overlaps squeeze and volume breakout and has no
separate measurable rule yet), regime-conditional selection (needs at least one strategy with an edge), Micro-Growth (no
written specification was found in the project).
