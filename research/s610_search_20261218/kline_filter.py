#!/usr/bin/env python3
"""Can K-line / resistance features cut the losers out of the 610 hype-short?
Base signals: frozen S5 / S10 (short at the open, cover at the close 5 sessions later).
Features, all known before (or at) the open: distance to 60/120-day high (resistance), above 20/50-day average,
yesterday's upper wick and close location, up-day streak, volume surge, today's opening gap.
Honest split: pick filters on Jul-Sep entries, judge them on Oct-Dec entries. Sizing: per-trade weight w, max k open."""
from pathlib import Path

import numpy as np
import pandas as pd

Q = Path.home() / "QuantLocal"
P = pd.read_parquet(Q / "s610_search/panel_short_slim.parquet",
                    columns=["date", "symbol", "dv", "fresh", "apg10", "run3", "earn_today", "earn_recent", "gap_rel", "atr", "S_e0_h5_s0.0_t0.0"])
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-01-01"]
bars["date"] = pd.to_datetime(bars.date)
B = {k: bars.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "low", "close", "volume")}
C = B["close"]
O, H, L, V = (B[k].reindex_like(C) for k in ("open", "high", "low", "volume"))
f = {
    "dist_hi60": C / H.rolling(60, min_periods=40).max() - 1,
    "dist_hi120": C / H.rolling(120, min_periods=80).max() - 1,
    "ma20": C / C.rolling(20).mean() - 1,
    "ma50": C / C.rolling(50).mean() - 1,
    "wick": (H - np.maximum(O, C)) / (H - L).replace(0, np.nan),
    "clv": (C - L) / (H - L).replace(0, np.nan),
    "streak": (C > C.shift()).astype(float).rolling(5).sum(),
    "volsurge": V / V.rolling(20).mean(),
    "rsi": None,
}
d = C.diff()
up, dn = d.clip(lower=0).ewm(alpha=1 / 14).mean(), (-d.clip(upper=0)).ewm(alpha=1 / 14).mean()
f["rsi"] = 100 - 100 / (1 + up / dn)
ii = C.index.get_indexer(pd.to_datetime(P.date))
jj = C.columns.get_indexer(P.symbol)
for k, v in f.items():
    P[k] = v.shift(1).values[ii, jj]          # yesterday's close-based value: known before the open
P["gap"] = P.gap_rel

X = P[P.dv >= 3e8].copy()
X["hype"] = X.groupby("date").apg10.rank(pct=True)
X["ret"] = X["S_e0_h5_s0.0_t0.0"] - .001
days = np.sort(P.date.unique())


def capital(t, w=0.2, k=5):
    t = t.dropna(subset=["ret"]).sort_values("date")
    if t.empty:
        return 0.0, 0.0
    d0 = np.searchsorted(days, t.date.values)
    ex = d0 + 4
    live = np.zeros(len(days) + 10)
    for a, b in zip(d0, ex):
        live[a:b + 1] += 1
    sc = np.minimum(1, k / live[d0])
    pnl = pd.Series(w * t.ret.values * sc, index=days[np.minimum(ex, len(days) - 1)]).groupby(level=0).sum().reindex(days).fillna(0)
    e = (1 + pnl).cumprod()
    return e.iloc[-1] - 1, (e / e.cummax() - 1).min()


FEATS = ["dist_hi60", "dist_hi120", "ma20", "ma50", "wick", "clv", "streak", "volsurge", "rsi", "gap", "atr"]
for nm, thr in (("S10", .10), ("S5", .05)):
    S = X[(X.fresh > 0) & (X.hype >= .5) & (X.run3 >= thr) & (X.earn_today == 0) & (X.earn_recent == 0)].dropna(subset=["ret"])
    A, Bq = S[S.date < "2026-10-01"], S[S.date >= "2026-10-01"]
    print(f"\n===== {nm}: Jul-Sep n {len(A)} avg {A.ret.mean() * 100:+.2f}% win {(A.ret > 0).mean() * 100:.0f}% | Oct-Dec n {len(Bq)} avg {Bq.ret.mean() * 100:+.2f}% win {(Bq.ret > 0).mean() * 100:.0f}%")
    print("winners vs losers (Jul-Sep) and each feature's best one-sided cut chosen on Jul-Sep, then tested on Oct-Dec:")
    best = []
    for c in FEATS:
        a = A.dropna(subset=[c])
        cands = []
        for q in (.2, .33, .5):
            for side in ("keep_hi", "keep_lo"):
                cut = a[c].quantile(q if side == "keep_hi" else 1 - q)
                ka = a[a[c] >= cut] if side == "keep_hi" else a[a[c] <= cut]
                if len(ka) >= 0.5 * len(a):
                    cands.append((ka.ret.mean(), side, cut, len(ka)))
        if not cands:
            continue
        m, side, cut, n = max(cands)
        b = Bq.dropna(subset=[c])
        kb = b[b[c] >= cut] if side == "keep_hi" else b[b[c] <= cut]
        w, l = a[a.ret > 0][c].median(), a[a.ret <= 0][c].median()
        best.append((c, side, cut, m, kb.ret.mean(), len(kb), len(b), b.ret.mean()))
        print(f"  {c:10s} win-med {w:+7.3f} lose-med {l:+7.3f} | rule {side} {cut:+.3f}: Jul-Sep {m * 100:+.2f}% (n {n}) -> Oct-Dec {kb.ret.mean() * 100:+.2f}% (n {len(kb)}/{len(b)}, base {b.ret.mean() * 100:+.2f}%)")
    print("sizing (whole period Jul-Dec 17), total % of capital / max drawdown:")
    for w, k in ((0.2, 5), (0.33, 3), (0.5, 2), (0.25, 8)):
        tot, dd = capital(S, w, k)
        tb, ddb = capital(Bq, w, k)
        print(f"  {w:.0%} per trade, max {k} open ({w * k:.1f}x gross): Jul-Dec {tot * 100:+7.1f}% DD {dd * 100:5.1f}% | Oct-Dec only {tb * 100:+6.1f}% DD {ddb * 100:5.1f}%")
