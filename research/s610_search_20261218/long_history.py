#!/usr/bin/env python3
"""Does the effect need a falling market?

1. The strategy's own signals (June to December 2026), split by what SPY did while the trade was open.
2. The price part of the rule on daily bars since 2017, unchanged: $300M a day, price of at least $5, at least 10% ahead of
   SPY in three sessions, at least 7% below the 60-session high; short at the open, cover at the fifth close, 10 bp.
   News before April 29, 2026 is not available, so this part has no news or sentiment condition. Earnings dates start in
   October 2024; from then on the earnings condition is applied too.
The stock list comes from recent years, so companies that disappeared are missing."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal"
COST = 0.001
b = pd.read_parquet(Q / "long_daily/daily.parquet")
b["date"] = pd.to_datetime(b.date)
C = b.pivot(index="date", columns="symbol", values="close").sort_index()
O, H, V = (b.pivot(index="date", columns="symbol", values=k).reindex_like(C) for k in ("open", "high", "volume"))
days = C.index
prev = C.shift(1)
run3 = (prev / C.shift(4) - 1).sub(prev["SPY"] / C["SPY"].shift(4) - 1, axis=0)
dist = prev / H.shift(1).rolling(60, min_periods=40).max() - 1
dv = (C * V).shift(1).rolling(20).median()
ret = -(C.shift(-4) / O - 1) - COST
spy = C["SPY"].shift(-4) / O["SPY"] - 1
ok = (run3 >= 0.10) & (dist <= -0.07) & (dv >= 3e8) & (prev >= 5) & ret.notna()
f = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
at = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
d0 = at.dt.tz_localize(None).dt.normalize()
late = (at.dt.hour * 60 + at.dt.minute) >= 570
k = np.where(late, days.searchsorted(d0, side="right"), days.searchsorted(d0))
E = pd.DataFrame(False, index=days, columns=C.columns)
for s, i in zip(f.symbol, k):
    if s in E.columns and i < len(days):
        E.iloc[i:i + 6, E.columns.get_loc(s)] = True
ok &= ~E
ok = ok.drop(columns=["SPY"], errors="ignore")
T = ret.where(ok).stack().rename("r").reset_index().rename(columns={"level_0": "date", "level_1": "symbol"})
T.columns = ["date", "symbol", "r"]
T = T[T.date >= "2017-01-01"]
T["spy"] = spy.reindex(T.date).values
T["vs"] = T.r + T.spy
T["up"] = T.spy > 0
T["trend"] = (prev["SPY"] > prev["SPY"].rolling(200).mean()).reindex(T.date).values


def line(t):
    g = t.groupby("date").r.mean()
    blk = g.groupby(np.searchsorted(days, g.index) // 5).mean()
    return {"signals": len(t), "dates": len(g), "win": round((t.r > 0).mean() * 100, 1), "mean": round(t.r.mean() * 100, 2), "vs_spy": round(t.vs.mean() * 100, 2),
            "by_date": round(g.mean() * 100, 2), "t_5day_blocks": round(blk.mean() / blk.std() * len(blk) ** .5, 1)}


yr = C["SPY"].groupby(C.index.year).last().pct_change() * 100
out = {"by_year": {}}
for y, t in T.groupby(T.date.dt.year):
    out["by_year"][int(y)] = {"spy_year": round(float(yr[y]), 1), **line(t)}
out["all"] = line(T)
out["before_2026"] = line(T[T.date < "2026-01-01"])
out["spy_up"], out["spy_down"] = line(T[T.up]), line(T[~T.up])
out["above_200d"], out["below_200d"] = line(T[T.trend]), line(T[~T.trend])
A = pd.read_parquet(Q / "s610_search/ablation.parquet")
A = A[A.case == "full"].copy()
A["r"], A["spy"] = A.short_ret - COST, spy.reindex(A.date).values
A["vs"] = A.r + A.spy
out["strategy_spy_up"], out["strategy_spy_down"] = line(A[A.spy > 0]), line(A[A.spy <= 0])
(Q / "s610_search/long_history.json").write_text(json.dumps(out, indent=1))
for k, v in out["by_year"].items():
    print(k, v)
for k, v in out.items():
    if k != "by_year":
        print(k, v)
