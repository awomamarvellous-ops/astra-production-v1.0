# Stage 10 report: leverage research, simulation only (v1.15.0)

## Answer
Do not use leverage. It multiplies what is already there: the four live strategies lose almost everything, and the research
candidates gain little or nothing while drawdowns grow. Nothing in the bot can use leverage and nothing here changes that.

## Base case, account return over all history / maximum drawdown
| Signals | Spot margin 1x | 3x | Perpetual 1x | 3x |
|---|---|---|---|---|
| breakout (live) | -57% / 60% | -94% / 95% | -37% / 42% | -79% / 84% |
| trend_momentum (live) | -73% / 76% | -99% / 99% | -57% / 62% | -94% / 96% |
| breakout 4h | +16% / 12% | +32% / 33% | +16% / 12% | +38% / 33% |
| squeeze 4h | +2% / 11% | -5% / 32% | +2% / 11% | 0% / 31% |
| volume breakout 4h | +2% / 15% | -5% / 39% | +2% / 15% | -1% / 38% |
| momentum 1d | +4% / 3% | +9% / 9% | +3% / 3% | +9% / 9% |

## Stress case (30% yearly borrowing or 0.05% funding per 8 hours, double slippage), at 3x
breakout 4h +11% (margin) and -7% (perpetual); squeeze 4h -19% / -30%; volume breakout 4h -17% / -28%;
momentum 1d +4% / -4%. All live strategies -96% or worse. All results: leverage_results.csv.

## How it was simulated
Rules in STAGE10_PREREGISTRATION.md. One position at a time, so these figures differ from the portfolio backtests and depend on
which signals happened to be skipped. Forced sales are checked against the lowest hourly price. 62 occurred across all runs.

## Limits
- Fees, interest, funding and maintenance levels are assumptions, not Bybit quotes. Check real terms before relying on any figure.
- Perpetual results look better at 1x mainly because a lower fee was assumed.
- No mark price, tiered margin, borrow limits, negative funding or exchange outages. Perpetual prices are approximated by spot.
- Long only. The research candidates are unproven, so their positive figures are not evidence either.

## Before this could ever be reconsidered
A strategy that passes EVALUATION.md and a forward test without leverage, then a separate decision by you.
