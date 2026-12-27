# Phase A step 5 report: backup and restore (v1.20.0)

## Defects, each reproduced on v1.19.0 before fixing
| Defect | Result on v1.19.0 |
|---|---|
| Backup during an unfinished write | Hung (stopped after 20 s); it would freeze the bot |
| Backup with a table missing | Restored without complaint |
| Backup with rows missing | Restored without complaint |
| Candle history after a wiped disk | 0 of 50 candles |
| Left-over WAL file next to the restore target | Old values replaced the restored ones |
| Backup too large to restore | Replaced the good pinned copy |

## Changes
- New astra_manifest.py: snapshot, manifest, verification, history parts, /backupcheck.
- astra_backup.py: verified restore into a temporary file then swap; history parts; size guard; keeps one earlier copy.
- astra_bot.py: /backupcheck; /backup reports a history problem. astra_config.py: version. BACKUP.md: procedure and rollback.
- No change to orders, protection, risk limits, commands that trade, or ML.

## Offline tests (simulated Telegram)
test_backup_restore.py: 15 tests, all pass. Whole suite: 343 pass. Timing on your 487,794 candles, on the developer machine:
first backup 5.3 s, next 0.1 s, /backupcheck 2.7 s, 6 history files of 0.4 to 2.0 MB.

## Rollback test (offline)
v1.19.0 restoring a v1.20.0 plain backup: restored from your pinned Telegram backup | open trades 1
v1.19.0 restoring a v1.20.0 compressed backup: restored from your pinned Telegram backup | open trades 1

## Observed on real Telegram
Nothing yet. NOT PASSED until you run the checks below.

## Acceptance on your bot (needs your go-ahead to install, because installing redeploys)
1. /backup, then /backupcheck: RESULT: PASSED.
2. /data load all, /backup, /backupcheck: PASSED with candle history restored.
3. /status and /positions unchanged by the check.
A real wipe-and-restore is a separate test and is not to be run without your explicit approval.

## Not verified or limited
- Real Telegram upload, download and pinned-file behaviour with the new files.
- Speed and memory on your host.
- A backup made before v1.20.0 cannot be verified, only opened.
- History files referenced by a backup must remain in the chat.
