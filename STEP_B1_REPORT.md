# Phase B step B1 report, revision 2 (v1.23.0, 1 January 2027)

**Result:** four defects fixed, rejected candles added to backup and restore, SHA-256 history checksum. Tested offline. The Bybit archive check is BLOCKED. Not deployed.

## Changed files
- astra_monitor.py, astra_market.py: source is checked after every timeframe; both Bybit hosts count as Bybit.
- astra_manifest.py: the history change signature now includes open, high and low.
- astra_history.py: rejected candles are kept in a new table, bars_rejected.
- astra_research.py: /data shows the rejected count.
- astra_config.py: version 1.23.0.
- Revision 2: astra_manifest.py (row checksum, rejected parts, restore, /backupcheck), astra_backup.py, BACKUP.md.
- New: test_b1.py, test_b1_backup.py, STEP_B1_REPORT.md.

## Tests (stand-in data and Telegram)
- First round, before: 5 tests, 3 failures and 2 errors, exit 1. After: OK.
- Revision 2, before: 7 tests, 6 failures, exit 1 (the seventh guards repeatability). After: OK.
- Full suite on Python 3.11.9 (Render's version): 405 tests OK, exit 0. On 3.12.3: 405 OK, exit 0.
- Rollback: v1.22.0 code restored a revision 2 backup and its /backupcheck PASSED. It ignores the rejected candles.

## Observed, simulated, unverified
- Observed on the real service: nothing.
- Simulated only: all results above.
- Unverified: the Render host itself, real Bybit and Telegram replies, your real history.db.

## Bybit archive check: BLOCKED
The build sandbox cannot resolve public.bybit.com, quote-saver.bycsi.com or api.bybit.com. No archive file was read.

## Limits
- The checksum reads every row at each backup and the bot waits for it: 1.75 s for 385,440 candles here. Render's free CPU is slower; not measured there.
- If backed-up rejected candles cannot be downloaded to refill a new history file, history backup stops and reports it. The previous set stays listed.
- Rolling back to v1.22.0 and backing up drops the rejected list from the manifest. The astra-rejected files stay in the chat.
- Rejected candles are counted from now on; earlier dropped ones were never recorded.

## Install (only with your approval)
1. No open demo test or unresolved order. Send /backup, then /backupcheck: it must say PASSED.
2. Save the pinned backup and history files, and keep the v1.22.0 ZIP for rollback.
3. Upload all files to the repository root on GitHub and commit.
4. After redeploy: /status (v1.23.0), /positions, /reconcile, /data.
