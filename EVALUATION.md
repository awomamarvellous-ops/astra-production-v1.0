# Rules a new strategy must pass

Written on 2026-12-25, before any new strategy was designed or tested. They are not to be loosened after results are seen.

## Data split (by entry time, UTC)
| Part | Period | Use |
|---|---|---|
| Training | start of data to 2023-12-31 | design and tune |
| Validation | 2024-01-01 to 2025-06-30 | choose between candidates |
| Holdout | 2025-07-01 to 2026-12-24 | one run per finished candidate, no changes afterwards |
| Forward | from 2026-12-26 | demo trading, the only truly unseen data |

The four original strategies have already been examined on all periods, and market history since 2025 is generally known.
So the holdout is not perfectly blind. The forward test is required for that reason.

## A candidate passes the holdout only if all of these hold
1. At least 200 trades (100 for daily-bar strategies).
2. Expectancy at least +0.10R per trade after fees and slippage.
3. The 95% lower bound, resampling whole weeks, is above zero. With N candidates taken to the holdout, use a 1 - 0.05/N level.
4. Profit factor at least 1.15.
5. At least +0.10R better than blind entry with the same coins, hours eligible, stops, targets and holding rules.
6. Positive in at least two thirds of calendar half-years that have 20 or more trades.
7. Positive on at least 60% of coins that have 20 or more trades.
8. Still positive with slippage doubled.
9. Portfolio backtest under live limits: positive, with maximum drawdown of 15% or less. Measured WITHOUT the drawdown
   stop (clarified 2026-12-25, before any candidate existed: with a 10% stop the 15% test could never fail).

Each of the four original strategies is reported beside it as a baseline.

## After the holdout
At least 3 months and 50 trades of demo forward testing with positive expectancy, before it is called an edge or any exposure
is increased. Every variant tried is recorded, failures included. A failed candidate is not re-tuned on the holdout.

## Known bias
The coin list was chosen today, so coins that failed and were delisted are missing. Results are likely flattering.
