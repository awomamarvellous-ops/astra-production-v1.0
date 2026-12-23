import warnings, numpy as np, pandas as pd
warnings.filterwarnings("ignore")
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from sklearn.ensemble import HistGradientBoostingClassifier
df = pd.read_pickle("/tmp/ml_dataset.pkl").sort_index()
feats = [c for c in df.columns if c not in ("r", "sym")]
df["win"] = (df.r > 0).astype(int)
months = pd.period_range(df.index.min(), df.index.max(), freq="M")
test_months = [m for m in months if (m.start_time - df.index.min()).days >= 180][:-1]    # need 6 months of history first; skip the partial last month
def stat(sel):
    if len(sel) == 0: return None
    daily = sel.groupby(sel.index.date).r.mean()                      # one number per day: overlapping trades are not independent
    t = daily.mean()/(daily.std()/np.sqrt(len(daily))) if len(daily) > 3 and daily.std() > 0 else float("nan")
    return dict(n=len(sel), win=(sel.r > 0).mean()*100, R=sel.r.mean(), t=t, days=len(daily))
res = {k: [] for k in ["all", "regime_up", "logit_top10", "logit_top5", "hgb_top10", "hgb_top5", "random_top10"]}
rng = np.random.default_rng(0)
month_R = {k: [] for k in res}
for m in test_months:
    a, b = m.start_time, (m+1).start_time
    tr = df[df.index < a - pd.Timedelta(hours=48)]; te = df[(df.index >= a) & (df.index < b)]
    if len(te) < 500: continue
    models = {"logit": make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=300)),
              "hgb": HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=400, l2_regularization=5.0, random_state=0)}
    picks = {"all": te, "regime_up": te[te.regime_up == 1]}
    for name, mdl in models.items():
        mdl.fit(tr[feats], tr.win); p = pd.Series(mdl.predict_proba(te[feats])[:, 1], index=te.index)
        for q, tag in ((0.90, "top10"), (0.95, "top5")):
            picks["%s_%s" % (name, tag)] = te[(p >= p.quantile(q)).values]
    picks["random_top10"] = te.iloc[rng.choice(len(te), int(len(te)*0.1), replace=False)]
    for k, sel in picks.items():
        res[k].append(sel); month_R[k].append(sel.r.mean() if len(sel) else np.nan)
print("walk-forward: %d monthly folds, test period %s -> %s (each model trained ONLY on earlier data, 48h purge)\n" % (len(month_R["all"]), test_months[0], test_months[-1]))
print("%-14s %8s %7s %9s %8s %6s %s" % ("selection", "entries", "win%", "net R", "t-stat", "days", "months>0"))
for k, parts in res.items():
    s = stat(pd.concat(parts)); mr = [x for x in month_R[k] if x == x]
    print("%-14s %8d %6.1f%% %+9.3f %8.2f %6d %d/%d" % (k, s["n"], s["win"], s["R"], s["t"], s["days"], sum(1 for x in mr if x > 0), len(mr)))
# what the models rely on (logistic coefficients on all data, standardized) and a single final fit for transparency
mdl = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=300)).fit(df[feats], df.win)
co = pd.Series(mdl[-1].coef_[0], index=feats).sort_values(key=abs, ascending=False)
print("\nstrongest logistic drivers (standardized, all data, for explanation only):", ", ".join("%s %+.2f" % (k, v) for k, v in co.head(6).items()))
