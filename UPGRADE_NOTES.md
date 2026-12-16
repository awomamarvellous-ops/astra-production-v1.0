# Upgrading to v1.5.0 (includes everything since v1.4.0)
Upload these files to the root of your GitHub repo (same names overwrite; the first three are new), committing directly to main:
astra_history.py, astra_backtest.py, astra_research.py, astra_bot.py, astra_config.py, README.md, test_research.py
Then: /status (v1.5.0), /data load 180 (wait for the "finished" message), /backtest 120 (several minutes on the free host).
NOTE: astra_bot.py here is the v1.4.2 file plus three small additions. If you did not upload v1.4.2 yet, also upload
astra_health.py, astra_ledger.py and astra_reconcile.py from the v1.4.2 package.
This build was tested on its own (13 tests: loader, engine, commands); the full suite could not be re-run because my working copy was reset.
