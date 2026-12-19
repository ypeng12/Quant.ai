#!/usr/bin/env python3
"""Aggregate evidence for the Financial Sentiment page: how well the news model, refit every morning on earlier news
only, lines up with the next opening gap and with the five sessions after the open.
Output: backend/data/charts/financial_sentiment_summary.json (aggregates only, no per-stock scores)."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

here = Path(__file__).resolve().parent
exec(compile((here / "replay_shadow.py").read_text().split("# 2) decisions")[0], str(here / "replay_shadow.py"), "exec"))
pr = pr[pr.session >= START_DECIDE]
gap = (O / C.shift(1) - 1).sub(spy_gap, axis=0)
fwd = (C.shift(-4) / O - 1)
fwd = fwd.sub(fwd["SPY"], axis=0)
look = lambda M, d, s: M.stack().rename("v").reindex(pd.MultiIndex.from_arrays([d, s])).values
pr["gap"] = look(gap, pr.session, pr.symbol)


def t_daily(x):
    x = x.dropna()
    return float(x.mean()), float(x.mean() / x.std(ddof=1) * np.sqrt(len(x)))


d = pr.dropna(subset=["gap"])
d = d[d.groupby("session").symbol.transform("size") >= 20].copy()
ic = d.groupby("session")[["pred_gap", "gap"]].apply(lambda g: g.pred_gap.corr(g.gap, method="spearman"))
d["q"] = d.groupby("session").pred_gap.transform(lambda x: np.ceil(x.rank(pct=True) * 5))
qday = d.groupby(["session", "q"]).gap.mean().unstack()
m, t = t_daily(ic)
sm, st_ = t_daily(qday[5] - qday[1])

# accumulated score (what the strategy uses) -> five sessions after the open, liquid names only
pg = pd.concat(preds).groupby(["session", "symbol"]).pred_gap.mean().unstack()
pg = pg.reindex(sessions[(sessions >= pg.index.min()) & (sessions <= END)])
acc = pg.fillna(0).ewm(halflife=sh.RULES["hl"], adjust=False).mean()
act = pg.notna().rolling(20, min_periods=1).max() > 0
dv = (C * V).shift(1).rolling(20).median().reindex_like(acc)
u = acc.where(act & (dv >= sh.RULES["uni_dv"]))
u = u[u.index >= START_DECIDE]
q = np.ceil(u.rank(axis=1, pct=True) * 5)
f5 = fwd.reindex(index=u.index, columns=u.columns)
aq = pd.DataFrame({k: f5.where(q == k).mean(axis=1) for k in range(1, 6)}).dropna()
x = aq[5] - aq[1]
blk = x.groupby(np.arange(len(x)) // 5).mean()                      # 5-session blocks: the windows overlap
am, at = t_daily(blk)
ab = pd.read_parquet(Q / "s610_search/ablation.parquet")
tune = lambda g: g[(g.date < "2026-07-01") | (g.date >= "2026-10-01")]
abl = []
for key, label in (("full", "With sentiment filter"), ("no_610_no_news", "Without news and sentiment")):
    g = ab[ab.case == key]
    r, r2 = g.short_ret - .001, tune(g).short_ret - .001
    abl.append({"label": label, "signals": len(g), "win": round(float((r > 0).mean() * 100)), "avg": round(float(r.mean() * 100), 1),
                "avg_untuned": round(float(r2.mean() * 100), 1)})
out = {"from": str(d.session.min().date()), "to": str(d.session.max().date()), "mornings": int(d.session.nunique()), "scored": int(len(d)),
       "ic": round(m, 3), "ic_t": round(t, 1), "ic_positive_days": round(float((ic > 0).mean() * 100)),
       "ic_monthly": {str(k): round(float(v), 3) for k, v in ic.groupby(ic.index.to_period("M")).mean().items()},
       "gap_by_quintile": [round(float(v) * 100, 3) for v in qday.mean()], "gap_spread": round(sm * 100, 2), "gap_spread_t": round(st_, 1),
       "after_by_quintile": [round(float(v) * 100, 2) for v in aq.mean()], "after_spread": round(float(x.mean()) * 100, 2), "after_spread_t": round(at, 1),
       "ablation": abl}
p = ROOT / "backend/data/charts/financial_sentiment_summary.json"
p.write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
