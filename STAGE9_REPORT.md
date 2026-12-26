# Stage 9 report: Botler and architecture (v1.14.0)

## What Botler can now answer
- Code: finds the module, function and line, with a short excerpt (/code words, or ask in plain words).
- Documents and research results, with file and line.
- Settings in force, without keys, ids or paths.
- Current operation: emergency stop, unresolved orders, orders not placed, research monitor, risk events of the last 7 days.
- ML model verdicts and forward record.

## How it works, and its limits
It is a keyword search over Astra's own files and records, not a model that understands the code. It can pick the wrong
function when your words differ from the code's. Without an AI key it shows the matching text as it is. It cannot write,
trade or change settings. Secret-looking values are masked, but do not treat that as a guarantee.
With an AI key, report text and documents are sent to that provider. Source code is sent only if ASTRA_LLM_SHARE_CODE=1.

## Also
ARCHITECTURE.md describes how to add a strategy, model or exchange. The /gate message no longer claims uptrend trading was
about break-even; the long backtest did not support that.

## Tests
254 offline tests pass, 7 new: code and document search, secret masking, settings without ids, no database changes, code not
sent to the AI unless allowed, documented exchange methods present. Not tried with a live AI provider.
