# Phase A step 3 report: execution recovery (v1.21.0)

## Status
Offline tests pass. **Real Bybit Demo acceptance has NOT been run.** Step 4 is not started.

## Changes
- astra_exchange.py: full cursor paging for fills and open orders (ordinary, StopOrder, tpslOrder); 7-day windows; an
  incomplete or repeating page list raises an error. New execution_history.
- astra_recovery.py (new): per-coin checkpoint with 1-hour overlap, moved only in the transaction that stores a complete
  scan; adds missing fill rows for recorded orders; report groups; never adopts, orders, cancels or writes the ledger.
- astra_brokers.py, astra_accounting.py: the summary fallback no longer creates a fill id. The trade is still recorded at once
  so it can be protected; its fills stay pending until Bybit supplies them.
- astra_bot.py, main.py: startup report, hourly scan, /recovery, throttled backfill (10 minutes per order).
- astra_db.py: two new tables (recovery_checkpoint, recovery_orders). astra_config.py: version.
- Unchanged: order placement, stops, targets, protection logic, risk limits, command safeguards, entry lock, ML.
One behaviour change to note: /reconcile now also sees conditional orders, so a stop you place by hand appears as a warning.

## Reproductions (test_step3_defects.py)
v1.20.0: D1, D3, D5, D6, D7 failed; D2 read 77 of 250. v1.21.0: all pass. W1, W2 and D4 pass on both.
Two corrections to the reproductions: D2 now calls the history method recovery uses (the old 24-hour helper is unchanged in
purpose), and the stand-in now returns an order's fills every time, as Bybit does.

## Limitations
- A pending order is not backed up at the instant it is sent; a wiped disk can lose it.
- Whether Bybit returns an order older than 7 days when looked up by id is unverified.
- First scan looks back 30 days only. A fill reported by Bybit more than 1 hour late, with an older execution time, can be
  missed by the automatic scan.
- Pre-existing "-summary" fill rows are left as they are and reported as summary only.
- The first startup scan takes many requests; commands wait until it ends.
- Recovery groups describe the latest judgement of each order, so "recovered" later becomes "already recorded".

## Real Bybit Demo acceptance (each disk-wiping item needs /backup, PASSED /backupcheck and your approval)
1. Install (redeploys). Expect the startup report. Send /recovery twice: same groups, nothing duplicated.
2. Open Bybit demo > Orders > Trade History for the last 7 days; every order there appears as recorded or listed.
3. Tap an already used confirmation button: refused.
4. /demotest target ETH, then restart the host while it rests: test still open, order unchanged, no new buy.
5. /demotest stop ETH, suspend the host until Bybit shows the fill, resume: recorded once, report matches Bybit.
6. /positions, /protect unchanged except for the test.
