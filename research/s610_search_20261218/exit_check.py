"""Frozen S10/S5 entry with the exits the walk-forward search kept choosing (1xATR take-profit), per month. 20%/trade, max 5 open."""
import numpy as np, pandas as pd, zlib
from pathlib import Path
from roll_report import pnl_series, days
Q = Path.home() / "QuantLocal/s610_search"
P = pd.read_parquet(Q / "panel_short_slim.parquet")
X = P[P.dv >= 3e8].copy(); X["hype"] = X.groupby("date").apg10.rank(pct=True)
X["held"] = [zlib.crc32(s.encode()) % 10 < 3 for s in X.symbol]
M = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
for nm, thr in (("S10", .10), ("S5", .05)):
    B = X[(X.fresh > 0) & (X.hype >= .5) & (X.run3 >= thr) & (X.earn_today == 0) & (X.earn_recent == 0)]
    for e, h, s, t, extra in [(0,5,0.0,0.0,""),(0,5,0.0,1.0,""),(0,5,3.0,1.0,""),(0,10,0.0,1.0,""),(0,5,0.0,2.0,""),(1,3,0.0,1.0,""),(1,5,0.0,1.0,""),(0,5,0.0,1.0,"atr_hi")]:
        T = B[B.atr > .04] if extra else B
        T = T.assign(ret=T[f"S_e{e}_h{h}_s{s}_t{t}"] - .001).dropna(subset=["ret"]).assign(hold=h, entry=["open","close"][e])
        p = pnl_series(T); mon = p.groupby(pd.DatetimeIndex(days).to_period("M")).sum()
        e_ = (1 + p).cumprod()
        hs = T[T.held]
        print(f"{nm} {'open' if e==0 else 'close'} h{h:2d} stop{s} tp{t} {extra:6s} | n {len(T):3d} win {(T.ret>0).mean()*100:3.0f}% avg {T.ret.mean()*100:+.2f}% | "
              + " ".join(f"{m[5:]}:{mon.get(pd.Period(m),0)*100:+5.1f}" for m in M) + f" | total {(e_.iloc[-1]-1)*100:+6.1f}% DD {(e_/e_.cummax()-1).min()*100:5.1f}% | heldout-sym avg {hs.ret.mean()*100:+.2f}%")
