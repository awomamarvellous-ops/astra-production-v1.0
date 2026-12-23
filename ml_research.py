import glob, warnings, numpy as np, pandas as pd
warnings.filterwarnings("ignore")
FEE, SLIP, H = 0.001, 0.0004, 48
def ema(s, n): return s.ewm(span=n, adjust=False).mean()
def rsi(c, n=14):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100/(1 + up/dn.replace(0, np.nan))
def atr(df, n=14):
    pc = df.close.shift(); tr = pd.concat([df.high-df.low, (df.high-pc).abs(), (df.low-pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()
def adx(df, n=14):
    up, dn = df.high.diff(), -df.low.diff(); pdm = np.where((up>dn)&(up>0), up, 0.0); mdm = np.where((dn>up)&(dn>0), dn, 0.0)
    a = atr(df, n); pdi = 100*pd.Series(pdm, index=df.index).ewm(alpha=1/n, adjust=False).mean()/a; mdi = 100*pd.Series(mdm, index=df.index).ewm(alpha=1/n, adjust=False).mean()/a
    return (100*(pdi-mdi).abs()/(pdi+mdi).replace(0, np.nan)).ewm(alpha=1/n, adjust=False).mean()
raw = {}
for f in sorted(glob.glob("*_1h.csv")):
    d = pd.read_csv(f); d.index = pd.to_datetime(d.time, unit="ms"); raw[f[:-7].replace("USDT", "")] = d
btc = raw["BTC"]
btc_f = pd.DataFrame({"btc_r24": np.log(btc.close).diff(24), "btc_dist": btc.close/ema(btc.close, 480)-1})
def build(sym, d):
    x = pd.DataFrame(index=d.index); c = d.close; a = atr(d)
    x["atr_pct"] = a/c*100; x["atr_pctile"] = (a/c).rolling(200).rank(pct=True)
    for k in (1, 4, 24, 72): x["ret%d" % k] = np.log(c).diff(k)
    x["rsi"] = rsi(c); mc = ema(c, 12)-ema(c, 26); x["macd_h"] = (mc-ema(mc, 9))/c*100
    for n in (20, 50, 200): x["d_ema%d" % n] = c/ema(c, n)-1
    x["ema_cross"] = (ema(c, 20) > ema(c, 50)).astype(float)
    x["adx"] = adx(d); x["vol_ratio"] = d.volume/d.volume.rolling(20).mean()
    ma = c.rolling(20).mean(); x["bbw"] = 4*c.rolling(20).std()/ma*100
    x["hi40"] = c/d.high.rolling(40).max().shift(1)-1
    h4 = d.resample("4h").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna()
    t4 = pd.DataFrame({"c4_dist50": h4.close/ema(h4.close, 50)-1, "up4": ((h4.close > ema(h4.close, 50)) & (ema(h4.close, 20) > ema(h4.close, 50))).astype(float), "adx4": adx(h4)})
    t4.index = t4.index + pd.Timedelta(hours=4)                      # a 4h bar is only known after it closes
    x = x.join(t4.reindex(x.index, method="ffill"))
    x = x.join(btc_f); x["hour"] = x.index.hour; x["dow"] = x.index.dayofweek
    x["regime_up"] = ((x.up4 == 1) & (x.adx4 >= 20)).astype(float)
    # label: triple barrier on the next H hours; stop 1.5 ATR, target 2R; net R after fees+slippage (entry at close, stops/targets via bar high/low, stop first)
    cl, hi, lo = c.values, d.high.values, d.low.values; av = a.values; n = len(d); r = np.full(n, np.nan)
    for i in range(250, n-1):
        if not np.isfinite(av[i]): continue
        entry = cl[i]*(1+SLIP); stop = cl[i]-1.5*av[i]; target = cl[i]+3.0*av[i]; risk = (entry-stop)+FEE*(entry+stop)
        res = None
        for j in range(i+1, min(i+1+H, n)):
            if lo[j] <= stop: res = stop*(1-SLIP); break
            if hi[j] >= target: res = target*(1-SLIP); break
        else:
            if i+H < n: res = cl[i+H]*(1-SLIP)
        if res is not None: r[i] = ((res-entry)-FEE*(entry+res))/risk
    x["r"] = r; x["sym"] = sym
    return x
df = pd.concat([build(s, d) for s, d in raw.items()]).dropna()
df.to_pickle("/tmp/ml_dataset.pkl")
print("dataset rows:", len(df), "| period", df.index.min().date(), "->", df.index.max().date(), "| baseline net R per entry: %.3f | win-rate (r>0) %.1f%%" % (df.r.mean(), (df.r > 0).mean()*100))
