# ASTRA development programme

Spot only, Bybit demo. Leverage is research-only and comes last. ML never places or authorises trades.

| Stage | Content | Status |
|---|---|---|
| 1 | Position protection, partial sells, safe equity, surviving restarts | Code and offline tests done (v1.7.0). Not yet run against Bybit demo |
| 2 | Execution: saved order intent, uncertain-order recovery, liquidity, slippage and fill monitoring, exchange-side stops if supported | Not started |
| 3 | Honest data and backtest: gap repair, candle checks, coverage report, date ranges, gap fills, regime gate, fair benchmark | Not started |
| 4 | Portfolio backtest, risk and correlation intelligence, position sizing | Not started |
| 5 | Market regime classification and strategy suitability | Not started |
| 6 | Adaptive exits: break-even, trailing, partials, early and time exits, each tested separately | Not started |
| 7 | Strategy selection and entry quality | Not started |
| 8 | ML suite: data, features, walk-forward, versioning, monitoring (advisory only) | Not started |
| 9 | Botler: knows code, config, research, history and incidents; read-only | Not started |
| 10 | Spot margin and perpetual futures research, simulation only, separate modules | Not started |
| 11 | Integration, documentation, migrations, recovery guide, final ZIP | Not started |

Modular interfaces for new strategies, models and exchanges are introduced in the stage that first needs them.

## Stage 1: what changed
- A partial sell books only the sold part; the rest stays open with its stop and target. Slices count as one trade in statistics.
- A partial fill list is accepted only once Bybit reports the order finished.
- Every open position is checked, watched or not, and one coin's error does not block the others.
- A failed balance read is an error, not zero cash.
- /stop, emergency stops and /resume are backed up. A failed restore starts STOPPED and keeps the old pinned backup.
- After falling back to Binance, Bybit is retried after 5 minutes.
- Database: adds trades.parent_id and the view closed_positions. Automatic on startup.

## Known limits
- Stops are still watched by Astra, not resting on the exchange. A sleeping or stalled host leaves positions unprotected.
- Realised profit from a partial sell shows in money totals at once, in win-rate statistics when the position closes.
- Order intent is not yet saved before sending (stage 2).

## Deploy (from the phone)
1. Wait for any running backtest to finish: deploying restarts the bot.
2. Send /backup.
3. Upload the files from the ZIP to the root of the GitHub repository (same names overwrite) and commit.
4. After Render redeploys, send /status (v1.7.0), /positions and /reconcile.

## Rollback
Re-upload the previous files. The added column and view do no harm to v1.6.1, but it would count partial-sell slices as separate trades.
