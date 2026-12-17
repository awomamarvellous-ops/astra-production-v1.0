# Upgrading to v1.5.1
Upload these files to the root of your GitHub repo (same names overwrite; astra_gate.py is new), committing directly to main:
astra_gate.py, astra_research.py, astra_bot.py, astra_config.py, README.md, test_research.py
Then: /status (v1.5.1), /gate (should say uptrend only), /strategy off pullback, /strategy off oversold_bounce.
For research: /data load 730 (about 2 years), wait for "finished", then /data export and upload the zip here.
This build was tested on its own (22 tests); the full suite could not be re-run because my working copy was reset.
