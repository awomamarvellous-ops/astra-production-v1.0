# Stage 8 machine learning tests, fixed on 2026-12-25 before any model was fitted

Question: can a model pick better signals from what was known when the signal appeared? Models only advise.

Datasets: "live" = signals of the four live strategies (3,000-day backtest CSV); "candidates" = tsmom 1d, squeeze 4h,
vol_breakout 4h and breakout 4h. Features use completed candles at signal time. Label: net result in R above zero
(ridge predicts the result itself, clipped to -2..+5).

Models, one setting each, no tuning: logistic regression, ridge, random forest, histogram gradient boosting.
Comparison rule without ML: keep the signals with the widest stop.

Walk-forward: test blocks of 6 months from 2023-01 to 2025-06. Train only on trades that had already CLOSED before the block.
Keep threshold = the score that the top 30% exceeded in the 6 months before the block, scored by a model not trained on them.

A model is useful only if, over all test blocks: at least 100 kept signals; kept expectancy above zero with the week-resampled
90% range above zero; at least 0.05R better than all signals; better than the widest-stop rule; and positive in at least 4 of
the 5 blocks. 8 model/dataset pairs are tried. 2025-07 to 2026-12-25 was examined before and is information only.

Regime classification stays rule-based (Stage 6); there is no true label for a model to learn. Strategy selection is tested
only through the strategy indicator among the features. Order-book and spread features have no history and are not used.
Forward test: predictions on signals from 2026-12-26, judged after at least 3 months and 100 closed scored signals.
