# ASTRA development programme

Spot only, Bybit demo. Leverage is research-only and comes last. ML never places or authorises trades.

| Stage | Content | Status |
|---|---|---|
| 1 | Position protection, partial sells, safe equity, surviving restarts | Code and offline tests done |
| 2 | Saved order intents, crash and timeout recovery, entry liquidity check | Code and offline tests done. Exchange-side stops added in v1.17.0 |
| 3 | Reliable history and realistic single-strategy backtest | Code and offline tests done (v1.9.0). Not yet run on real history |
| 4 | Portfolio backtest and risk framework | Code and offline tests done (v1.10.0). Not yet run on real history |
| 5 | New entry strategy research | First round done (). No candidate passed every holdout rule. None added to the bot |
| 6 | Market regimes and strategy suitability | Done offline (v1.11.0): classifier and signal-only monitor. No filter passed. See STAGE6_REPORT.md |
| 7 | Adaptive exits | Studied offline (v1.12.0): no method passed. Shadow record /exits; no live exit changes. See STAGE7_REPORT.md |
| 8 | ML suite, advisory only | Done offline (v1.13.0): failed on live strategies; candidate filter unproven, scoring only. See STAGE8_REPORT.md |
| 9 | Botler and remaining architecture | Done offline (v1.14.0). See STAGE9_REPORT.md and ARCHITECTURE.md |
| 10 | Spot margin and perpetual futures research, simulation only | Done offline (v1.15.0): leverage not justified. See STAGE10_REPORT.md |
| 11 | Integration, documentation, recovery guide, complete package | Done offline (v1.16.0). Open items listed in README.md |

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

## Stage 3: what changed
- /backtest [days | all | FROM TO] [nogate]. Unreadable input is refused; nothing is silently replaced.
- The report states the real period and, per coin, dates, days, missing hours and the share of the request covered.
- Entry at the next hour's open with stop and target moved along; no entry across a data gap; a gap through the stop fills at
  the open; trades open at the end are valued at the last close.
- The live regime gate applies by default. Blind entry uses the same rules and eligible hours; its stop and target stay
  fixed at 1.5xATR and 2R.
- Downloads refuse impossible candles, replace stored bad ones and refill holes. /data load all is supported.
- Results are not comparable with earlier backtests, because the fill rules changed.

## Stage 3: limits
- Only 1h candles are downloaded; 4h is built from them and daily can be. 1, 5, 15 and 30 minute data is not collected.
- Slippage is a flat 0.04% per side including spread. Order-book depth and partial fills are not simulated.
- Portfolio limits and order minimums arrive in stage 4.
- history.db is not backed up; a free host may lose it on restart.

## Stage 4: what changed
- /portfolio [days | all | FROM TO] [nogate]: one $10,000 account on a shared clock, watchlist coins, best signal per coin.
- Live and simulation now call the same sizing and limit functions (astra_risk.py).
- Reports the result as live would run (with the drawdown stop), without the stop, and against blind entry under the same limits.
- Optional correlation limit (max_correlation in config.yaml), off by default and untested on real data.

## Stage 4: limits
- Exits are stop or target only, as live. /backtest still closes trades after 300 hours, so the two can differ.
- Assumes a $5 minimum order. Quantity rounding, partial fills and book depth are not modelled.
- Drawdown is measured on hourly closes, so dips inside an hour are not seen.

## Known limits
- Realised profit from a partial sell shows in money totals at once, in win-rate statistics when the position closes.
- An order intent lives in the local database. If the host wipes its disk mid-order before a backup, /reconcile and /adopt are the fallback.
- A crash between writing a trade and its ledger entry is not yet repaired automatically.

## Deploy (from the phone)
1. Wait for any running backtest to finish: deploying restarts the bot.
2. Check /status shows no orders pending, then send /backup.
3. Upload the files from the ZIP to the root of the GitHub repository (same names overwrite) and commit.
4. After Render redeploys, send /status (v1.16.0), then /conditions, /research, /exits and /ml, /positions and /reconcile.

## Rollback
Re-upload the previous files. The added column and view do no harm to v1.6.1, but it would count partial-sell slices as separate trades.

## Fixed in v1.12.0
- v1.11.0 replaced the existing /regime command (also /intelligence, the menu button and assistant answers) with the new
  regime report. The original is restored; the detailed report is /conditions.

## Stage 11 fix
- Regime records from Stage 6 grew about 13 MB in 60 days and would have passed Telegram's 20 MB restore limit. Only changes
  are stored now, and large backups are compressed.

## v1.17.0
- Stop-loss and take-profit rest on Bybit as spot conditional orders (astra_protect.py); /protect [on|off]; table protection.
  Not yet confirmed against real Bybit demo.
- Persistent buttons under the chat.

## v1.18.1
- Strategy buys and /testtrade disabled. Trading commands expire and cannot repeat (astra_commands.py); /stop and /kill are
  exempt from expiry. /resume and /close need a confirmation tap. Phase A step 2 not started.

## v1.18.2
- /protect off needs a one-time confirmation (expires in 60 seconds, cancelled by restart).
- A stop or target counts as cancelled only when Bybit shows it cancelled, not when the request is accepted.

## v1.19.0
- Phase A step 2: /demotest (astra_demotest.py). One confirmed buy, one resting order, evidence report. Observed results come
  only from real demo runs; offline tests are simulated.
