# Upgrading to v1.6.1
Upload these files to the root of your GitHub repo (same names overwrite), committing directly to main:
astra_assistant.py, astra_bot.py, astra_config.py, README.md, test_assistant.py
After Render redeploys: /status (v1.6.1), then /llm (it tests the connection and explains any error),
then /llm models (copy a model name into ASTRA_LLM_MODEL in Render if the current one is rejected).
Tested on its own: 14 assistant tests. The full suite could not be re-run (my working copy was reset).
