"""Offline training and walk-forward evaluation (needs numpy, pandas, scikit-learn). Never runs inside the bot.
    python ml_train.py HISTORY_FOLDER BACKTEST_TRADES_CSV"""
import hashlib
import json
import sys

from lab import *
from regime_study import to_bars
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import astra_ml as ml

BLOCKS = pd.to_datetime(["2023-01-01", "2023-07-01", "2024-01-01", "2024-07-01", "2025-01-01", "2025-07-01"])
MODELS = ("logistic", "ridge", "forest", "boosting", "widest_stop")
SIX = pd.DateOffset(months=6)


def datasets(folder, csv_path):
    raw = load(folder)
    ctx = ml.context({s + "/USDT": {tf: to_bars(resample(d, tf)) for tf in ml.FRAMES} for s, d in raw.items()})
    live = pd.read_csv(csv_path)
    live = pd.DataFrame({"symbol": live.symbol, "strategy": live.strategy, "entry": live.entry, "stop": live.stop, "r": live.r,
                         "at": live.entry_time + 3_600_000, "closed": live.exit_time + 3_600_000})
    day, parts = daily_context(raw), []
    for name, tf in [("tsmom", "1d"), ("squeeze", "4h"), ("vol_breakout", "4h"), ("breakout", "4h")]:
        t, _ = run(raw, day, name, tf)
        ms = lambda c: c.values.astype("datetime64[ms]").astype("int64")
        step = {"4h": 14_400_000, "1d": 86_400_000}[tf]
        parts.append(pd.DataFrame({"symbol": t.symbol + "/USDT", "strategy": name, "entry": t.entry, "stop": t.stop, "r": t.r,
                                   "at": ms(t.entry_time), "closed": ms(t.exit_time) + step}))
    out = {}
    for key, t in (("live", live), ("candidates", pd.concat(parts))):
        rows = [ml.features(ctx, r.symbol, int(r.at), r.entry, r.stop, r.strategy, key) for r in t.itertuples()]
        keep = [i for i, v in enumerate(rows) if v]
        x = pd.DataFrame([rows[i] for i in keep])
        meta = t.iloc[keep][["r", "at", "closed"]].reset_index(drop=True)
        meta["when"], meta["done"] = pd.to_datetime(meta["at"], unit="ms"), pd.to_datetime(meta["closed"], unit="ms")
        order = meta["when"].argsort(kind="stable")
        out[key] = (x.iloc[order].reset_index(drop=True), meta.iloc[order].reset_index(drop=True), len(t) - len(keep))
    return out


def fit(kind, x, r):
    if kind == "widest_stop":
        return lambda z: z["stop_pct"].to_numpy()
    leaf = max(20, len(x) // 200)
    if kind == "ridge":
        m = make_pipeline(StandardScaler(), Ridge(alpha=10.0)).fit(x, np.clip(r, -2, 5))
        return m.predict
    m = {"logistic": make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000)),
         "forest": RandomForestClassifier(n_estimators=200, min_samples_leaf=leaf, max_features="sqrt", random_state=1, n_jobs=-1),
         "boosting": HistGradientBoostingClassifier(max_depth=3, learning_rate=0.03, max_iter=150, min_samples_leaf=leaf,
                                                    random_state=1)}[kind].fit(x, r > 0)
    return lambda z: m.predict_proba(z)[:, 1]


def block(kind, x, meta, start, end):
    """Scores for [start, end) and the keep threshold, using only trades closed before `start`."""
    train = meta.done < start
    early, recent = meta.done < start - SIX, (meta.when >= start - SIX) & (meta.done < start)
    cut = np.quantile(fit(kind, x[early], meta.r[early])(x[recent]), 0.7)
    test = (meta.when >= start) & (meta.when < end)
    return test, fit(kind, x[train], meta.r[train])(x[test]), cut


def week_range(t):
    g = t.groupby(t.when.dt.strftime("%G%V")).r.agg(["sum", "count"]).to_numpy()
    i = np.random.default_rng(1).integers(0, len(g), (4000, len(g)))
    return np.percentile(g[i, 0].sum(1) / g[i, 1].sum(1), [5, 95])


def main(folder, csv_path):
    data, rows, files = datasets(folder, csv_path), [], {}
    for key, (x, meta, dropped) in data.items():
        print(key, "rows", len(x), "dropped for missing history", dropped)
        results = {}
        for kind in MODELS:
            kept, everything, blocks, aucs = [], [], [], []
            for a, z in zip(BLOCKS[:-1], BLOCKS[1:]):
                test, score, cut = block(kind, x, meta, a, z)
                t = meta[test]
                sel = t[score >= cut]
                kept.append(sel)
                everything.append(t)
                blocks.append(sel.r.mean() if len(sel) else np.nan)
                if kind != "widest_stop":
                    aucs.append(roc_auc_score(t.r > 0, score))
            k, e = pd.concat(kept), pd.concat(everything)
            lo, hi = week_range(k) if len(k) else (np.nan, np.nan)
            test, score, cut = block(kind, x, meta, BLOCKS[-1], pd.Timestamp("2027-01-01"))
            old = meta[test]
            results[kind] = dict(dataset=key, model=kind, kept=len(k), exp_all=e.r.mean(), exp_kept=k.r.mean(), lo=lo, hi=hi,
                                 blocks_pos=int(sum(b > 0 for b in blocks)), auc=np.mean(aucs) if aucs else np.nan,
                                 old_all=old.r.mean(), old_kept=old.r[score >= cut].mean(), old_n=int((score >= cut).sum()))
        for kind, v in results.items():
            v["passed"] = bool(kind != "widest_stop" and v["kept"] >= 100 and v["exp_kept"] > 0 and v["lo"] > 0
                               and v["exp_kept"] - v["exp_all"] >= 0.05 and v["exp_kept"] > results["widest_stop"]["exp_kept"]
                               and v["blocks_pos"] >= 4)
            rows.append(v)
        # the model the bot scores with: logistic regression, so it can run without libraries
        last = meta.done.max()
        early, recent = meta.done < last - SIX, meta.when >= last - SIX
        cut = float(np.quantile(fit("logistic", x[early], meta.r[early])(x[recent]), 0.7))
        pipe = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=2000)).fit(x, meta.r > 0)
        sc, lr = pipe[0], pipe[1]
        model = {"features": list(x.columns), "mean": sc.mean_.tolist(), "scale": sc.scale_.tolist(), "coef": lr.coef_[0].tolist(),
                 "intercept": float(lr.intercept_[0]), "threshold": cut, "rows": len(x), "trained_to": str(last.date()),
                 "base_rate": float((meta.r > 0).mean()),
                 "verdict": "PASSED, forward test required." if results["logistic"]["passed"] else
                            "FAILED the preset bar (kept %+.2fR against %+.2fR for all signals). Recorded for forward study only." %
                            (results["logistic"]["exp_kept"], results["logistic"]["exp_all"])}
        lr_res = results["logistic"]
        model["verdict"] += " Old holdout (information only): kept %+.2fR, all signals %+.2fR." % (lr_res["old_kept"], lr_res["old_all"])
        model["version"] = "lr-" + hashlib.sha256(json.dumps({k: v for k, v in model.items() if k != "verdict"},
                                                             sort_keys=True).encode()).hexdigest()[:8]
        check = max(abs(ml.probability(model, x.iloc[i].to_dict()) - pipe.predict_proba(x.iloc[[i]])[0, 1]) for i in range(0, len(x), 97))
        print("bot calculation differs from scikit-learn by at most %.2e" % check)
        files[key] = model
        top = sorted(zip(model["features"], model["coef"]), key=lambda kv: -abs(kv[1]))[:6]
        print("largest logistic weights:", [(n, round(w, 3)) for n, w in top])
    res = pd.DataFrame(rows)
    res.to_csv("ml_results.csv", index=False)
    print(res.round(3).to_string(index=False))
    with open(ml.MODEL_FILE, "w", encoding="utf-8") as fh:
        json.dump(files, fh, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
