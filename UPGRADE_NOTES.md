# Upgrading to v1.6.0
Upload these files to the root of your GitHub repo (same names overwrite; astra_assistant.py is new), committing directly to main:
astra_assistant.py, astra_research.py, astra_bot.py, astra_config.py, README.md, test_assistant.py, test_research.py
Then: /status (v1.6.0), /ask how is astra doing. It works at once without any key. To add a free AI model, add the environment
variables listed in README.md in Render, then redeploy.
For research on more market regimes: /data load 3000 (several minutes), then /data export and upload the zip here.
Tested on their own: 10 assistant tests and 22 research tests. The full 144-test suite could not be re-run (my working copy was reset).
