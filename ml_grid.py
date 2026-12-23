import glob, numpy as np, pandas as pd, warnings
warnings.filterwarnings("ignore")
FEE, SLIP = 0.001, 0.0004
ds = pd.read_pickle("/tmp/ml_dataset.pkl")
up = {s: g["regime_up"] for s, g in ds.groupby("sym")}
raw = {}
for f in sorted(glob.glob("/tmp/hist/*_1h.csv")):
    d = pd.read_csv(f); d.index = pd.to_datetime(d.time, unit="ms"); raw[f.split("/")[-1][:-7].replace("USDT", "")] = d
def atr(d, n=14):
    pc = d.close.shift(); tr = pd.concat([d.high-d.low, (d.high-pc).abs(), (d.low-pc).abs()], axis=1).max(axis=1); return tr.ewm(alpha=1/n, adjust=False).mean().values
def label(d, smult, rr, H):
    c, hi, lo, a = d.close.values, d.high.values, d.low.values, atr(d); n = len(c)
    entry = c*(1+SLIP); stop = c-smult*a; target = c+rr*smult*a
    risk = (entry-stop)+FEE*(entry+stop); done = np.zeros(n, bool); exitp = np.full(n, np.nan)
    for j in range(1, H+1):
        idx = np.arange(0, n-j); lo_j, hi_j = lo[idx+j], hi[idx+j]; live = ~done[idx]
        hit_s = live & (lo_j <= stop[idx]); hit_t = live & ~hit_s & (hi_j >= target[idx])
        exitp[idx[hit_s]] = stop[idx[hit_s]]*(1-SLIP); exitp[idx[hit_t]] = target[idx[hit_t]]*(1-SLIP); done[idx[hit_s | hit_t]] = True
    idx = np.arange(0, n-H); tm = ~done[idx]; exitp[idx[tm]] = c[idx[tm]+H]*(1-SLIP)
    r = ((exitp-entry)-FEE*(entry+exitp))/risk; r[:250] = np.nan; r[n-H:] = np.nan; r[~np.isfinite(a)] = np.nan
    return pd.Series(r, index=d.index)
print("blind-entry net R per trade (fees+slippage included), whole 2 years; 'up' = only when the 4h market regime is uptrend\n")
print("%-22s %9s %9s %9s" % ("stop x ATR / target R / hours", "all", "up only", "up, 2nd half"))
for H in (48, 120):
    for sm in (1.0, 1.5, 2.5, 4.0):
        for rr in (1.0, 2.0, 3.0):
            rs = pd.concat([label(d, sm, rr, H).rename("r").to_frame().assign(sym=s) for s, d in raw.items()])
            rs["up"] = pd.concat([up[s] for s in raw]).reindex(rs.index.astype("datetime64[ns]")).values if False else np.nan
            parts = []
            for s, d in raw.items():
                x = label(d, sm, rr, H).to_frame("r"); x["up"] = up[s].reindex(x.index); parts.append(x)
            x = pd.concat(parts).dropna(subset=["r"]); u = x[x.up == 1]; half = x.index.min() + (x.index.max()-x.index.min())/2
            print("%-22s %+9.3f %+9.3f %+9.3f   (n up=%d)" % ("%.1f ATR / %.0fR / %dh" % (sm, rr, H), x.r.mean(), u.r.mean(), u[u.index >= half].r.mean(), len(u)))
