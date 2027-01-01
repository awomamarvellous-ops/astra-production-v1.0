# Phase B step B2 report (1 January 2027)

**Result:** raw layer, provenance and resumable candle backfill built and tested offline. Not run against real Bybit. Nothing to deploy: the bot does not import it.

## Changed files
New only: astra_store.py, test_store.py, STEP_B2_REPORT.md. No existing file changed. Bot version stays 1.23.0.

## What it does
- Each Bybit reply is written once, compressed, and listed in manifest.jsonl with a SHA-256 chain.
- data.db (separate from astra.db) is rebuilt from those files. Rebuild stops if a listed file changed or a manifest line was removed.
- Every candle records exchange, market, symbol, source, method, event, received and available times (UTC ms), versions and raw file.
- For backfills, "available at" is the candle's close and is marked as assumed.
- Bad rows are quarantined with a reason. Corrections are listed in revisions; the latest value is used.
- Done ranges come from the manifest, so an interrupted run continues.

## Tests (stand-in Bybit replies)
- Before: test_store.py could not import astra_store (1 error). The module was new, so the individual tests did not fail one by one.
- After: 12 tests OK.
- Full suite: 417 tests OK, exit 0, on Python 3.11.9 and 3.12.3.
- Scale, simulated: 11 coins x 35,040 hours, 396 requests, rebuild 7.2 s, data.db 87 MB.

## Unverified
Real Bybit replies and rate limits, real coverage per coin, running on the future host.

## Limits
- Candles only. No trades, spread or depth (B4).
- One process at a time may write to a folder.
- The chain catches damage and casual edits. It cannot catch removal of the last lines, or someone rewriting the whole chain.
- Existing history.db is not imported: it has no received times. Backfill again instead.
- No off-site backup yet (B6). Do not keep the only copy on a disk that is wiped.
- The B1 checksum pause is unchanged and unmeasured on Render.

## Added for Pydroid 3
New: run_b2.py (one-tap check), test_run_b2.py. Full suite now 419 tests OK, exit 0, on Python 3.11.9 and 3.12.3. Not tested inside Pydroid itself.
