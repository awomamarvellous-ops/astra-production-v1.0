# Upgrading to v1.4.2 (includes v1.4.1)
Upload these files to the root of your GitHub repo (same names overwrite), committing directly to main:
astra_health.py, astra_bot.py, astra_config.py, astra_ledger.py, astra_reconcile.py, README.md, test_astra.py
After Render redeploys: /status (v1.4.2). In UptimeRobot keep the monitor on your /healthz address (every 5 minutes);
it now turns red if Astra freezes, and Render restarts it.
Note: this build was checked by compiling every changed file and running the new watchdog tests on their own; the
full 144-test suite could not be re-run because the working copy of the project was reset.
