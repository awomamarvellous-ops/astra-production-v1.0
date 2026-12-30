# Step 6 corrections: acceptance report (29 December 2026)

## Status
Recommendations 1-7 implemented and passing offline. Not uploaded, merged or installed. No retraining, no model change.
The seven-day observation run has not started: it needs installation, which needs your approval.

## Files (they apply to v1.21.0 or v1.22.0; the version number is not changed)
| File | Change |
|---|---|
| astra_ml.py | recommendations 1, 2, 4, 5, 6, 7 |
| astra_monitor.py | recommendations 3, 4, 7 (calls), 5 (alert on a bad model) |
| test_step6.py (new) | 11 tests |
| test_ml.py | no-influence test extended to protection, demo test, exchange and intents, and to the two new tables |
No change to strategies, risk, protection, execution, exits, commands, Step 4a or Step 4b. New tables: ml_signal_log, ml_shadow.

## Before and after
| Test | Unchanged code | After |
|---|---|---|
| 1 uncalibrated score shown | FAIL | ok |
| 2 only post-start, post-training evidence counts | FAIL | ok |
| 3 one failure alert and one recovery | FAIL | ok |
| 3 one stall alert | FAIL | ok |
| 4 scored or explained, with delay | ERROR (no such record) | ok |
| 5 changed, corrupt, missing model named | FAIL | ok |
| 6 partial sales in the result | FAIL | ok |
| 7 new signal scored first, followed on paper | ERROR (no such function) | ok |
| 7 late signal never counted | ERROR (no such function) | ok |
| 7 first reason kept when it becomes too late | FAIL (before that fix) | ok |
| 7 real bot scan feeds it, no order | written after the code | ok |
The extended no-influence test is a new guard, not a defect: it passed as soon as it was written.

## Full regression (python3 -W always::ResourceWarning -m unittest discover -v, Python 3.12.3)
| Base | Total | Passed | Failed/errors | Skipped | Exit |
|---|---|---|---|---|---|
| v1.21.0 | 378 | 378 | 0 | 0 | 0 |
| v1.22.0 | 393 | 393 | 0 | 0 | 0 |

## Warnings
"Unclosed file" ResourceWarnings from older tests (test_exits.py line 74, test_astra.py lines 630 and 633), unchanged.
Error tracebacks in the log come from tests that raise failures on purpose.

## Recommendation 7: feasible, implemented
With buys off the bot still records each accepted signal. The monitor reads those rows, scores each one once, then paper-buys
at the first hourly open AFTER the score was made and follows its stop or target, with costs. Nothing older than the first run,
or scored more than 2 hours late, counts. It uses its own table and never touches trades. So the live forward test need not be
retired.
It differs from the training data: entry is later than a real bot's would be, signals have already passed the regime gate, and
no position limits apply, so signals can overlap.

## Limitations
- Offline only, simulated data. No real Telegram alert or live signal has been seen.
- A paper trade open longer than the fetched candles (about 41 days) is marked lost.
- A crash in the whole bot sends no monitor alert; only the health check covers that.
- The calibration figures shown are fixed numbers from the audit, not recalculated.
- The score stays uncalibrated. Nothing here shows an edge.

## Seven-day observation (after a separate installation approval)
Daily: /ml and /research. Pass: every eligible signal scored or explained; no duplicate rows; delays reported; at most one
alert per outage with a recovery; one deliberate restart; trading and protection unaffected.
