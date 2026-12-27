"""Layer 3: SQLite persistence. Every signal (taken or rejected) and trade is stored."""
import astra_intents
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    strategy TEXT DEFAULT 'trend_momentum',
    score REAL NOT NULL,
    entry REAL, stop_loss REAL, take_profit REAL, risk_reward REAL,
    market_regime TEXT,
    reasoning TEXT,
    status TEXT NOT NULL,
    reject_reason TEXT
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER,
    symbol TEXT NOT NULL,
    environment TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    strategy TEXT DEFAULT 'trend_momentum',
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    take_profit REAL NOT NULL,
    expected_entry REAL,
    opened_at TEXT NOT NULL DEFAULT (datetime('now')),
    exit_price REAL,
    closed_at TEXT,
    exit_reason TEXT,
    fees REAL DEFAULT 0,
    slippage REAL DEFAULT 0,
    pnl REAL,
    r_multiple REAL,
    status TEXT NOT NULL DEFAULT 'open',
    entry_order_id TEXT,
    exit_order_id TEXT
);
CREATE TABLE IF NOT EXISTS equity_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    equity REAL NOT NULL,
    open_trades INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS decision_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    symbol TEXT NOT NULL,
    candle_time INTEGER NOT NULL,
    price REAL NOT NULL,
    atr REAL,
    strategy_version TEXT,
    regime TEXT, volatility TEXT, trend_4h TEXT,
    adx_1h REAL, adx_4h REAL, rsi_1h REAL, macd_hist REAL,
    atr_pct REAL, atr_percentile REAL, ema20_dist REAL, ema50_dist REAL, vwap_dist REAL,
    volume_ratio REAL, btc_corr REAL, hour_utc INTEGER,
    UNIQUE(symbol, candle_time)
);
CREATE TABLE IF NOT EXISTS signal_outcomes (
    decision_id INTEGER PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    entry REAL, stop REAL, target REAL, risk_pct REAL, rr REAL, horizon_bars INTEGER,
    outcome TEXT, bars_to_hit INTEGER, mfe_r REAL, mae_r REAL, final_r REAL, resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS execution_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT, trade_id INTEGER, symbol TEXT, side TEXT, strategy TEXT,
    requested_qty REAL, requested_price REAL, filled_qty REAL, avg_price REAL, fee REAL,
    slippage_pct REAL, latency_ms INTEGER, status TEXT, order_id TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS risk_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT, kind TEXT, symbol TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT, equity REAL, open_trades INTEGER, open_risk REAL, exposure REAL,
    realised_today REAL, drawdown_pct REAL
);
CREATE TABLE IF NOT EXISTS model_versions (
    version TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    params TEXT
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS exchange_fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT NOT NULL, exec_id TEXT NOT NULL, order_id TEXT, link_id TEXT,
    symbol TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL,
    fee REAL DEFAULT 0, fee_coin TEXT, exec_time INTEGER, trade_id INTEGER,
    UNIQUE(environment, exec_id)
);
CREATE TABLE IF NOT EXISTS ledger_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT NOT NULL, tx_id TEXT NOT NULL, event TEXT NOT NULL,
    asset TEXT NOT NULL, qty REAL NOT NULL, usd_value REAL NOT NULL,
    trade_id INTEGER, order_id TEXT, exec_id TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS idx_ledger_tx ON ledger_entries(tx_id);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON ledger_entries
BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger_entries
BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;
CREATE TABLE IF NOT EXISTS asset_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT NOT NULL, asset TEXT NOT NULL, qty REAL, price_usd REAL, value_usd REAL
);
CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT NOT NULL, status TEXT NOT NULL, critical INTEGER, warnings INTEGER,
    summary TEXT, issues TEXT
);
CREATE TABLE IF NOT EXISTS account_adjustments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT NOT NULL, asset TEXT NOT NULL, qty REAL, usd_value REAL, reason TEXT, tx_id TEXT, run_id INTEGER
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS decision_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    environment TEXT, signal_id INTEGER, symbol TEXT, strategy TEXT,
    passed INTEGER, price_source TEXT, detail TEXT
);
"""


PROTECTION_SCHEMA = """CREATE TABLE IF NOT EXISTS protection(id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL,
    environment TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL, link TEXT NOT NULL UNIQUE, order_id TEXT,
    trigger REAL NOT NULL, qty REAL NOT NULL, status TEXT NOT NULL, note TEXT, created REAL, updated REAL)"""

RESEARCH_SCHEMA = (          # Stage 6: research records only, never joined to real trades
    """CREATE TABLE IF NOT EXISTS regime_history(scope TEXT NOT NULL, timeframe TEXT NOT NULL, bar_time INTEGER NOT NULL,
       version TEXT NOT NULL, label TEXT NOT NULL, data_ok INTEGER NOT NULL, record_json TEXT NOT NULL, explanation TEXT,
       classified_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(scope, timeframe, bar_time, version))""",
    """CREATE TABLE IF NOT EXISTS research_signals(id INTEGER PRIMARY KEY, strategy TEXT NOT NULL, version TEXT NOT NULL,
       symbol TEXT NOT NULL, timeframe TEXT NOT NULL, signal_time INTEGER NOT NULL, ref_price REAL NOT NULL, entry REAL NOT NULL,
       stop REAL NOT NULL, regime_json TEXT, features_json TEXT, portfolio_ok INTEGER NOT NULL, portfolio_reason TEXT,
       qty REAL NOT NULL DEFAULT 0, late INTEGER NOT NULL DEFAULT 0, data_ok INTEGER NOT NULL DEFAULT 1,
       status TEXT NOT NULL DEFAULT 'open', level REAL NOT NULL, peak REAL NOT NULL, exit_next INTEGER NOT NULL DEFAULT 0,
       last_bar INTEGER NOT NULL, bars_held INTEGER NOT NULL DEFAULT 0, mfe_r REAL NOT NULL DEFAULT 0,
       mae_r REAL NOT NULL DEFAULT 0, exit_time INTEGER, exit_price REAL, exit_reason TEXT, r REAL,
       created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(strategy, version, symbol, signal_time))""",
    """CREATE TABLE IF NOT EXISTS exit_shadow(trade_id INTEGER NOT NULL, method TEXT NOT NULL, symbol TEXT NOT NULL,
       status TEXT NOT NULL, reason TEXT, stop REAL, price REAL, r REAL, half INTEGER, data_ok INTEGER NOT NULL DEFAULT 1,
       updated_at TEXT, PRIMARY KEY(trade_id, method))""",
    """CREATE TABLE IF NOT EXISTS ml_predictions(dataset TEXT NOT NULL, ref_id INTEGER NOT NULL, model_version TEXT NOT NULL,
       signal_time INTEGER NOT NULL, probability REAL NOT NULL, would_keep INTEGER NOT NULL, features_json TEXT,
       created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(dataset, ref_id, model_version))""")


def connect(db_path):
    folder = os.path.dirname(db_path)
    if folder and db_path != ":memory:":
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    if db_path != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.execute(astra_intents.SCHEMA)
    conn.execute(PROTECTION_SCHEMA)
    conn.execute("CREATE TABLE IF NOT EXISTS demotest(id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, kind TEXT NOT NULL, "
                 "status TEXT NOT NULL, token TEXT, trade_id INTEGER, link TEXT, created REAL NOT NULL, data TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS demotest_events(session INTEGER NOT NULL, at REAL NOT NULL, text TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS recovery_checkpoint(environment TEXT NOT NULL, symbol TEXT NOT NULL, "
                 "scanned_to INTEGER NOT NULL, PRIMARY KEY(environment, symbol))")
    conn.execute("CREATE TABLE IF NOT EXISTS recovery_orders(environment TEXT NOT NULL, order_id TEXT NOT NULL, symbol TEXT, "
                 "category TEXT NOT NULL, detail TEXT, updated REAL, PRIMARY KEY(environment, order_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS handled_commands(key TEXT PRIMARY KEY, at REAL NOT NULL)")
    for statement in RESEARCH_SCHEMA:
        conn.execute(statement)
    wanted = {"signals": [("strategy", "TEXT DEFAULT 'trend_momentum'"), ("decision_id", "INTEGER")],
              "trades": [("strategy", "TEXT DEFAULT 'trend_momentum'"), ("entry_order_id", "TEXT"),
                         ("exit_order_id", "TEXT"), ("parent_id", "INTEGER")]}
    for table, columns in wanted.items():   # migrate databases created by earlier versions
        have = [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)]
        for col, decl in columns:
            if col not in have:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))
    # one row per finished POSITION: partial sells (parent_id set) are folded back into the trade they came from
    conn.execute(
        "CREATE VIEW IF NOT EXISTS closed_positions AS SELECT COALESCE(t.parent_id, t.id) AS id, t.environment AS environment, "
        "MAX(t.strategy) AS strategy, SUM(t.pnl) AS pnl, SUM(t.fees) AS fees, MAX(t.closed_at) AS closed_at, "
        "CASE WHEN COUNT(*) = 1 THEN MAX(t.r_multiple) WHEN SUM(t.qty * (t.entry_price - t.stop_loss)) > 0 THEN SUM(t.pnl) / SUM(t.qty * (t.entry_price - t.stop_loss)) "
        "ELSE 0.0 END AS r_multiple FROM trades t WHERE t.status='closed' AND NOT EXISTS (SELECT 1 FROM trades p "
        "WHERE p.id = t.parent_id AND p.status='open') GROUP BY COALESCE(t.parent_id, t.id), t.environment")
    conn.commit()
    return conn


def get_state(conn, key, default=None):
    row = conn.execute("SELECT value FROM runtime_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(conn, key, value):
    conn.execute(
        "INSERT INTO runtime_state(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    conn.commit()
