# Backup, restore and rollback (v1.20.0)

## What is saved
- **Records**: a snapshot of committed data with a manifest (schema, row counts, checksums), pinned in your chat. Every
  3 hours, after trades, and on /backup. The previous copy is kept as well.
- **Candle history**: files named astra-history-YEAR, uploaded only when history changes. Do not delete them from the chat.
- **Rejected candles**: files named astra-rejected-N, restored with the history. Keep them too (v1.23.0).
- **Not saved**: environment variables (your keys). Keep them yourself.

## /backupcheck
Downloads the pinned backup, restores it into a temporary folder, checks it against the manifest, opens it, writes a test
row and rebuilds history. It never opens the running database. "CANNOT VERIFY" means an older version made the backup.

## Before anything that wipes the disk (every redeploy on a free host)
1. No demo test open (/demotest). No unresolved order (/execution).
2. /backup, then /backupcheck: it must say PASSED.
3. Save the pinned astra-backup file and the history files to your phone.
4. Screenshot /positions, /protect and /equity.
5. Keep the ZIP of the version you are running.
6. Deploy only when you have decided to. Afterwards compare the three screenshots and run /reconcile.

## Rollback
Upload the previous ZIP's files and let the host redeploy. v1.19.0 restores a v1.20.0 backup (tested offline). The candle
history files are ignored by older versions; run /data load again there.

## If Astra starts STOPPED after a restore
Do not send /resume. Pin an earlier good astra-backup file (unpin the others), then restart the host.

## Limits
- Above 19.5 MB compressed a backup cannot be restored; Astra then keeps the previous copy and tells you.
- Up to 3 hours of research and ML records can be lost.
- The first history backup takes several seconds, during which the bot does nothing else.
