#!/usr/bin/env python3
"""Does waiting inside the entry day help the 610 hype-short?  Base signals: frozen S10 / S5 / S10R.
Entries on day t (all decided from data up to that minute):
  open        short at the open (the frozen rule)
  m30         short at 10:00
  orb_fail    short when price first breaks below the first-30-minute low (10:00-15:00); else no trade
  vwap_fail   short when price first closes below VWAP after 10:00 having been above it at 10:00; else no trade
  pop_k       limit short at open x (1 + k x ATR) if the day's high reaches it; else no trade (sell into strength)
  pop_or_open limit at open x (1 + 0.5 ATR); if unfilled by 15:55 short at the close
Exits: close of t+4 (swing, like the frozen rule) and close of t (day trade). 10 bp round trip.
Split: Jul-Sep vs Oct-Dec, to see which choices hold up."""
from pathlib import Path

import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal"
M = pd.read_parquet(Q / "s610_search/minutes_cand.parquet")
P = pd.read_parquet(Q / "s610_search/panel_short_slim.parquet", columns=["date", "symbol", "dv", "fresh", "apg10", "run3", "earn_today", "earn_recent", "atr"])
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-06-01"]
bars["date"] = pd.to_datetime(bars.date)
C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
H = bars.pivot(index="date", columns="symbol", values="high").reindex_like(C)
days = C.index

X = P[P.dv >= 3e8].copy()
X["hype"] = X.groupby("date").apg10.rank(pct=True)
base = X[(X.fresh > 0) & (X.hype >= .5) & (X.earn_today == 0) & (X.earn_recent == 0) & (X.run3 >= .05)].copy()
ii = days.get_indexer(base.date)
jj = C.columns.get_indexer(base.symbol)
base["dist_hi60"] = C.values[ii - 1, jj] / pd.DataFrame(H.values).rolling(60, min_periods=40).max().values[ii - 1, jj] - 1
ex = ii + 4
base["exit5"] = np.where(ex < len(days), C.values[np.minimum(ex, len(days) - 1), jj], np.nan)
base["close0"] = C.values[ii, jj]
G = {k: g.sort_values("minute") for k, g in M.groupby(["symbol", "date"])}


def entries(r):
    g = G.get((r.symbol, r.date))
    if g is None or len(g) < 200:
        return {}
    o = g.o.iloc[0]
    out = {"open": o}
    m = g.minute.values
    a10 = g[m >= 30]
    if a10.empty:
        return out
    out["m30"] = a10.o.iloc[0]
    orl = g[m < 30].l.min()
    br = g[(m >= 30) & (m < 330) & (g.l.values < orl)]
    if len(br):
        out["orb_fail"] = min(orl, br.o.iloc[0])
    cv = (g.vw * g.v).cumsum() / g.v.cumsum()
    above10 = g.c[m < 30].iloc[-1] > cv[m < 30].iloc[-1]
    vb = g[(m >= 30) & (m < 330) & (g.c.values < cv.values)]
    if above10 and len(vb):
        out["vwap_fail"] = vb.c.iloc[0]
    for k in (0.25, 0.5, 1.0):
        lvl = o * (1 + k * r.atr)
        hit = g[g.h.values >= lvl]
        if len(hit):
            out[f"pop_{k}"] = max(lvl, hit.o.iloc[0])
    lvl = o * (1 + .5 * r.atr)
    hit = g[g.h.values >= lvl]
    out["pop_or_open"] = max(lvl, hit.o.iloc[0]) if len(hit) else g.c.iloc[-1]
    return out


rows = []
for r in base.itertuples():
    e = entries(r)
    for k, px in e.items():
        rows.append({"date": r.date, "symbol": r.symbol, "run3": r.run3, "dist": r.dist_hi60, "entry": k,
                     "swing": -(r.exit5 / px - 1) - .001, "day": -(r.close0 / px - 1) - .001})
T = pd.DataFrame(rows)
T["per"] = np.where(T.date < "2026-10-01", "Jul-Sep", "Oct-Dec")
for nm, m in (("S10", T.run3 >= .10), ("S10R", (T.run3 >= .10) & (T.dist <= -.07)), ("S5", T.run3 >= .05)):
    sub = T[m]
    print(f"\n==== {nm}  (avg per trade %, trades; swing = cover at close t+4, day = cover at today's close)")
    tab = sub.groupby(["entry", "per"]).agg(swing=("swing", "mean"), day=("day", "mean"), n=("swing", "size"), win=("swing", lambda x: (x > 0).mean()))
    tab[["swing", "day"]] *= 100
    tab["win"] *= 100
    print(tab.round(2).unstack("per").to_string())
T.to_parquet(Q / "s610_search/intraday_entries.parquet")
