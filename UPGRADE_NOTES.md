# Upgrading to v1.3.0
Upload ALL files in this zip to the root of your GitHub repo, choosing "Commit directly to the main branch".
Your database upgrades itself (new tables); nothing is lost. Environment variables stay the same.
After Render restarts: send /status (it should say v1.3.0), then /account and /equity.
The ledger starts from what the Bybit account holds at that moment (the "opening balance"). Earlier trades stay in
/report and /strategies; the ledger covers everything from the upgrade onward.
If /reconcile lists a coin you did not trade with Astra, that is exactly what the new check is for: send /accept to see it,
then /accept confirm <reason> once you are sure it is yours.
