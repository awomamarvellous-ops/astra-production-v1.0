# Phase B step B5 report (1 January 2027)

**Status:** implemented, not fully verified. Features, entry labels, position states and exit labels work offline. Not deployed.

## Files in this ZIP (all new; add on top of the B3-r3 ZIP)
astra_dataset.py, test_dataset.py, STEP_B5_REPORT.md. No existing file changed.

## Rules
- Features: the bot's own compute_features, on the same 249 closed 1h and 4h candles. A hole in a window skips the row.
- Entry label: buy at the next candle's open, stop 2 ATR below, target 2R, 48 hours, with the backtest's fee and slippage. These are label settings, not a strategy.
- A label appears only once its deciding candle had closed by the "as of" time. It is never bridged across a gap.
- Features and labels are separate files. The dataset id is a checksum of the content and settings.

## Tests (stand-in data)
- Before, against an empty module: 9 tests, 9 errors. After: 9 OK.
- A later review test (newer data renamed an old dataset) failed, then passed after the fix. 11 OK.
- Full suite: 451 tests OK, exit 0, on Python 3.11.9 and 3.12.3. Both gave the same dataset id for the same input.
- Speed here: 285 rows in about 0.25 s.

## Unverified and limits
- Not run on real Bybit data.
- Backfilled candles carry an assumed "available at" time, and a later Bybit correction replaces the earlier value. Rows are therefore not proven point-in-time.
- You choose the coin list, so delisted coins can be missing (survivorship bias).
- Use label_time when splitting training data: a label must be known before the split point.
- Quality status is recorded in the manifest; bad months are not filtered out automatically.

## Part 2: position states and exit labels
- New files: astra_exit_dataset.py, test_exit_dataset.py (add after B6). The trade database is opened read-only.
- One row per closed hour while a position was open. Labels exist only after the position has closed.
- exit_now_r: selling what is still held at the next hour's open. actual_r: what that part really sold for. Both use modelled fees and slippage on the exit-now price.
- The stop and target are the recorded values; later changes on the exchange are not followed.
- Before: 7 tests, 7 errors (empty module). After: 7 OK. Full suite: 466 OK, exit 0, on Python 3.11.9 and 3.12.3.
- Not yet run on your real trades.
