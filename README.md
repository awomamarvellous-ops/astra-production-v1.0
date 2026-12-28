# ASTRA v1.22.0 - demo only, spot only

A Telegram-controlled research bot for a Bybit **demo** account. It has no live trading and no leverage.
**No strategy in it has a proven edge.** In testing, the four strategies it trades lost money after costs.

## Upgrade from your phone
1. Send `/status`. Note that no orders are pending and no backtest is running. Send `/backup`.
2. Extract the ZIP. In Chrome open your GitHub repository (Desktop site) > Add file > Upload files > select every file > Commit.
   Hidden files (.env.example, .gitignore) are optional. There are no folders.
3. If you changed settings in config.yaml, make the same changes in the new one before uploading.
4. After Render redeploys, send: `/status` (v1.22.0), `/positions`, `/reconcile`, `/incidents`.

## First install
Render > New > Web Service > your repository. Region Frankfurt or Singapore (not US). Build `pip install -r requirements.txt`,
start `python main.py`, health check `/healthz`. Set `TELEGRAM_BOT_TOKEN` and `PYTHON_VERSION=3.11.9`. For the Bybit demo
account also set `ASTRA_ENV=exchange_demo`, `BYBIT_DEMO_API_KEY`, `BYBIT_DEMO_API_SECRET`. Set `ASTRA_OWNER_ID` to your
Telegram id. Add an uptime monitor on `https://<service>.onrender.com/healthz` so the free host does not sleep.

## Recovery
**Positions.** Stops and targets rest on Bybit (`/protect` shows them). If Astra is offline, one can fill while the other stays
open: check the Bybit app and cancel any leftover order.

**"starting STOPPED" after a restart** (the backup could not be restored):
1. In your Telegram chat, find the newest good `astra-backup-...` file from before the problem and pin it (unpin others).
2. In Render choose Manual Deploy, which starts with an empty disk.
3. Check `/positions` and `/reconcile` before sending `/resume`. Do not send `/resume` first: it lets the empty database
   replace your backup.

**Unrecorded coins:** `/reconcile`, then `/adopt` to preview and `/adopt confirm`.

**Unresolved order:** Astra keeps checking and records it itself. Check the Bybit app before doing anything by hand.

**Roll back:** upload the previous version's files. Older versions cannot read a compressed backup (.db.gz, used only above
8 MB), and count partial sells as separate trades. Database changes only add tables and columns.

**History lost after a restart:** `/data load all` again.

## Everyday commands
Buttons stay under the chat; send `/menu` if you do not see them.

`/menu` `/status` `/positions` `/risk` `/stop` `/resume` `/backup` `/incidents`

`/stop` and `/kill` work at any age. `/resume` and `/close` ask for a confirmation tap. Other trading commands expire after 60
seconds. `/protect off` also needs a confirmation tap. `/testtrade` is disabled.
Research, none of which places an order: `/conditions` `/research` `/exits` `/ml` `/backtest all` `/portfolio all`
Questions: `/ask ...` `/code ...`. Full list: `/help`.

## Settings
config.yaml (risk limits, watchlist, spread and slippage limits, optional correlation limit). `/auto off` stops new
automatic entries; open positions are still watched. Optional AI for Botler: `ASTRA_LLM_KEY`, `ASTRA_LLM_BASE_URL`,
`ASTRA_LLM_MODEL`; source code is sent to it only with `ASTRA_LLM_SHARE_CODE=1`.

## Tests and research
`python -m unittest discover` runs 343 offline tests. Research scripts need research_requirements.txt and candle history
(`/data export`); they are not needed to run the bot. See PROGRAMME.md, ARCHITECTURE.md, EVALUATION.md and STAGE*_REPORT.md.
Older version notes are in HISTORY.md.

## Not built or not proven
- Bybit stop and target orders have been tested only against a stand-in, not against real Bybit demo.
- A crash between saving a trade and writing its ledger entry is not repaired automatically.
- No 1 to 30 minute history, order-flow data, or live adaptive exits. Exit and ML work only records what it would do.
- Partial fills and order-book depth are not simulated in backtests.
- The developer's tests used stand-ins for Bybit and Telegram. Partial fills and crash recovery have not been exercised
  against the real demo exchange.
- Forward tests (from 2026-12-26) have not finished.
