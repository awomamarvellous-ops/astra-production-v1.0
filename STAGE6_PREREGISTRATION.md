# Stage 6 suitability tests, fixed on 2026-12-25 before results by regime were computed

Candidates: tsmom 1d, squeeze 4h, vol_breakout 4h, breakout 4h (rules unchanged from Stage 5).

Three filters, one setting each, decided at signal time:
- F1: take the signal only if the coin's daily trend is up (strong or weak).
- F2: take it only if the market label is broad_strength, alt_strength or btc_led.
- F3: skip it if the coin's volatility level on the signal timeframe is high.

A filter counts as improving decisions only if, in training AND in validation, the kept trades average at least 0.05R more
than all trades, at least 50 trades are kept in each, and the week-resampled 90% range of the validation difference is above
zero. 12 combinations are tested, so one or two apparent successes can be luck.

The old holdout (2025-07-01 to 2026-12-25) has been looked at. It is shown for information and decides nothing.
Genuinely new data starts 2026-12-26.

A table cell (strategy x regime) supports no conclusion with fewer than 50 trades in both training and validation.

## Added AFTER seeing the results (post-hoc), for forward data only
H-T: breakout signals taken while the market label is in transition did better than average in all three historical periods
(4h breakout +0.48 / +0.44 / +0.86R; 4h volume breakout +0.48 / +0.41 / +0.95R). Found by looking through many cells, so it
may well be chance. Test: on signals from 2026-12-26, transition minus all signals >= +0.10R for vol_breakout, with at least 50
closed transition signals. The monitor already records the flag.
