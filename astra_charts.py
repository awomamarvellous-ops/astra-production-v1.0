"""Layer 10a: small PNG charts for Telegram (needs Pillow; Astra still runs without it)."""
import io

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:           # charts simply become unavailable
    Image = None

BG, FG, GRID = (17, 21, 29), (224, 230, 240), (47, 55, 70)
LINE, UP, DOWN, WARN = (88, 166, 255), (46, 204, 113), (231, 76, 60), (241, 196, 15)


def available():
    return Image is not None


def _canvas(w, h, title):
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    f = ImageFont.load_default()
    d.text((14, 12), title, fill=FG, font=f)
    return img, d, f


def _png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def line_chart(title, values, first_label="", last_label="", fmt="%.2f", color=LINE, w=760, h=400):
    if not available() or len(values) < 2:
        return None
    img, d, f = _canvas(w, h, title)
    left, right, top, bottom = 78, 24, 44, 44
    lo, hi = min(values), max(values)
    if hi == lo:
        pad = abs(hi) * 0.01 or 1.0
        lo, hi = lo - pad, hi + pad
    for i in range(5):
        y = top + (h - top - bottom) * i / 4
        d.line((left, y, w - right, y), fill=GRID)
        d.text((8, y - 5), fmt % (hi - (hi - lo) * i / 4), fill=FG, font=f)
    pts = [(left + (w - left - right) * i / (len(values) - 1), top + (h - top - bottom) * (hi - v) / (hi - lo))
           for i, v in enumerate(values)]
    d.line(pts, fill=color, width=3)
    d.ellipse((pts[-1][0] - 4, pts[-1][1] - 4, pts[-1][0] + 4, pts[-1][1] + 4), fill=color)
    d.text((left, h - 28), first_label, fill=FG, font=f)
    d.text((w - right - 8 * len(last_label), h - 28), last_label, fill=FG, font=f)
    return _png(img)


def bar_chart(title, labels, values, w=760, h=400):
    if not available() or not labels:
        return None
    img, d, f = _canvas(w, h, title)
    left, right, top, bottom = 24, 24, 56, 64
    lo, hi = min(0.0, min(values)), max(0.0, max(values))
    if hi == lo:
        hi = lo + 1.0
    zero_y = top + (h - top - bottom) * hi / (hi - lo)
    d.line((left, zero_y, w - right, zero_y), fill=GRID)
    slot = (w - left - right) / len(labels)
    for i, (lab, v) in enumerate(zip(labels, values)):
        x0 = left + slot * i + slot * 0.18
        x1 = left + slot * (i + 1) - slot * 0.18
        y = top + (h - top - bottom) * (hi - v) / (hi - lo)
        d.rectangle((x0, min(y, zero_y), x1, max(y, zero_y)), fill=UP if v >= 0 else DOWN)
        d.text((x0, (y - 14) if v >= 0 else (y + 4)), "%+.2f" % v, fill=FG, font=f)
        d.text((x0, h - 40), lab[:14], fill=FG, font=f)
    return _png(img)


def _equity_series(conn, env):
    rows = conn.execute("SELECT ts, equity FROM portfolio_snapshots WHERE environment=? ORDER BY id", (env,)).fetchall()
    if len(rows) < 2:
        rows = conn.execute("SELECT ts, equity FROM equity_snapshots ORDER BY id").fetchall()
    return rows


def equity_chart(conn, env):
    rows = _equity_series(conn, env)
    if len(rows) < 2:
        return None
    vals = [r["equity"] for r in rows]
    return line_chart("ASTRA equity curve (%s)" % env, vals, rows[0]["ts"][5:16], rows[-1]["ts"][5:16], "$%.0f")


def drawdown_chart(conn, env):
    rows = _equity_series(conn, env)
    if len(rows) < 2:
        return None
    peak, dd = 0.0, []
    for r in rows:
        peak = max(peak, r["equity"])
        dd.append(-(peak - r["equity"]) / peak * 100 if peak else 0.0)
    return line_chart("ASTRA drawdown from peak (%)", dd, rows[0]["ts"][5:16], rows[-1]["ts"][5:16], "%.1f%%", color=DOWN)


def strategy_chart(conn, env, names):
    vals = []
    for n in names:
        vals.append(conn.execute("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE status='closed' AND environment=? "
                                 "AND COALESCE(strategy,'trend_momentum')=?", (env, n)).fetchone()[0])
    return bar_chart("Net P&L by strategy (closed trades, after fees)", names, vals)
