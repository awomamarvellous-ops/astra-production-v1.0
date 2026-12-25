# Stage 6 report: market regimes and strategy suitability (v1.11.0, 2026-12-25)

## Answer
The classifier works and is reproducible, but it has **not** been shown to improve which trades to take. None of the three
filters fixed in advance passed, in any of 12 strategy/filter combinations. No regime selects, blocks or starts anything.

## Filters, validation period (2024-01 to 2025-06), R per trade: all signals -> kept signals
| Strategy | F1 daily uptrend | F2 strong market | F3 not high volatility |
|---|---|---|---|
| Momentum 1d (+0.24) | +0.14 | +0.39 | +0.38 |
| Squeeze 4h (+0.28) | +0.08 | +0.16 | +0.19 |
| Volume breakout 4h (+0.16) | +0.08 | +0.28 | +0.11 |
| Breakout 4h (+0.18) | -0.02 | +0.49 | +0.04 |

The apparent gains (F2 on three strategies, F3 on momentum) did not meet the preset bar: they were not repeated in training,
or their likely range included zero. Full figures, including training, old holdout and portfolio results: conditions_filters.csv.

## Suitability
conditions_suitability.csv gives trades, expectancy, profit factor, cost in R, holding bars, drawdown in R and coins positive
for each strategy by daily trend, combined trend, volatility, market label and transition, per period.
- A warning about patterns: the 4h squeeze looked better in broad weakness (+0.33R training, +0.57R validation), then made
  -0.44R there on the old holdout, losing on all 11 coins.
- One pattern held in all three periods: both 4h breakouts did better during market transitions. It was found after looking,
  so it is only a hypothesis (H-T in STAGE6_PREREGISTRATION.md).

## Behaviour of the classifier
- Trend labels change about 6.6 times per 100 bars with 2-bar confirmation (8.6 without, 5.7 with 3 bars).
- Changing the ADX threshold to 15 or 25 keeps 86-89% of trend labels the same.
- The market label changes about 18 times per 100 days. That is noisy; a confirmation step would be a new version (r2).
- Share of days: broad weakness 47%, alt strength 21%, mixed 9%, divergent 9%, broad strength 9%, BTC-led 5%.

## Forward monitor
- Momentum 1d, squeeze 4h and volume breakout 4h, rules unchanged (s5-1). Signals count from 2026-12-26 00:00 UTC.
- Records coin, times, reference and entry price, stop, trail, regime, features, portfolio verdict, best and worst move and the
  result after costs. Everything starts flat on that date.
- It has no broker object and writes only to regime_history and research_signals.
- Matches lab.py on six coins: 103,368 signal checks with no difference; all 74 replayed trades identical.

## Architecture
astra_regime.py (pure calculation) -> astra_monitor.py (records) -> /conditions and /research. The bot calls it last in each loop,
after position protection. Candles are fetched on a background thread; non-Bybit data is skipped. The tables live in the main
database, so the Telegram backup includes them. main.py switches it on; /research off stops it.

## Tests (run offline)
231 pass, 13 of them new: no lookahead, confirmation, shock and gap flags, completed higher-timeframe bars, conflicts, market
labels, restart and repeat safety, forward start date, no orders, bad data, off switch. Not run against live Bybit or Telegram.

## Limitations
- There is no true regime to measure classification errors against.
- Warnings appear in /conditions but are not pushed to you.
- If the host sleeps, signals are recorded late (flagged). If it loses its disk, records since the last backup are lost.
- Regime history is stored from 2026-12-26 (plus the latest record); older history is reproduced with conditions_study.py.
- Historical results use 11 coins chosen today, and the old holdout is no longer blind.
- Monitor portfolio verdicts use a separate $10,000 paper account and depend on processing order within the same hour.

## Next: Stage 7 (adaptive exits)
Test break-even, trailing, partial and time exits against each candidate's current exit, with rules written first. Because the old
holdout is used up, a new exit can only be confirmed on data from 2026-12-26, recorded as a separate version beside s5-1.
Regime labels should not drive exits without their own evidence.
