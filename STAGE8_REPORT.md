# Stage 8 report: machine learning, advisory only (v1.13.0, 2026-12-26)

## Answer
- **Live four strategies: ML failed.** All four models left the kept signals losing money (-0.10R to -0.15R, against -0.16R for all).
- **Research candidates: the four models passed the preset walk-forward bar, with serious caveats. This is not a proven edge.**
  Nothing is switched on. The bot only records scores.

## Walk-forward, 2023-01 to 2025-06, candidate signals (R per trade)
| Model | All | Kept | Kept, 90% range | Positive blocks | Old holdout: kept / all |
|---|---|---|---|---|---|
| Logistic (the one the bot runs) | +0.30 | +0.54 | +0.12 to +1.01 | 5/5 | **+0.05** / +0.22 |
| Ridge | +0.30 | +0.61 | +0.14 to +1.11 | 4/5 | +0.65 / +0.22 |
| Random forest | +0.30 | +0.57 | +0.21 to +0.94 | 5/5 | +0.43 / +0.22 |
| Boosting | +0.30 | +0.43 | +0.10 to +0.76 | 5/5 | +0.33 / +0.22 |
| Keep widest stops (no ML) | +0.30 | +0.18 | -0.02 to +0.41 | 3/5 | +0.07 / +0.22 |

## Why not to trust it yet
- Ranking skill is very weak: AUC 0.51 to 0.54, where 0.50 is a coin toss.
- It depends on a few large winners. Without the best 5%, kept signals average -0.06R for three models (+0.06R for the forest),
  against -0.16R for all signals (ml_checks.csv, a check added after the results).
- The candidates and their rules were chosen using 2021 to mid-2025, which includes the whole test period. The +0.30R baseline
  is therefore flattering.
- The logistic model, the only one the bot can run without extra libraries, did worse than no filter on the old holdout.
- Random choice with the same strategy mix gave +0.27 to +0.32R, so the walk-forward gain is unlikely to be strategy mix alone
  (chance of luck: under 1% for three models, 10% for boosting).

## What runs in the bot
- Logistic models in ml_models.json score research signals and the bot's demo trades, about every 30 minutes, after the fact.
- Scores and the features used are saved in ml_predictions (in the database backup) with the model version.
- /ml shows each model's version, verdict and forward record. Predictions on signals before 2026-12-26 are not counted.
- No trading, sizing, risk or exit code reads them; a test checks this.
- A signal with missing or stale data is left unscored. Trades older than the fetched candles cannot be scored.

## Retraining
On a computer or Google Colab: install research_requirements.txt, then
    python ml_train.py HISTORY_FOLDER BACKTEST_TRADES_CSV
It rewrites ml_models.json with a new version. Do not retrain during a forward test, or the record restarts.

## Not done
- Regime classification by ML: no true labels, and the rules of Stage 6 are kept.
- A separate strategy-selection model, order-book features, deep learning.
- Running tree models in the bot, and automatic retraining.

## Forward rule
At least 3 months and 100 closed scored signals. With four candidate strategies this will likely take longer than 3 months.
