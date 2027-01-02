# ASTRA data contract and operation (Phase B)

All times are UTC milliseconds. Everything is public Bybit Spot data unless stated. One flat folder of code.

## Data folder
| Path | Contents | Rule |
|---|---|---|
| raw/, manifest.jsonl | Candle replies as received | Never edited |
| live/, live_manifest.jsonl | Order book and trade replies, one file per hour | Sealed hours never edited |
| data.db | candles, quarantine, revisions | Rebuildable from raw |
| datasets/ | features.jsonl, labels.jsonl, manifest.json | Written once, named by checksum |

## candles
Key: exchange, market, symbol, interval, event_time (candle open). Values: open, high, low, close, volume, turnover.
Provenance: source, method, received_time, available_time, available_assumed, schema_version, code_version, raw_sha256.
For backfills available_time is the candle close and is assumed.

## Order book observation (from live/)
event_time (exchange), received_time, bid, ask, spread_bps, bid and ask depth in quote currency within 10, 50, 100 bps, book_reaches_100bps.

## Reading
Use astra_read: candles, training_rows, latest, spreads. Do not read the files directly.

## Running (no keys needed)
    python astra_store.py FOLDER backfill BTC/USDT 1h 2160
    python astra_quality.py FOLDER
    python astra_collect.py FOLDER BTC/USDT
    python astra_dataset.py FOLDER AS_OF_MS BTC/USDT
    python astra_exit_dataset.py FOLDER BACKUP.db AS_OF_MS
    python astra_archive.py backup FOLDER BACKUP_FOLDER
    python astra_archive.py restore BACKUP_FOLDER NEW_FOLDER

## Retention
Nothing is deleted automatically. No retention limit has been decided.
