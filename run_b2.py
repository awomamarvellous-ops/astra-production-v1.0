"""Open this file in Pydroid 3 and press the Run button. Public BTC candles only: no API keys, no orders, bot untouched."""
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SYMBOL, INTERVAL, HOURS = "BTC/USDT", "1h", 2160          # 90 days


def main(root=os.path.join(HERE, "astra-data"), get=None):
    lines = ["ASTRA B2 check, Python %s" % sys.version.split()[0]]
    try:
        import astra_store as st
        lines.append("requests: %d" % st.backfill(root, SYMBOL, INTERVAL, HOURS, get=get or st.bybit_get))
        problems = st.verify(root)
        lines.append("verify: %s" % ("; ".join(problems) or "OK"))
        first, second = st.rebuild(root), st.rebuild(root)
        lines.append("checksum: %s" % first)
        lines.append("second rebuild matches: %s" % (first == second))
        day = lambda ms: time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000))
        for r in st.coverage(root):
            lines.append("%s %s: %d bars, %s to %s UTC, %d missing" % (
                r["symbol"], r["interval"], r["bars"], day(r["first"]), day(r["last"]), r["missing"]))
        import astra_quality as q
        lines += q.lines(q.scorecard(root))
        lines.append("RESULT: finished")
    except ModuleNotFoundError as exc:
        lines.append("RESULT: FAILED. Missing %s. In Pydroid: menu > Pip > install pyyaml, and keep all ZIP files together." % exc.name)
    except Exception:
        lines += ["RESULT: FAILED", traceback.format_exc()]
    report = "\n".join(lines)
    print(report)
    with open(os.path.join(HERE, "b2_result.txt"), "w") as fh:
        fh.write(report + "\n")
    return report


if __name__ == "__main__":
    main()
