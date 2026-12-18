"""The rule all 8 searches agreed on (short side), plus the ensemble split by side. % of capital: 20%/trade, max 5 open.
CONSENSUS SHORT: news this morning, 610 hype at or above the median (rank of accumulated pred_gap, half-life 10),
the stock beat SPY by >= X over the last 3 sessions, and NO earnings release today or in the last 5 sessions
-> short at the open, cover at the close 5 sessions later. Only complete 5-session holds counted."""
import numpy as np
import pandas as pd
from pathlib import Path

Q = Path.home() / "QuantLocal/s610_search"
P = pd.read_parquet(Q / "panel.parquet")
days = np.sort(P.date.unique())
z = lambda c: P.groupby("date")[c].transform(lambda x: (x - x.mean()) / (x.std() + 1e-12))
import zlib
P["held"] = [zlib.crc32(s.encode()) % 10 < 3 for s in P.symbol]


def capital(t):
    if t.empty:
        return "no trades"
    t = t.sort_values("date")
    ei = np.searchsorted(days, t.date.values) + 4
    live = np.zeros(len(days))
    for a, b in zip(np.searchsorted(days, t.date.values), ei):
        live[a:b + 1] += 1
    scale = np.minimum(1, 5 / live[np.searchsorted(days, t.date.values)])
    pnl = pd.Series(0.2 * t.ret.values * scale, index=days[ei]).groupby(level=0).sum().reindex(days).fillna(0)
    e = (1 + pnl).cumprod()
    mon = (1 + pnl).groupby(pd.DatetimeIndex(days).to_period("M")).prod() - 1
    mon = mon[mon != 0]
    return (f"trades {len(t):4d} win {(t.ret > 0).mean() * 100:3.0f}% avg {t.ret.mean() * 100:+.2f}% | capital {(e.iloc[-1] - 1) * 100:+6.1f}% "
            f"maxDD {(e / e.cummax() - 1).min() * 100:5.1f}% | months " + " ".join(f"{v * 100:+.1f}" for v in mon.values))


for uni in (1e8, 3e8, 1e9):
    X = P[P.dv >= uni].copy()
    X["hype"] = X.groupby("date").apg10.rank(pct=True)
    for thr in (.05, .10):
        T = X[(X.fresh > 0) & (X.hype >= .5) & (X.run3 >= thr) & (X.earn_today == 0) & (X.earn_recent == 0)].copy()
        T["ret"] = -T.raw5 - .001
        T = T.dropna(subset=["ret"])
        print(f"\nCONSENSUS SHORT  universe >= ${uni / 1e6:.0f}M/day, 3-day run >= {thr:.0%}")
        for nm, m in (("design symbols Jul-Nov", (~T.held) & (T.date <= "2026-11-30")), ("HELD-OUT symbols Jul-Nov", T.held & (T.date <= "2026-11-30")),
                      ("NEW Dec 5-17", T.date >= "2026-12-05")):
            print(f"  {nm:26s} {capital(T[m])}")
E = pd.read_parquet(Q / "results/ensemble_trades.parquet")
E = E[np.searchsorted(days, E.date.values) + E.hold.values - 1 < len(days)]
print("\nENSEMBLE by side (complete holds only):")
for side, nm in ((-1, "short"), (1, "long")):
    for per, m in (("held-out syms Jul-Nov", E.held_sym & (E.date <= "2026-11-30")), ("NEW Dec 5-17", E.date >= "2026-12-05")):
        x = E[(E.side == side) & m]
        print(f"  {nm:5s} {per:22s} n {len(x):4d} avg {x.ret.mean() * 100:+.2f}% win {(x.ret > 0).mean() * 100:.0f}%")
