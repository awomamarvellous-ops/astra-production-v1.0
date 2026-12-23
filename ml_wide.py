import warnings, numpy as np, pandas as pd
warnings.filterwarnings("ignore")
exec(open("/tmp/ml_grid.py").read().split('print("blind-entry')[0])
from sklearn.ensemble import HistGradientBoostingClassifier
base = pd.read_pickle("/tmp/ml_dataset.pkl")
feats = [c for c in base.columns if c not in ("r", "sym")]
months = pd.period_range(base.index.min(), base.index.max(), freq="M")
test_months = [m for m in months if (m.start_time - base.index.min()).days >= 180][:-1]
for sm, rr, H in ((4.0, 3.0, 48), (2.5, 3.0, 48)):
    parts = []
    for s, d in raw.items():
        lab = label(d, sm, rr, H); g = base[base.sym == s].copy(); g["r"] = lab.reindex(g.index).values; parts.append(g)
    df = pd.concat(parts).dropna(subset=["r"]).sort_index(); df["win"] = (df.r > 0).astype(int)
    out = {k: [] for k in ("all", "up", "ml_top10", "ml_top5", "ml_top5_and_up")}; pos = {k: 0 for k in out}; folds = 0
    for m in test_months:
        a, b = m.start_time, (m+1).start_time
        tr = df[df.index < a - pd.Timedelta(hours=H)]; te = df[(df.index >= a) & (df.index < b)]
        if len(te) < 500: continue
        folds += 1
        mdl = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=400, l2_regularization=5.0, random_state=0).fit(tr[feats], tr.win)
        p = pd.Series(mdl.predict_proba(te[feats])[:, 1], index=te.index)
        t10, t5 = te[(p >= p.quantile(0.90)).values], te[(p >= p.quantile(0.95)).values]
        for k, sel in (("all", te), ("up", te[te.regime_up == 1]), ("ml_top10", t10), ("ml_top5", t5), ("ml_top5_and_up", t5[t5.regime_up == 1])):
            out[k].append(sel); pos[k] += int(len(sel) > 0 and sel.r.mean() > 0)
    print("\nexit %.1fxATR stop, %.0fR target, %dh  (walk-forward, %d folds)" % (sm, rr, H, folds))
    for k, v in out.items():
        s = pd.concat(v); daily = s.groupby(s.index.date).r.mean(); t = daily.mean()/(daily.std()/np.sqrt(len(daily)))
        half = s.index.min() + (s.index.max()-s.index.min())/2
        print("  %-16s n=%6d  net R %+.3f  t=%5.2f  first half %+.3f  second half %+.3f  months>0 %d/%d" % (k, len(s), s.r.mean(), t, s[s.index < half].r.mean(), s[s.index >= half].r.mean(), pos[k], folds))
