"""Layer 10b: one-tap data export, so the full decision record can be analysed offline."""
import csv
import io
import time
import zipfile

README = """ASTRA data export
decisions.csv  - one row per coin per closed 1h candle: market features + the HYPOTHETICAL triple-barrier outcome
                 (entry at close, stop 1.5xATR, target 2R, 48h horizon; outcome = target | stop | time).
signals.csv    - every strategy verdict (accepted or rejected, with reason), linked by decision_id.
trades.csv     - REAL (demo or simulated) trades only. Never mix with the hypothetical outcomes above.
orders.csv     - order lifecycle: requested vs filled, fees, slippage %, latency.
risk_events.csv, portfolio.csv - every risk intervention and hourly portfolio state.
"""


def _csv(conn, sql):
    cur = conn.execute(sql)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in cur.description])
    w.writerows(cur.fetchall())
    return buf.getvalue()


def build_export(conn):
    files = {
        "decisions.csv": "SELECT d.*, o.status AS outcome_status, o.outcome, o.bars_to_hit, o.mfe_r, o.mae_r, o.final_r, "
                         "o.risk_pct FROM decision_points d LEFT JOIN signal_outcomes o ON o.decision_id=d.id ORDER BY d.id",
        "signals.csv": "SELECT * FROM signals ORDER BY id",
        "trades.csv": "SELECT * FROM trades ORDER BY id",
        "orders.csv": "SELECT * FROM execution_orders ORDER BY id",
        "risk_events.csv": "SELECT * FROM risk_events ORDER BY id",
        "portfolio.csv": "SELECT * FROM portfolio_snapshots ORDER BY id",
        "receipts.csv": "SELECT * FROM decision_receipts ORDER BY id",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README)
        for name, sql in files.items():
            z.writestr(name, _csv(conn, sql))
    return "astra-data-%s.zip" % time.strftime("%Y%m%d-%H%M", time.gmtime()), buf.getvalue()
