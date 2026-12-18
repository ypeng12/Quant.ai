#!/usr/bin/env python3
"""Money management on the replayed signals: when capital is short, which signals get it, and how big?
Pools: S10R only, S10 (S10R first), S10R+S10+S5 tiers. Per-trade size w, gross cap g (1.0 = no leverage).
Priority when more signals than room: tier, then a score (run3, -dist_hi60, hype). Judged by month:
choices are read on Jul-Sep; June (unseen) and Oct-Dec are the check. Mark-to-market, 10 bp costs."""
import itertools
from pathlib import Path

import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal"
L = pd.read_parquet(Q / "s610_search/replay_ledger.parquet").dropna(subset=["short_ret"])
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-05-01"]
bars["date"] = pd.to_datetime(bars.date)
C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
O = bars.pivot(index="date", columns="symbol", values="open").reindex_like(C)
days = C.index[(C.index >= "2026-06-01") & (C.index <= "2026-12-17")]
TIER = {"S10R": 0, "S10": 1, "S5": 2}
# one row per (symbol, day): best tier
L["tier"] = L.rule.map(TIER)
L = L.sort_values("tier").drop_duplicates(["symbol", "date"])
L["dist"] = L.dist_hi60.fillna(0)


def sim(pool, w, g, prio):
    t = L[L.rule.isin(pool)].copy()
    t["key"] = {"tier": 0, "run3": -t.run3_rel, "dist": t.dist, "hype": -t.hype_rank}[prio] if prio != "tier" else 0
    t = t.sort_values(["date", "tier", "key"])
    by = {d: g_ for d, g_ in t.groupby("date")}
    realized, pos, eq_path = 1.0, [], []
    for d in days:
        for r in by.get(d, pd.DataFrame()).itertuples():
            room = g * realized - sum(p[2] for p in pos)
            n = min(w * realized, room)
            if n >= 0.02 * realized:
                pos.append((r.symbol, O.at[d, r.symbol], n, pd.Timestamp(r.exit_date)))
        mtm, keep = 0.0, []
        for s, e, n, x in pos:
            pnl = n * (-(C.at[d, s] / e - 1))
            if d >= x:
                realized += pnl - n * .001
            else:
                mtm += pnl
                keep.append((s, e, n, x))
        pos = keep
        eq_path.append(realized + mtm)
    E = pd.Series(eq_path, index=days)
    mon = E.groupby(E.index.to_period("M")).last()
    mret = (mon / mon.shift(1).fillna(1.0) - 1)
    dd = (E / E.cummax() - 1).min()
    return mret, E.iloc[-1] - 1, dd


rows = []
pools = {"S10R": ["S10R"], "S10R>S10": ["S10R", "S10"], "S10R>S10>S5": ["S10R", "S10", "S5"]}
for (pn, pool), w, g, prio in itertools.product(pools.items(), (0.1, 0.15, 0.2, 0.25, 0.33), (1.0, 1.5, 2.0), ("tier", "run3", "dist", "hype")):
    mret, tot, dd = sim(pool, w, g, prio)
    m = {str(k)[5:]: v for k, v in mret.items()}
    design = np.prod([1 + m[k] for k in ("07", "08", "09")]) - 1
    check = np.prod([1 + m[k] for k in ("06", "10", "11", "12")]) - 1
    rows.append({"pool": pn, "w": w, "gross": g, "prio": prio, "JulSep": design * 100, "check_Jun_OctDec": check * 100,
                 "total": tot * 100, "maxDD": dd * 100, "worst_month": min(m.values()) * 100, **{k: round(v * 100, 1) for k, v in m.items()}})
R = pd.DataFrame(rows)
R.to_csv(Q / "s610_search/alloc_study.csv", index=False)
pd.set_option("display.width", 250)
print("Top 12 by Jul-Sep (design) result, with the check months alongside:")
print(R.sort_values("JulSep", ascending=False).head(12).round(1).to_string(index=False))
print("\nRank correlation design vs check:", round(R.JulSep.corr(R.check_Jun_OctDec, method="spearman"), 2))
print("\nNo-leverage (gross 1.0) best by design:")
print(R[R.gross == 1.0].sort_values("JulSep", ascending=False).head(6).round(1).to_string(index=False))
print("\nEffect of priority (median over all other settings), check months:")
print(R.groupby("prio")[["JulSep", "check_Jun_OctDec", "maxDD"]].median().round(1))
print(R.groupby("pool")[["JulSep", "check_Jun_OctDec", "maxDD"]].median().round(1))
