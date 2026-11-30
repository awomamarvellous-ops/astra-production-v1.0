# Upgrading to v1.2.0
Upload ALL files in this zip to the root of your GitHub repo (same names overwrite; new files are added).
requirements.txt now lists Pillow, so Render installs it on the next deploy (charts need it).
Your database upgrades itself (new tables and columns); nothing is lost. Environment variables stay the same.
After Render restarts: send /status (it should say v1.2.0), then /resume if trading is still stopped, then /menu.
The first insights need about two days of data: Astra judges each hourly decision 48 hours after it is made.
