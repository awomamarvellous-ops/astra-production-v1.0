# Phase B step B4 report (1 January 2027)

**Status:** implemented, not fully verified. Not run against real Bybit. The bot does not import it.

## Files in this ZIP (add after B5 part 2)
New: astra_collect.py, test_collect.py, run_collector.py, STEP_B4_REPORT.md. Changed: astra_archive.py (backs up finished hours; no longer needs candle data to exist).

## What it does
- Once a minute per coin: order book (spread, depth within 10, 50 and 100 basis points) and the latest 60 trades. Public data, no keys.
- Replies are stored as received with receive time. Finished hours are compressed, listed with a checksum and never changed.
- Counts missing minutes, errors and samples where trades were lost. Alerts after 5 failed minutes and on recovery.

## Tests (stand-in Bybit and clock)
- Before, against an empty module: 8 tests, 8 errors.
- First run: 7 passed, 1 failed (backup without candle data). Fixed.
- Full suite: 474 tests OK, exit 0, on Python 3.11.9 and 3.12.3.

## Not verified
- Acceptance needs 7 days of real running with gaps counted. Not done.
- Real Bybit replies, Pydroid, whether Android keeps it running.

## Limits
- One snapshot a minute. Changes between snapshots are not seen.
- Trades are a sample, not the full tape. Full trades need a live feed (WebSocket), not built.
- A stopped or killed collector cannot alert you.
- The current hour is not in the backup until it is finished.
- The B3 scorecard does not cover this data yet.
- Run only one collector per folder.
- Mobile data, estimated and not measured: about 15 to 20 MB a day per coin.
