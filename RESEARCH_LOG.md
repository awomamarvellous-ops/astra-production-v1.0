# ASTRA research log (research only; no trading code depends on this)
All figures are net of 0.10% fee + 0.04% slippage per side. R = planned loss at the stop.

## R1. Backtest of the four strategies, 11 coins, 2026-08 to 2026-12 (120 days)
1,824 trades, expectancy -0.18R (before costs about +0.02R). trend_momentum -0.10R, breakout -0.15R,
oversold_bounce -0.25R, pullback -0.30R. Trend and breakout were about break-even in uptrends only.
No separate holdout; the uptrend gate was chosen on this same sample.

## R2. ML on 2 years of hourly data (189,899 labelled BLIND entries, not strategy signals)
Walk-forward, 17 months, 1.5xATR stop / 2R target / 48h:
all -0.206 | uptrend only -0.115 | logistic top10% -0.207 | boosting top10% -0.136 | boosting top5% -0.084 | random -0.212.
The top-x% rows rank within the test month, so they are slightly optimistic.

## R3. Exit grid (stops 1-4 ATR, targets 1-3R, 48h and 120h, blind entries)
No combination was positive, including uptrend only.

## R4. Robustness of wide exits (4 ATR / 3R) with boosting, top 5%
Threshold known in advance (realistic): base -0.164, deeper -0.180, simpler -0.140.
Ranked within the month (look-ahead): +0.098, +0.009, +0.133. The positive result was an artifact.

## Next round (fix these rules BEFORE looking at results)
- Regimes from past data only, on closed daily BTC candles: bull, bear, sideways; high volatility as an overlay.
- Each strategy alone, against blind entry with the same exits; with and without ML.
- Walk-forward with purge; ML thresholds from past data only; costs also at 2x and 3x slippage.
- Data older than 2024-12 is unseen so far. Keep its earliest or a chosen slice untouched as a final holdout.
- Edge: 95% lower bound of expectancy above 0 (bootstrap by month), at least 100 trades, profit factor above 1.1,
  survives 2x slippage. No edge: upper bound below 0. Otherwise: needs more data.
- Report expectancy, profit factor, max drawdown, trade count, per regime. Survivorship bias: only coins listed today.
- Needed: the current repo ZIP (strategy code) and the /data export zip.
