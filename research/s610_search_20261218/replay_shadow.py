#!/usr/bin/env python3
"""Replay the live shadow job day by day, as if it had started on 2026-06-01.

Every session uses only what the live job would have had before that open:
  610  : ridge (alpha 30) refit each day on all earlier labelled overnight-news events (MiniLM embeddings,
         label = opening gap minus SPY's, clipped at the 1st/99th percentile), predicting that morning's events
  rules: app.research.s610_shadow.decide / variant_signals / score -- the frozen live code, imported unchanged
  earnings: SEC 8-K item 2.02 acceptance times (public when accepted) -> reaction session
Note: June was never used by any search (the panel starts 2026-07-01), so June is a clean out-of-sample month.
% of capital: 20% per trade, at most 5 open (scaled down when more). Output: replay_ledger.parquet."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.research import s610_shadow as sh  # noqa: E402

Q = Path.home() / "QuantLocal"
START_PRED, START_DECIDE, END = "2026-05-11", "2026-06-01", "2026-12-17"

ev = pd.read_parquet(Q / "news_alpha_data/events_all.parquet", columns=["symbol", "session", "gap"])
emb = np.load(Q / "news_alpha_data/emb_all.npy")
assert len(ev) == len(emb)
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-01-01"]
bars["date"] = pd.to_datetime(bars.date)
C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
O, H, V = (bars.pivot(index="date", columns="symbol", values=k).reindex_like(C) for k in ("open", "high", "volume"))
sessions = C.index
spy_gap = O["SPY"] / C["SPY"].shift(1) - 1
sess = pd.to_datetime(ev.session)
y = (ev.gap.values - sess.map(spy_gap).values)

# earnings reaction sessions (8-K 2.02): accepted at/after 09:30 ET -> next session
f = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
tt = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
day = tt.dt.tz_localize(None).dt.normalize()
after = (tt.dt.hour * 60 + tt.dt.minute) >= 570
react_idx = np.where(after, sessions.searchsorted(day, side="right"), sessions.searchsorted(day))
earn = pd.DataFrame({"symbol": f.symbol.values, "ri": react_idx})

# 1) 610 predictions, refit every session on strictly earlier events
preds = []
for d in sessions[(sessions >= START_PRED) & (sessions <= END)]:
    tr = (sess < d).values & np.isfinite(y)
    te = (sess == d).values
    if te.sum() == 0 or tr.sum() < 2000:
        continue
    lo, hi = np.nanquantile(y[tr], [.01, .99])
    p = Ridge(alpha=sh.RULES["ridge_alpha"]).fit(emb[tr], np.clip(y[tr], lo, hi)).predict(emb[te])
    preds.append(pd.DataFrame({"symbol": ev.symbol.values[te], "session": d, "pred_gap": p}))
pr = pd.concat(preds)
pr = pr.groupby(["session", "symbol"]).pred_gap.mean().reset_index()     # one value per stock and morning
print(f"610 refit on {pr.session.nunique()} mornings, {len(pr)} stock-mornings", flush=True)

# 2) decisions with the frozen live code
pg_all = pr.pivot(index="session", columns="symbol", values="pred_gap")
pg_all = pg_all.reindex(sessions[(sessions >= pg_all.index.min()) & (sessions <= END)])
dvC = (C * V)
sigs = []
for d in sessions[(sessions >= START_DECIDE) & (sessions <= END)]:
    i = sessions.get_loc(d)
    pg = pg_all.loc[:d]
    dv = dvC[dvC.index < d].iloc[-20:].median()
    ers = set(earn.symbol[(earn.ri >= i - sh.RULES["no_earn_sessions"]) & (earn.ri <= i)])
    base = sh.decide(pg, C, dv, ers, d)
    for s in base + sh.variant_signals(base, H, C, d):
        sigs.append(s)
L = pd.DataFrame(sigs)
res = [sh.score(s, O, C) for s in sigs]
L["short_ret"] = [r["short_ret"] if r else np.nan for r in res]
L["exit_date"] = [r["exit_date"] if r else None for r in res]
L["date"] = pd.to_datetime(L.entry_date)
L.to_parquet(Q / "s610_search/replay_ledger.parquet", index=False)


def capital(t):
    t = t.dropna(subset=["short_ret"]).sort_values("date")
    d0 = sessions.get_indexer(t.date)
    ex = d0 + 4
    live = np.zeros(len(sessions) + 10)
    for a, b in zip(d0, ex):
        live[a:b + 1] += 1
    sc = np.minimum(1, 5 / live[d0])
    pnl = pd.Series(0.2 * (t.short_ret.values - .001) * sc, index=sessions[ex]).groupby(level=0).sum()
    pnl = pnl.reindex(sessions[(sessions >= START_DECIDE) & (sessions <= END)]).fillna(0)
    e = (1 + pnl).cumprod()
    mon = (1 + pnl).groupby(pnl.index.to_period("M")).prod() - 1
    return e.iloc[-1] - 1, (e / e.cummax() - 1).min(), mon


print("\nREPLAY of the live shadow job from 2026-06-01 (10 bp round trip; June = never used by any search)")
for rid in ("S10", "S10R", "S5"):
    t = L[L.rule == rid]
    done = t.dropna(subset=["short_ret"])
    tot, dd, mon = capital(t)
    r = done.short_ret - .001
    print(f"{rid:4s} trades {len(done):3d} win {(r > 0).mean() * 100:3.0f}% avg {r.mean() * 100:+.2f}% | capital {tot * 100:+7.1f}% maxDD {dd * 100:5.1f}% | "
          + " ".join(f"{str(k)[5:]}:{v * 100:+.1f}%" for k, v in mon.items()))
    jun = done[done.date < "2026-07-01"]
    print(f"      June only: trades {len(jun)} win {((jun.short_ret - .001) > 0).mean() * 100:.0f}% avg {(jun.short_ret - .001).mean() * 100:+.2f}%")
