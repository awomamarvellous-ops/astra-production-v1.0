"""Layer 9b: turns recorded decisions into evidence. Everything here is about HYPOTHETICAL outcomes
(what a baseline 1.5xATR stop / 2R target would have done), kept apart from real trade results."""
import re

from astra_data import FEE_ROUND_TRIP
from astra_stats import MIN_SAMPLE, wilson

REPORT_MIN_RESOLVED = 200


def normalize_reason(text):
    return re.sub(r"\b\d+(\.\d+)?\b(?![a-zA-Z])", "#", text or "unknown").strip()


def _net_r(row):
    fee_r = FEE_ROUND_TRIP / row["risk_pct"] if row["risk_pct"] else 0.0
    return (row["final_r"] or 0.0) - fee_r, fee_r


def independent_windows(rows):
    """Decisions made within one horizon of each other share the same future (and BTC, ETH, SOL move together),
    so hourly rows are NOT independent. Count how many non-overlapping time windows the group really covers."""
    times = sorted(r["candle_time"] for r in rows)
    horizon_ms = (rows[0]["horizon_bars"] or 48) * 3_600_000
    count, last = 0, None
    for t in times:
        if last is None or t - last >= horizon_ms:
            count += 1
            last = t
    return count


def _summarise(rows, rr):
    n = len(rows)
    n_ind = max(1, independent_windows(rows))
    targets = sum(1 for r in rows if r["outcome"] == "target")
    stops = sum(1 for r in rows if r["outcome"] == "stop")
    nets = [_net_r(r) for r in rows]
    fee_r = sum(f for _, f in nets) / n
    breakeven = (1 + fee_r) / (rr + 1)
    lo, hi = wilson(round(targets / n * n_ind), n_ind)          # uncertainty based on independent windows
    verdict = "too few to judge"
    if n_ind >= MIN_SAMPLE:
        verdict = "clearly above break-even" if lo > breakeven else "clearly below break-even" if hi < breakeven \
            else "not distinguishable from break-even"
    return {"n": n, "n_ind": n_ind, "target": targets / n, "stop": stops / n, "time": 1 - (targets + stops) / n,
            "expect_r": sum(x for x, _ in nets) / n, "breakeven": breakeven, "ci": (lo, hi), "verdict": verdict,
            "mfe": sum(r["mfe_r"] or 0 for r in rows) / n, "mae": sum(r["mae_r"] or 0 for r in rows) / n}


def resolved_count(conn):
    return conn.execute("SELECT COUNT(*) FROM signal_outcomes WHERE status='resolved'").fetchone()[0]


def rejection_report(conn, top=8):
    rows = conn.execute(
        "SELECT s.reject_reason AS reason, o.outcome, o.final_r, o.mfe_r, o.mae_r, o.risk_pct, o.rr, o.horizon_bars, d.candle_time "
        "FROM signals s JOIN signal_outcomes o ON o.decision_id = s.decision_id JOIN decision_points d ON d.id = o.decision_id "
        "WHERE s.status IN ('rejected','expired') AND o.status='resolved'").fetchall()
    if not rows:
        total = conn.execute("SELECT COUNT(*) FROM signals WHERE status IN ('rejected','expired')").fetchone()[0]
        return ("No rejected signal has a result yet (%d rejected so far). Each decision is judged 48 hours after it is made." % total)
    groups = {}
    for r in rows:
        groups.setdefault(normalize_reason(r["reason"]), []).append(r)
    ranked = sorted(groups.items(), key=lambda kv: -len(kv[1]))[:top]
    lines = ["Rejected signals - what WOULD have happened (hypothetical, before any real trade):"]
    for reason, rs in ranked:
        s = _summarise(rs, rs[0]["rr"] or 2.0)
        lines.append("- %s: %d cases (~%d independent), target first %.0f%% (needs %.0f%% to break even), stop first %.0f%%, "
                     "expectancy %+.2fR after fees -> %s" % (reason, s["n"], s["n_ind"], s["target"] * 100, s["breakeven"] * 100,
                                                            s["stop"] * 100, s["expect_r"], s["verdict"]))
    lines.append("Decisions within 48h of each other share the same future, so certainty is judged on independent windows, "
                 "not raw rows. A filter that rejects trades which would have lost is doing its job; only 'clearly above "
                 "break-even' hints a rule may be too strict.")
    return "\n".join(lines)


def _bucket(name, value):
    if value is None:
        return None
    if name == "rsi_1h":
        return "RSI<30" if value < 30 else "RSI 30-50" if value < 50 else "RSI 50-70" if value < 70 else "RSI>70"
    if name == "adx_4h":
        return "4h ADX<20 (range)" if value < 20 else "4h ADX 20-30" if value < 30 else "4h ADX>30 (strong)"
    if name == "hour_utc":
        return "hours %02d-%02d UTC" % (int(value) // 6 * 6, int(value) // 6 * 6 + 5)
    if name == "btc_corr":
        return "BTC corr<0.5" if value < 0.5 else "BTC corr 0.5-0.8" if value < 0.8 else "BTC corr>0.8"
    if name == "volume_ratio":
        return "volume<0.8x" if value < 0.8 else "volume 0.8-1.5x" if value < 1.5 else "volume>1.5x"
    return "%s=%s" % (name, value)


def insights_report(conn, top=8):
    rows = conn.execute(
        "SELECT d.*, o.outcome, o.final_r, o.mfe_r, o.mae_r, o.risk_pct, o.rr, o.horizon_bars FROM decision_points d "
        "JOIN signal_outcomes o ON o.decision_id=d.id WHERE o.status='resolved'").fetchall()
    n = len(rows)
    if n == 0:
        return "No decisions have a result yet. Astra records one decision per coin per hour and judges each after 48 hours."
    head = ["Data-driven insights from %d judged decisions (hypothetical baseline: 1.5xATR stop, 2R target)." % n]
    if n < REPORT_MIN_RESOLVED:
        head.append("Only %d so far - below %d, so treat everything below as a rough first look." % (n, REPORT_MIN_RESOLVED))
    findings = []
    for dim in ("regime", "volatility", "trend_4h", "rsi_1h", "adx_4h", "hour_utc", "btc_corr", "volume_ratio"):
        groups = {}
        for r in rows:
            label = _bucket(dim, r[dim]) if dim not in ("regime", "volatility", "trend_4h") else \
                (("%s=%s" % (dim, r[dim])) if r[dim] else None)
            if label:
                groups.setdefault(label, []).append(r)
        for label, rs in groups.items():
            if len(rs) < MIN_SAMPLE:
                continue
            s = _summarise(rs, rs[0]["rr"] or 2.0)
            if s["n_ind"] < MIN_SAMPLE:
                continue
            if s["verdict"].startswith("clearly"):
                findings.append((abs(s["expect_r"]), "- %s: %d cases (~%d independent), target first %.0f%% vs %.0f%% needed, expectancy %+.2fR -> %s"
                                 % (label, s["n"], s["n_ind"], s["target"] * 100, s["breakeven"] * 100, s["expect_r"], s["verdict"])))
    findings.sort(key=lambda x: -x[0])
    if findings:
        head += [f for _, f in findings[:top]]
    else:
        head.append("No condition stands clearly apart from break-even yet. A group needs %d+ INDEPENDENT 48-hour windows "
                    "(about %d days of data), because hourly decisions overlap." % (MIN_SAMPLE, MIN_SAMPLE * 2))
    head.append("Many conditions are tested at once, so some will look special by chance. These are hypotheses to test, "
                "not proof, and never reasons to change rules after a handful of trades.")
    return "\n".join(head)


def regime_report(conn, symbols):
    lines = []
    for sym in symbols:
        d = conn.execute("SELECT * FROM decision_points WHERE symbol=? ORDER BY candle_time DESC LIMIT 1", (sym,)).fetchone()
        if d:
            lines.append("%s: %s, %s volatility | 4h trend %s, ADX %s | RSI %s%s" % (
                sym.split("/")[0], d["regime"], d["volatility"], d["trend_4h"],
                "%.0f" % d["adx_4h"] if d["adx_4h"] is not None else "?",
                "%.0f" % d["rsi_1h"] if d["rsi_1h"] is not None else "?",
                (" | BTC corr %.2f" % d["btc_corr"]) if d["btc_corr"] is not None else ""))
    return "\n".join(lines) if lines else "No market snapshot yet. Astra takes one when a 1-hour candle closes."
