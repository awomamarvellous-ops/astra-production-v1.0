# Phase A step 4a: /books, read-only reconciliation (v1.22.0)

## Status
Built and passing offline. **Not installed, not run on real Bybit. Step 4b (repair) is not built.**

## What /books does
Takes a copy of the records, opens it read-only, and reads Bybit with GET requests only.
- Orders: matched, mismatched, missing records or unresolved, by exact order id, link id or execution id, with amounts.
  Time-and-price lookalikes are labelled CANDIDATE and never change a status.
- Balances per coin (total, frozen, available) against the ledger. Entries not in the ledger are listed by id, including
  transfers; the remainder stays "unexplained". The wallet is read twice; if it moved, balances are not reconciled.
- Realised P&L recalculated from fills (ordinary and demo tests separately, dust cost shown) and unrealised P&L with time,
  price source and fee treatment.
- Resting orders, known or unknown. The seven carried orders stay unresolved even if a record is found.
- Any failed or incomplete read marks the report INCOMPLETE.
- The full ids are in an attached file.

## Changes
New astra_books.py and test_books.py. astra_bot.py: the /books command. astra_config.py: version. No new database tables, and no
change to orders, stops, targets, limits, commands that trade, entries, recovery or ML.

## Limitations
- Written against Bybit's documented fields; the demo account's real answers are unverified. A different shape should show as
  INCOMPLETE, but that too is untested against Bybit.
- Deposits, withdrawals and transfers are read from the transaction log, because demo offers no separate endpoints.
- Coverage starts when the ledger began. Carried orders are looked for up to 31 days back.
- Frozen means what Bybit reports as locked.
- Unrealised uses the market-data last price; values move between the price and wallet reads.
- The $9.26 is not assigned to anything by this report.
- Recalculated P&L needs both orders' fills; rows without order ids are listed as not recalculated.

## Installing (needs your explicit approval; it wipes the host's disk)
1. No demo test open. /backup, then /backupcheck: PASSED. Save the backup file and current ZIP. Screenshot /positions,
   /protect, /equity.
2. Upload the update ZIP. Read the startup recovery report.
3. /books. Send the summary and the attached file, with your Bybit demo order and trade history.
Rollback: upload the previous ZIP (v1.21.0).
