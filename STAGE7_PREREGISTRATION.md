# Stage 7 exit tests, fixed on 2026-12-25 before any variant was run

Same entries for every method, so only the exit differs. 1R = entry price minus initial stop. Strategies: the four live ones
(1h, entries from the 3,000-day backtest CSV) and tsmom 1d, squeeze 4h, vol_breakout 4h, breakout 4h.

| Method | Rule (added to the strategy's own exit unless stated) |
|---|---|
| fixed | the strategy's own exit (live four: stop, 2R-style target, 300 bars) |
| break_even | after a high of +1R, stop to the price that covers both fees |
| trail | live four: 3 ATR below the highest close, target removed. Candidates: tighten their 3 ATR trail to 2 ATR |
| partial | sell half at +1R; the rest follows the own exit |
| momentum | exit after 2 closes below EMA20 with RSI14 below 45 |
| reversal | exit after a close below the lowest low of the previous 10 bars |
| time | exit if after 24 bars the high has never reached +0.5R |
| combined | break_even + partial + reversal |

Stops never move down. Stop before target in one bar. Changes made at a close apply from the next bar. Costs 0.10% fee and
0.04% slippage per side.

A method counts as better for a strategy only if, in training (to 2023-12) AND validation (2024-01 to 2025-06): it adds at
least 0.05R per trade, profit factor does not fall, and drawdown in R does not grow; and the week-resampled 90% range of the
validation difference is above zero. 56 comparisons are made, so a few passes can be chance. It would be considered for use only
if the strategy's expectancy with it is also above zero. The old holdout is shown but decides nothing.
