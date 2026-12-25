# ASTRA development programme

Spot only, Bybit demo. Leverage is research-only and comes last. ML never places or authorises trades.

| Stage | Content | Status |
|---|---|---|
| 1 | Position protection, partial sells, safe equity, surviving restarts | Code and offline tests done (v1.7.0). Not yet run against Bybit demo |
| 2 | Saved order intents, crash and timeout recovery, entry liquidity check | Code and offline tests done (v1.8.0). Exchange-side stops NOT done. Not yet run against Bybit demo |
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

## Stage 2: what changed
- Every Bybit demo order is saved before it is sent. After a crash or timeout Astra looks it up and records it once.
- "Not visible yet" is no longer treated as "not placed": it takes 5 checks over at least 10 minutes.
- No second order is sent for a coin while one is unresolved.
- Automatic resume never lifts a stop set by you or by a risk limit.
- Entries are skipped if the book is unreadable or thin, or spread or slippage exceed 0.30% (config.yaml). Exits are never blocked. The 0.30% figures are starting values, not tested ones. The book is Bybit's public one.
- /execution also shows unresolved orders.
- Database: adds the order_intents table. Pending orders from older versions are imported.

## Known limits
- Stops are still watched by Astra, not resting on the exchange. A sleeping or stalled host leaves positions unprotected.
- Realised profit from a partial sell shows in money totals at once, in win-rate statistics when the position closes.
- An order intent lives in the local database. If the host wipes its disk mid-order before a backup, /reconcile and /adopt are the fallback.
- A crash between writing a trade and its ledger entry is not yet repaired automatically.

## Deploy (from the phone)
1. Wait for any running backtest to finish: deploying restarts the bot.
2. Check /status shows no orders pending, then send /backup.
3. Upload the files from the ZIP to the root of the GitHub repository (same names overwrite) and commit.
4. After Render redeploys, send /status (v1.8.0), /positions and /reconcile.

## Rollback
Re-upload the previous files. The added column and view do no harm to v1.6.1, but it would count partial-sell slices as separate trades.
