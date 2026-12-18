#!/usr/bin/env python3
"""Walk-forward report for round 2. % of capital: 20% per trade, at most 5 open (scaled down when more).
For each test month the search only saw earlier months; we trade its top genome(s) in that month.
Benchmark: the frozen s610_short_v1 rule (S10 / S5), unchanged since 12-18."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal/s610_search"
R = Path(sys.argv[1]) if len(sys.argv) > 1 else Q / "results2"
PRE = sys.argv[2] if len(sys.argv) > 2 else ""          # "k_" / "opt_" for round 3
P = pd.read_parquet(Q / "panel_short_slim.parquet", columns=["date", "symbol", "dv", "fresh", "apg10", "run3", "earn_today", "earn_recent", "S_e0_h5_s0.0_t0.0"])
days = np.sort(P.date.unique())
MONTHS = ["2026-09", "2026-10", "2026-11", "2026-12"]


def pnl_series(t):
    """t: date, ret, hold, entry -> daily P&L in % of capital (booked at exit)."""
    if t.empty:
        return pd.Series(0.0, index=days)
    d0 = np.searchsorted(days, t.date.values)
    ex = d0 + t.hold.values - 1 + (t.entry.values == "close")
    live = np.zeros(len(days) + 20)
    for a, b in zip(d0, ex):
        live[a:b + 1] += 1
    scale = np.minimum(1, 5 / live[d0])
    return pd.Series(0.2 * t.ret.values * scale, index=days[np.minimum(ex, len(days) - 1)]).groupby(level=0).sum().reindex(days).fillna(0)


def month_stats(t, m):
    t = t[pd.DatetimeIndex(t.date).to_period("M") == pd.Period(m)]
    p = pnl_series(t)
    return len(t), (t.ret > 0).mean() if len(t) else np.nan, t.ret.mean() if len(t) else np.nan, p.sum()


def line(nm, per):
    tot = np.prod([1 + x[3] for x in per]) - 1
    n = sum(x[0] for x in per)
    cells = " | ".join(f"{m[5:]}: n{x[0]:3d} {x[3] * 100:+5.1f}%" for m, x in zip(MONTHS, per))
    print(f"{nm:34s} {cells} || total {tot * 100:+6.1f}%  trades {n}")


# frozen benchmark
X = P[(P.dv >= 3e8)].copy()
X["hype"] = X.groupby("date").apg10.rank(pct=True)
for nm, thr in (("FROZEN S10 (run3>=10%)", .10), ("FROZEN S5 (run3>=5%)", .05)):
    T = X[(X.fresh > 0) & (X.hype >= .5) & (X.run3 >= thr) & (X.earn_today == 0) & (X.earn_recent == 0)].copy()
    T["ret"] = T["S_e0_h5_s0.0_t0.0"] - .001
    T = T.dropna(subset=["ret"]).assign(hold=5, entry="open")
    line(nm, [month_stats(T, m) for m in MONTHS])

files = sorted(R.glob(f"trades_{PRE}roll_*.parquet"))
if files:
    A = pd.concat([pd.read_parquet(f).assign(month=f.stem.split("roll_")[1][:7], seed=int(f.stem.split("_s")[-1])) for f in files])
    for k in (1, 5, 20, 50):
        per = []
        for m in MONTHS:
            sub = A[(A.month == m) & (A["rank"] < k)]
            if sub.empty:
                per.append((0, np.nan, np.nan, 0.0)); continue
            # ensemble: each (seed, rank) genome is one sleeve; average sleeve P&L
            sleeves = [month_stats(g, m) for _, g in sub.groupby(["seed", "rank"])]
            n = int(np.mean([s[0] for s in sleeves]))
            per.append((n, np.nanmean([s[1] for s in sleeves]), np.nanmean([s[2] for s in sleeves]), float(np.mean([s[3] for s in sleeves]))))
        line(f"WALK-FORWARD search, top {k} x seeds", per)
    for m in MONTHS:
        for f in sorted(R.glob(f"top_{PRE}roll_{m}_s*.json")):
            r = json.loads(f.read_text())[0]
            print(f"  {m} {f.stem[-2:]} best: test n {r['test_n']:3d} avg {(r['test_avg'] or 0) * 100:+.2f}% | {json.dumps(r['cfg'])}")
for f in sorted(R.glob(f"top_{PRE}design_*.json")):
    rows = json.loads(f.read_text())
    print(f"DESIGN {f.stem}: best cfg {json.dumps(rows[0]['cfg'])}")
    T = pd.read_parquet(R / ("trades_" + f.stem[4:] + ".parquet"))
    for k in (1, 10):
        sub = T[T["rank"] < k]
        held = sub[sub.date <= "2026-11-30"]; new = sub[sub.date >= "2026-12-05"]
        print(f"   top {k:2d}: held-out symbols Jul-Nov n {len(held)} avg {held.ret.mean() * 100:+.2f}% win {(held.ret > 0).mean() * 100:.0f}% | "
              f"Dec5+ n {len(new)} avg {new.ret.mean() * 100:+.2f}% win {(new.ret > 0).mean() * 100:.0f}%")
