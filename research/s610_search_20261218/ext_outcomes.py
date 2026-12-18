#!/usr/bin/env python3
"""Short-side exit outcomes for every panel row -> panel_short.parquet (round 2 search).

entry  0 = short at today's open (monitor days t..t+h-1, exit at close t+h-1)
       1 = short at today's close (monitor t+1..t+h, exit at close t+h)
stop   k x ATR above entry (daily high touches) -> loss k*atr
tp     k x ATR below entry (daily low touches)  -> gain k*atr
Same-day stop and target -> the stop is assumed first (conservative). Raw short returns, before costs.
Also adds gap_rel = today's opening gap minus SPY's (known only at the open itself).
"""
from pathlib import Path

import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal"
OUT = Q / "s610_search"
HOLD = (1, 2, 3, 4, 5, 7, 10)
STOP = (0.0, 1.0, 1.5, 2.0, 3.0)      # 0 = none
TP = (0.0, 1.0, 2.0, 3.0)             # 0 = none
W = max(HOLD)

panel = pd.read_parquet(OUT / "panel.parquet")
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-05-01"]
bars["date"] = pd.to_datetime(bars.date)
P = {k: bars.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "low", "close")}
C = P["close"]
O, H, L = (P[k].reindex_like(C) for k in ("open", "high", "low"))
idx, n = C.index, len(C.index)
ii = idx.get_indexer(pd.to_datetime(panel.date))
jj = C.columns.get_indexer(panel.symbol)
assert (ii >= 0).all() and (jj >= 0).all()
Cv, Ov, Hv, Lv = C.values, O.values, H.values, L.values
atr = panel.atr.values
gap = Ov[ii, jj] / Cv[ii - 1, jj] - 1
spy_gap = O["SPY"].values / C["SPY"].shift(1).values - 1
panel["gap_rel"] = gap - spy_gap[ii]
res = {}
for e in (0, 1):
    pe = Ov[ii, jj] if e == 0 else Cv[ii, jj]
    s = ii if e == 0 else ii + 1
    hp = np.full((len(ii), W), np.nan)
    lp = np.full((len(ii), W), np.nan)
    cp = np.full((len(ii), W), np.nan)
    for j in range(W):
        d = s + j
        okd = d < n
        dd = np.minimum(d, n - 1)
        hp[:, j] = np.where(okd, Hv[dd, jj] / pe - 1, np.nan)
        lp[:, j] = np.where(okd, Lv[dd, jj] / pe - 1, np.nan)
        cp[:, j] = np.where(okd, Cv[dd, jj] / pe - 1, np.nan)
    for h in HOLD:
        valid = ~np.isnan(cp[:, h - 1])
        base = -cp[:, h - 1]
        for sk in STOP:
            if sk:
                hitS = hp[:, :h] >= sk * atr[:, None]
                dS = np.where(hitS.any(1), hitS.argmax(1), 99)
            else:
                dS = np.full(len(ii), 99)
            for tk in TP:
                if tk:
                    hitT = lp[:, :h] <= -tk * atr[:, None]
                    dT = np.where(hitT.any(1), hitT.argmax(1), 99)
                else:
                    dT = np.full(len(ii), 99)
                r = np.where(dS <= dT, np.where(dS < 99, -sk * atr, base), tk * atr)
                res[f"S_e{e}_h{h}_s{sk}_t{tk}"] = np.where(valid, r, np.nan).astype(np.float32)
panel = pd.concat([panel, pd.DataFrame(res, index=panel.index)], axis=1)
panel.to_parquet(OUT / "panel_short.parquet")
c = panel[(panel.dv >= 3e8)]
print("rows", len(panel), "outcome cols", len(res))
print("sanity: open-entry 5d no stop/tp mean short", np.nanmean(c["S_e0_h5_s0.0_t0.0"]) * 100, "vs -raw5", -np.nanmean(c.raw5) * 100)
