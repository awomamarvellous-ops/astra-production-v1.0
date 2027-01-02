# Phase B step B6 report (1 January 2027)

**Status:** implemented, not fully verified. Not deployed.

## Files in this ZIP (all new; add on top of B3-r3, then B5)
astra_archive.py, test_archive.py, STEP_B6_REPORT.md.

## What it does
- Backs up raw replies, the manifest and finished datasets into ZIP parts of at most 19 MB, adding only new or changed files.
- Restores into a new folder only. It checks every part and file, rebuilds data.db, and requires the same checksum.
- A corrupt, missing or altered part stops the restore and leaves nothing half restored.

## Tests (stand-in data)
- Before, against an empty module: 8 tests, 8 errors. After: 8 OK.
- Full suite: 459 tests OK, exit 0, on Python 3.11.9 and 3.12.3.

## Not verified or not built
- No restore on a second machine and no real data.
- Copying off the machine is manual. There is no automatic upload.
- The bot's own database and history stay with the existing Telegram backup; this does not replace it.
- index.json is needed to restore. Keep the newest one with the parts.
- The checksum detects damage, not deliberate rewriting of parts and index together. The parts are not encrypted.
