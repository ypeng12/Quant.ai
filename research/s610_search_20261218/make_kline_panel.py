#!/usr/bin/env python3
"""Add K-line / resistance features (all from closes up to yesterday) to the round-2 panel -> panel_short_k.parquet."""
from pathlib import Path
import numpy as np
import pandas as pd
Q = Path.home() / "QuantLocal"
P = pd.read_parquet(Q / "s610_search/panel_short_slim.parquet")
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-01-01"]; bars["date"] = pd.to_datetime(bars.date)
B = {k: bars.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "low", "close", "volume")}
C = B["close"]; O, H, L, V = (B[k].reindex_like(C) for k in ("open", "high", "low", "volume"))
d = C.diff(); up, dn = d.clip(lower=0).ewm(alpha=1 / 14).mean(), (-d.clip(upper=0)).ewm(alpha=1 / 14).mean()
f = {"dist_hi60": C / H.rolling(60, min_periods=40).max() - 1, "dist_hi120": C / H.rolling(120, min_periods=80).max() - 1,
     "ma20": C / C.rolling(20).mean() - 1, "ma50": C / C.rolling(50).mean() - 1,
     "wick": (H - np.maximum(O, C)) / (H - L).replace(0, np.nan), "clv": (C - L) / (H - L).replace(0, np.nan),
     "streak": (C > C.shift()).astype(float).rolling(5).sum(), "volsurge": V / V.rolling(20).mean(), "rsi": 100 - 100 / (1 + up / dn)}
ii = C.index.get_indexer(pd.to_datetime(P.date)); jj = C.columns.get_indexer(P.symbol)
for k, v in f.items():
    P[k] = v.shift(1).values[ii, jj].astype(np.float32)
P.to_parquet(Q / "s610_search/panel_short_k.parquet")
print(P[list(f)].describe().round(3).T)
