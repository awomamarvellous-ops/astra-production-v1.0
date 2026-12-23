import warnings, numpy as np, pandas as pd
warnings.filterwarnings("ignore")
exec(open("/tmp/ml_grid.py").read().split('print("blind-entry')[0])
from sklearn.ensemble import HistGradientBoostingClassifier as G
base = pd.read_pickle("/tmp/ml_dataset.pkl"); feats = [c for c in base.columns if c not in ("r", "sym")]
parts = []
for s, d in raw.items():
    g = base[base.sym == s].copy(); g["r"] = label(d, 4.0, 3.0, 48).reindex(g.index).values; parts.append(g)
df = pd.concat(parts).dropna(subset=["r"]).sort_index(); df["win"] = (df.r > 0).astype(int)
months = pd.period_range(df.index.min(), df.index.max(), freq="M"); tm = [m for m in months if (m.start_time - df.index.min()).days >= 180][:-1]
rng = np.random.default_rng(1)
for name, kw in (("base", dict(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=400)),
                 ("deeper", dict(max_depth=5, learning_rate=0.03, max_iter=200, min_samples_leaf=200)),
                 ("simpler", dict(max_depth=2, learning_rate=0.05, max_iter=80, min_samples_leaf=1000))):
    sel = []
    for m in tm:
        tr = df[df.index < m.start_time - pd.Timedelta(hours=48)]; te = df[(df.index >= m.start_time) & (df.index < (m+1).start_time)]
        mdl = G(l2_regularization=5.0, random_state=0, **kw).fit(tr[feats], tr.win); p = mdl.predict_proba(te[feats])[:, 1]
        # honest threshold: the 95th percentile of the PREVIOUS 30 days of scores, known at the time
        prev = tr[tr.index >= m.start_time - pd.Timedelta(days=32)]; thr = np.quantile(mdl.predict_proba(prev[feats])[:, 1], 0.95)
        sel.append((te[p >= thr], te[p >= np.quantile(p, 0.95)]))
    for tag, k in (("threshold known in advance", 0), ("top 5% of each month", 1)):
        s = pd.concat([x[k] for x in sel]); mo = s.groupby(s.index.to_period("M")).r.agg(["sum", "size"])
        boot = []
        for _ in range(2000):
            i = rng.integers(0, len(mo), len(mo)); boot.append(mo["sum"].values[i].sum()/mo["size"].values[i].sum())
        print("%-8s %-27s n=%5d net R %+.3f  95%% range %+.3f to %+.3f  months>0 %d/%d" % (name, tag, len(s), s.r.mean(), *np.quantile(boot, [.025, .975]), (mo["sum"] > 0).sum(), len(mo)))
