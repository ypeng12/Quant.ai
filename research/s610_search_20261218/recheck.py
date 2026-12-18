"""Re-check the 610 'disagree with price' signal on the rebuilt panel (correct FinBERT, 610 re-scored, all liquid names).
Score variants: substance-hype (correct FinBERT), pure 610 (-accumulated pred_gap), FinBERT only. Fresh news required.
SHORT: score rank <= 10% and 5-day run vs SPY >= +10%; LONG: rank >= 90% and run <= -10%. Open entry, hold 5.
Capital: 20% per trade, max 5 open. Windows: Jul-Sep, Oct-Dec 4, and the never-seen Dec 5-17 entries (exits through Dec 17)."""
import numpy as np
import pandas as pd
from pathlib import Path

P = pd.read_parquet(Path.home() / "QuantLocal/s610_search/panel.parquet")
z = lambda c: P.groupby("date")[c].transform(lambda x: (x - x.mean()) / (x.std() + 1e-12))
P["s_sub_hype"] = z("afb10") - z("apg10")
P["s_pure610"] = -z("apg10")
P["s_finbert"] = z("afb10")


def run(score, uni_dv=2e7, q=.10, r=.10, h=5):
    X = P[(P.dv >= uni_dv)].copy()
    X["rk"] = X.groupby("date")[score].rank(pct=True)
    s = X[(X.fresh > 0) & (X.rk <= q) & (X.run5 >= r)].assign(side=-1)
    l = X[(X.fresh > 0) & (X.rk >= 1 - q) & (X.run5 <= -r)].assign(side=1)
    T = pd.concat([s, l])
    T["ret"] = T.side * T[f"raw{h}"] - .001
    T = T.dropna(subset=["ret"])
    out = []
    for nm, m in (("Jul-Sep", T.date < "2026-10-01"), ("Oct-Dec4", (T.date >= "2026-10-01") & (T.date <= "2026-12-04")),
                  ("Dec5-17 NEW", T.date >= "2026-12-05")):
        t = T[m]
        out.append(f"{nm}: n {len(t):3d} avg {t.ret.mean() * 100:+.2f}% win {(t.ret > 0).mean() * 100:3.0f}%" if len(t) else f"{nm}: n 0")
    return T, " | ".join(out)


for uni, dvv in (("large caps >=$300M", 3e8), ("all liquid >=$20M", 2e7)):
    print(f"\n== {uni}")
    for sc in ("s_sub_hype", "s_pure610", "s_finbert"):
        T, line = run(sc, dvv)
        print(f"  {sc:11s} {line}")
    T, _ = run("s_sub_hype", dvv)
    X = P[P.dv >= dvv]
    s = X[(X.fresh > 0) & (X.run5 >= .10)]; l = X[(X.fresh > 0) & (X.run5 <= -.10)]
    base = pd.concat([-(s.raw5) - .001, l.raw5 - .001]).dropna()
    print(f"  control: same fade, 610 ignored: n {len(base)} avg {base.mean() * 100:+.2f}%")
