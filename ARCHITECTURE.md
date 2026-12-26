# ASTRA architecture and how to extend it (v1.14.0)

## Flow
Telegram (astra_bot, astra_ui, astra_tg) -> strategies (astra_strategies, astra_gate) -> risk limits (astra_risk) ->
broker (astra_brokers) -> Bybit demo spot (astra_exchange). Every order is first saved (astra_intents). Records live in SQLite
(astra_db) with an append-only ledger (astra_ledger) and Telegram backups (astra_backup).

Research and advice sit beside this flow and cannot place orders: astra_history, astra_backtest, astra_portfolio,
astra_research (backtests); astra_regime, astra_monitor (conditions, forward signals); astra_exits (exit shadow);
astra_ml (scores); astra_assistant and astra_knowledge (Botler).

## Position protection
In Bybit demo mode each open trade has a stop and a target resting on Bybit (astra_protect, spot conditional orders); the bot
records fills, cancels the other order and watches prices as a backup. Simulation mode only watches. Confirm with /protect.

## Safety boundary
Only astra_brokers sends orders, through the demo client, and only for spot. Research and Botler modules hold no broker and
tests check that trading modules do not read ML predictions.

## Adding a strategy
Write fn(symbol, candles_1h, candles_4h, config) returning astra_strategies.Signal, add it to STRATEGIES, and take it through
EVALUATION.md before it may trade: write rules first, test, then forward-test without orders.

## Adding a model
Put a logistic model in ml_models.json (features, mean, scale, coef, intercept, threshold, version). New feature names must be
produced by astra_ml.features. Other model types need their own scoring function in astra_ml.

## Adding an exchange
A demo exchange client must provide: market_order, find_order, executions, order_summary, instrument_rules, total_equity,
coin_balance, wallet_balances, open_orders, recent_executions. Order ids must be searchable by the bot's own link id, or crash
recovery cannot work. Guards in astra_guard and candle data sources are written for Bybit and need review too. Nothing here
supports leverage; that is separate, simulation-only research (stage 10).

## Botler
Plain questions are answered from report commands, settings, records, documents and code, with file and line. It is read-only.
With an AI key set, report text and documents go to that provider. Source code is not sent unless ASTRA_LLM_SHARE_CODE=1.
