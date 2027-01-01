# Phase B step B3 report, review revision (1 January 2027)

**Result:** review found defects; fixed and tested offline. Not run on real Bybit data. Not deployed.

## Changed files
astra_quality.py, test_quality.py, STEP_B3_REPORT.md. run_b2.py and B2 unchanged.

## Confirmed defects, fixed
1. Candles absent before a coin's first candle counted as confirmed gaps. Now before_first, status UNKNOWN.
2. A data.db older than the raw files produced false gaps. The scorecard now rebuilds it first.
3. The same bad row downloaded twice counted twice.
4. A rejected row with an unreadable time was not counted.
5. Conflicting duplicates in one reply were also reported as REVISED.
6. Non-neighbouring duplicates were reported only as DISORDER.
7. Missing counts, revised counts, coverage, assessment time and ruleset version were not recorded.
8. Hours between two separate downloads showed GAP with no cause. Now also NOT_REQUESTED.

## Rule change
A move over 25% (JUMP) is now a note and does not change the status.

## Checked and left as they were
- Stale: flagged once two closed candles are overdue.
- Monthly grouping uses UTC. The 1% rule applies to the part of a month that was asked for.

## Rules (ruleset b3-2)
- BAD: over 1% of judged candles missing, or stale. Then UNKNOWN: any before_first. Then WARNING: any data problem. Else OK.
- coverage = received / (expected - before_first), rounded down.
- Same raw files and assessment time give the same result; each row carries a data checksum.

## Tests executed (stand-in data)
- Before the fix, new tests against old code: 20 run, 3 failures, 8 errors.
- After: 20 B3 tests OK; full suite 439 OK, exit 0, on Python 3.11.9 and 3.12.3.
- Not executed: real Bybit, Pydroid, Render.

## Limitations
- Listing dates are not collected, so a real outage at the start of a range also shows UNKNOWN.
- DISAGREES is inactive until a second source exists.
- The 1%, 25% and 2-candle thresholds are untuned on real data.

## Follow-up: B2 refill crash, fixed
- Unreadable rows (bad time, empty, null, wrong shape) crashed --refill or rebuild. They are now skipped by refill and quarantined.
- Changed: astra_store.py, astra_quality.py, test_store.py.
- Full suite: 440 tests OK, exit 0, on Python 3.11.9 and 3.12.3.
