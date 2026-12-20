# ASTRA v1.6.1 - Research Edition (demo only)

Trades four strategies on live prices, controlled from Telegram. **Live trading does not exist in this
code**: the exchange client is hard-wired to Bybit's *demo* server, and startup refuses any setting that
allows live trading or withdrawals.

## Files (upload ALL of them to the root of your GitHub repo, no folders)
main.py, astra_*.py (24 files), config.yaml, requirements.txt, render.yaml, Procfile, README.md,
test_astra.py. (.gitignore and .env.example are hidden files: optional, skip them if your file picker cannot see them.)

## Deploy free on Render (from a phone)
1. **GitHub**: Chrome > github.com > menu > *Desktop site* > your repo > *Add file* > *Upload files*.
   Select every file (not the zip) > *Commit changes*.
2. **Render**: render.com > sign up with GitHub > *New +* > *Web Service* > pick the repo.
   - Region: **Frankfurt** (or Singapore). Not a US region - Bybit blocks US servers.
   - Instance type: **Free**
   - Build command: `pip install -r requirements.txt`
   - Start command: `python main.py`
   - Advanced > Health Check Path: `/healthz`
   - Environment variables: `TELEGRAM_BOT_TOKEN` = your token, `PYTHON_VERSION` = `3.11.9`
3. **Stop it sleeping**: Render's free service sleeps after 15 minutes with no web traffic. Astra pings
   itself, and you should also add a free monitor at uptimerobot.com: *HTTP(s)* monitor, URL
   `https://<your-service>.onrender.com/healthz`, every 5 minutes.
4. Open your bot in Telegram: it says "ASTRA is online". Send `/status`.

## Your data survives restarts
Free hosts wipe their disk on every restart. Astra sends its database to your Telegram chat and pins it
(after every trade and every 3 hours). On a fresh start it restores the pinned copy. **Do not unpin or
delete that file.** `/backup` forces one. `/status` shows the time of the last backup.

## Switch to the Bybit demo account
1. Bybit: switch to *Demo Trading* > hover your avatar > *API* > create a key (trading permission only).
2. Render > Environment: add `BYBIT_DEMO_API_KEY`, `BYBIT_DEMO_API_SECRET`, and `ASTRA_ENV` = `exchange_demo`.
3. After it restarts, send `/fund 10000` (adds demo USDT), then `/status` should say "Bybit demo account".
Simulation and demo results are kept separate in `/report` and `/strategies`.

## Commands
/status /auto on|off /mode /watchlist /watch add SOL /signals /positions /close SOL /report
/menu /status /positions /signals /risk /drawdown /performance /strategies /regime /rejected /insights /chart /export /health /models /verify /reconcile /confirmaccount /backup /testtrade /fund /stop(/kill) /resume

## What v1.6.1 fixes
- The assistant's AI calls now send a proper User-Agent (Groq and others sit behind a firewall that rejects Python's default one), and
  a failed call now says WHY in plain words, with the key hidden.
- **`/llm`** tests the AI connection and shows the exact error plus a fix hint; **`/llm models`** lists the model names your key can use.

## What v1.6.0 added
- **ASTRA assistant** (`/ask <question>`, or just type a normal message): answers in plain words about Astra's own live numbers.
  It is READ-ONLY: it runs Astra's report commands, then optionally a free AI model explains them. It cannot trade, change limits,
  touch keys or edit records. Without a model key it returns the numbers themselves, which costs nothing and always works.
  To add a free model, set Render environment variables (names change often; check the provider's console):
    Groq:        ASTRA_LLM_KEY=<key>  ASTRA_LLM_BASE_URL=https://api.groq.com/openai/v1  ASTRA_LLM_MODEL=<a current free model>
    Gemini:      ASTRA_LLM_PROVIDER=gemini  ASTRA_LLM_KEY=<key>  ASTRA_LLM_MODEL=gemini-2.5-flash
    OpenRouter:  ASTRA_LLM_BASE_URL=https://openrouter.ai/api/v1  ASTRA_LLM_KEY=<key>  ASTRA_LLM_MODEL=<a model ending in :free>
  A second provider (fallback) uses ASTRA_LLM2_KEY / _PROVIDER / _BASE_URL / _MODEL. ASTRA_LLM_PER_HOUR (default 20) protects free limits.
  Privacy: only Astra's report text (balances, P&L, signals) is sent, never keys. Free tiers may use prompts for training; skip a key if that matters.
- `/data load` now accepts up to 3000 days (about 8 years, where a market existed), so research can cover bull and bear markets.

## What v1.5.1 added
- **Regime gate** (`/gate`): Astra only buys, so it now refuses any accepted signal unless the 4h market regime is allowed
  (default: uptrend only). Reason: a 120-day, 1,824-trade backtest was about break-even in uptrends and clearly negative in
  ranges and downtrends; the last 60 days (4% uptrend) lost 0.52R per trade. `/gate uptrend,range` widens it, `/gate off` removes it.
  Refusals appear in `/signals` as "regime gate: ...". This stops the bleeding; it does not by itself create an edge.
- **`/data export`**: sends the stored candles as a zip (one CSV per coin) for offline research.

## What v1.5.0 added
- **Free history**: `/data load 180` downloads up to 2 years of hourly candles for your coins straight from Bybit's public API
  (resumable, rate-limit friendly). Stored in a separate `history.db`, never in the Telegram backup. `/data` shows what is stored.
- **`/backtest 120`**: replays each strategy bar by bar over that history using closed candles only, 0.10% fees and 0.04% slippage
  per side, one position per coin, results in R (fees included in the planned loss). Reports win rate with a 95% range, expectancy,
  profit factor, drawdown, results per quarter of the period and per market regime, plus a blind-entry yardstick. Sends every
  simulated trade as a CSV. Hypothetical, never mixed with real trades.
- The free Render disk is wiped on restarts, so history.db may need `/data load` again after one.

## What v1.4.2 added
- **Watchdog**: `/healthz` now returns a FAILURE (503) if Astra's main loop has been silent for 10 minutes, so Render restarts a
  stuck Astra and UptimeRobot flags it. (It cannot wake a sleeping free service: that is what the UptimeRobot ping is for.)

## What v1.4.1 fixed
- A wallet-vs-ledger difference worth under 50 cents (for example 3 billionths of a BTC) is rounding noise and no longer
  triggers a notice or shows up in `/accept`.

## What v1.4.0 added
- **`/screen`**: ranks Bybit spot USDT markets by 24h turnover with tight spreads, from Bybit's OWN data (stablecoins, leveraged
  tokens and non-trading pairs excluded). A snapshot, not a recommendation.
- **Shadow coins** (`/shadow add HYPE`): watched and recorded like any coin (decisions, signals, hypothetical outcomes) but
  NEVER traded. Promote a coin to trading only after weeks of data. Existing trading coins are unchanged.
- **`/coin LINK 4000`**: walks Bybit's order book for a $ order and reports spread, slippage and depth.
- **Data-freshness gate**: no decision if the newest finished 1h candle is over about 95 minutes old.
- **Bybit-only execution data**: with a Bybit demo account, signals are refused while prices come from the fallback exchange.
- **Decision receipt** for every order decision (passed or refused): strategy, numbers, limits, data source, code version.
  Included in `/export` as receipts.csv.
- **`/execution`** (slippage, fees, fill time, rejects), **`/incidents`** (restarts, stops, mismatches) and a **daily audit**
  message each morning (UTC).

## What v1.3.3 added
- **Tradable now** (`/tradable`, also in /status, /account, /menu): the smaller of free USDT and the room left under the
  80% exposure cap - the amount Astra can actually put into a new trade.
- **Fee-aware sizing** (`fee_aware_sizing`, on by default): the planned loss at the stop now INCLUDES round-trip fees, so
  a stop-out lands near the 0.5% budget instead of above it. Order messages show the planned loss before and after fees.
  A real loss can still exceed it if the price jumps past the stop before Astra's next one-minute check.
- **`/baseline`**: shows or corrects the 'started with' amount. A figure recorded after trading began inflates the
  'unexplained' number; the change is logged in /audit.
- `/account` separates real holdings from dust coins worth cents.

## What v1.3.2 added
- **Lost-fill fix.** Astra now waits about 40 seconds for a fill (it used to give up after about 10), falls back to Bybit's
  order summary, and looks orders up in the order history too. If a fill still cannot be confirmed, the order is kept as
  *pending*: Astra keeps checking, records it by itself when Bybit shows it, and resumes trading. A pending sell is never
  repeated.
- **`/adopt`**: takes over coins Astra bought but never recorded (matched to what the wallet holds), using the stop and
  target Astra had chosen. `/adopt` previews, `/adopt confirm` adopts. Astra then exits them like any trade.
- `/history` now lists orders, and no longer hides an unrecorded buy next to a recorded one.

## What v1.3.1 added
- `/history DOGE` reads Bybit's own fills for a coin (last 3-7 days) and marks each one as placed by Astra or not, and
  recorded in Astra's database or not. It answers "where did this coin come from?" from Bybit's records, not Astra's.

## What v1.3.0 added
- **Cash-aware sizing**: Spot cannot borrow, so an order can only use FREE USDT. Astra now sizes each trade to the free
  cash (and an 80% total-exposure cap), scales a trade down if cash is short, skips it if less than half would fit, and
  never sends an order the account cannot pay for. Skips are recorded; the chat gets at most one notice an hour.
  (This fixes the repeated "Bybit error 170131: Insufficient balance".)
- **Append-only ledger**: every buy, sell, fee, deposit and correction is a balanced entry; the database refuses edits
  and deletes. `/ledger` shows the latest transactions.
- **Fills stored once** by exchange execution id, so replays and restarts can never create duplicates.
- **Wallet vs ledger check**: anything in the Bybit wallet that Astra's records do not explain is reported, never
  silently changed. `/accept` shows it and `/accept confirm <reason>` records an audited adjustment.
- **Equity explained**: `/equity` splits the change into realised, unrealised (after entry fees), Bybit-vs-Astra price
  source, coins Astra did not trade, and what is still unexplained. `/balances`, `/pnl`, `/fees`, `/account`, `/audit`
  and `/funnel` (decisions -> verdicts -> trades) answer the rest. Status now shows free USDT and coins held outside
  Astra's trades.

## What v1.2.0 added
- **Button dashboard**: `/menu` opens an inline-button panel (status, positions, signals, risk, strategies, regime,
  charts, auto on/off, stop/resume, health, verify, reconcile, backup, export). Buttons edit the same message.
- **Charts** (Pillow): equity curve, drawdown and per-strategy profit as images in Telegram (`/chart equity`).
- **Every decision recorded**: one row per coin per closed hour with the market regime (ADX trend strength,
  volatility percentile, 4h trend, RSI, MACD, VWAP and EMA distance, volume ratio, BTC correlation) plus
  every strategy verdict linked to it, every order (requested vs filled, fees, slippage, latency), every risk
  intervention, hourly portfolio snapshots and the strategy version in force.
- **Hypothetical outcomes** (triple-barrier labelling): each decision is judged 48 hours later - did a 1.5xATR stop
  or a 2R target come first? Kept in separate tables, never mixed with real trade results. `/rejected` shows what
  rejected signals would have done; `/insights` looks for conditions that stand apart from break-even.
  Hourly decisions overlap, so certainty is judged on independent 48-hour windows, not raw rows.
- **`/export`** sends a zip of all the data (CSV) so it can be analysed offline.
- **More risk control**: weekly loss limit (5%), pause after 3 losses in a row (6h), max-drawdown kill-switch (10%).
- **Better statistics**: win-rate confidence range, expectancy in R, SQN.
- **Fixes**: `/testtrade` orders no longer raise a false reconciliation alert; reconciliation alerts no longer repeat
  when only an amount changes.

## What v1.1.0 added
- **Account verification** (`/verify`): before any order, Astra proves the key works on Bybit's demo server, can
  trade Spot, is not read-only, has no withdrawal permission, and belongs to the same account as before (the
  account ID is remembered; a change stops trading until you send `/confirmaccount`). Orders need a successful
  check within the last 10 minutes, otherwise Astra places none.
- **Reconciliation** (`/reconcile`, automatic every 5 minutes): compares the database with Bybit's wallet,
  open orders and the last 24h of executions. A critical mismatch stops new orders and alerts you.
  Spot trading has no "positions" or "trading stop" endpoints (those exist only for futures), so the spot
  equivalents are used.
- **Equity**: `/status` shows equity, the starting balance, realised and unrealised P&L and fees. Money added
  with `/fund` after the first balance is not counted as profit.
- **Risk** (`/risk`): 0.5% per trade, reward:risk at least 1:2, up to 4 open trades, all open stops combined risk
  at most 2% of equity, daily loss limit 2%, leverage fixed at 1x (spot, no borrowing).
- **Alerts**: order submitted, order filled, stop-loss and take-profit armed, trade closed, connection lost and
  restored, daily loss limit reached, emergency stop, account or reconciliation problems.
- **Analytics** (`/strategies`, `/report`): per strategy win rate, average win and loss, profit factor, net after
  fees, max drawdown and rejected signals, with a warning until a strategy has 30+ trades.

## Known limits (read these)
- Stop-loss and take-profit are "armed" inside Astra and checked every minute; they are not resting orders on
  Bybit. Spot has no position-level stop endpoint, and exchange-side spot conditional orders have not been
  tested against Bybit demo yet.
- With tight stops, 4 open trades can need more cash than the account has (no leverage); Astra then skips the trade.
- Free hosting is best-effort: it can restart at any time. The pinned backup protects your records,
  but a restart can delay a trade by about a minute.
- In demo mode, stops and targets are watched by Astra (checked every minute), not placed as resting orders
  on Bybit. If Astra is down, open positions are unprotected until it is back.
- The Bybit order flow was written from Bybit's documentation and tested against a simulated exchange,
  not the real demo server. The first real orders are the real test: watch the first few closely.
- Market data comes from Bybit; if that is unreachable it falls back to Binance's public feed (prices are
  very close but not identical).
- Profit is not guaranteed. The 90-day record (`/report`, `/strategies`) is how you find out whether a
  strategy has an edge, and which ones to switch off.

## Tests
`python -m unittest -v test_astra` - 144 offline tests (strategies, risk, brokers, backup, bot commands).
