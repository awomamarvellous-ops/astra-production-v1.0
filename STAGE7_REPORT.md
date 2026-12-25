# Stage 7 report: adaptive exits (v1.12.0, 2026-12-25)

## Answer
No exit method passed for any of the eight strategies (56 comparisons). Live stops and targets are unchanged.

## Method
Rules fixed beforehand in STAGE7_PREREGISTRATION.md. Identical entries, only the exit differs. Replaying each
strategy's own exit reproduced the original results for every trade within 0.05R. Full table: exit_results.csv.

## What happened, R per trade (training / validation / old holdout)
| Case | Own exit | With the method |
|---|---|---|
| oversold_bounce, momentum exit | -0.27 / -0.31 / -0.29 | -0.18 / -0.18 / -0.21 |
| breakout (live), 3 ATR trail | -0.14 / -0.08 / -0.16 | -0.16 / +0.12 / -0.05 |
| trend_momentum, 3 ATR trail | -0.14 / -0.12 / -0.16 | -0.12 / -0.04 / -0.04 |

- The momentum exit cut oversold-bounce losses in all three periods but failed the rule, because profit factor fell. It still
  loses money, so it would not be used.
- The trail on the live breakout looked profitable in validation only, and was worse in training.
- Partial profit-taking and the combined method lowered results for all four research candidates.
- Break-even, trailing and partial exits often cut winners: for the four live strategies, break-even cut 26-29% of winning
  trades by more than 0.25R, and trailing 58-65%.

## Shadow record
/exits shows, for each open demo position, what every method would do. It sends no order and moves no stop. It is replayed from
hourly candles, so it survives restarts; finished readings are never rewritten. The hour in which a trade opened is not
replayed. It updates about every 30 minutes while /research is on. Data is in the exit_shadow table, included in the backup.

## Not built
Active exit management (moving live stops, live partial sells). Nothing tested justifies it. It would need its own order,
accounting and recovery tests if a method later passes on new data.

## Limitations
- Entries are held fixed: an earlier exit freeing money for another trade is not modelled, and no portfolio test was run
  because nothing passed.
- Liquidity, spread and order-book exits could not be tested: there is no historical data for them.
- Volatility and BTC-condition exits and support/resistance breaks beyond the 10-bar low were not tested.
- The old holdout had been seen already. New evidence starts 2026-12-26.
