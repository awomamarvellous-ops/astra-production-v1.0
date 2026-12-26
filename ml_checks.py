"""Sanity checks added AFTER the Stage 8 results (they can only weaken a pass, never create one).
    python ml_checks.py HISTORY_FOLDER BACKTEST_TRADES_CSV"""
import sys

from ml_train import *


def main(folder, csv_path):
    x, meta, _ = datasets(folder, csv_path)["candidates"]
    name = np.select([x["is_" + s] == 1 for s in ml.STRATEGIES["candidates"]], ml.STRATEGIES["candidates"], default="")
    rows, rng = [], np.random.default_rng(7)
    for kind in ("logistic", "ridge", "forest", "boosting"):
        kept, pool = [], []
        for a, z in zip(BLOCKS[:-1], BLOCKS[1:]):
            test, score, cut = block(kind, x, meta, a, z)
            t = meta[test].assign(strategy=name[test], keep=score >= cut)
            kept.append(t[t.keep])
            pool.append(t)
        k, p = pd.concat(kept), pd.concat(pool)
        cells = p.assign(block=p.when.dt.year.astype(str) + (p.when.dt.month > 6).astype(str))
        groups = [(g.r.to_numpy(), int(g.keep.sum())) for _, g in cells.groupby(["strategy", "block"])]
        luck = np.array([sum(rng.choice(r, n, replace=False).sum() for r, n in groups if n) / len(k) for _ in range(5000)])
        top = k.r.quantile(0.95)
        rows.append(dict(model=kind, kept=k.r.mean(), random_same_mix=luck.mean(), p_luck=float((luck >= k.r.mean()).mean()),
                         kept_without_best5=k.r[k.r <= top].mean(), all_without_best5=p.r[p.r <= p.r.quantile(0.95)].mean()))
        print(kind, "by strategy (all -> kept):", {s: (round(float(g.r.mean()), 2), round(float(g.r[g.keep].mean()), 2), int(g.keep.sum()))
                                                    for s, g in p.groupby("strategy")})
    out = pd.DataFrame(rows)
    out.to_csv("ml_checks.csv", index=False)
    print(out.round(3).to_string(index=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
