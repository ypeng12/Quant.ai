#!/usr/bin/env python3
"""Earnings after a run-up: is the reaction day more likely down, and can you short it in time?
Events: 8-K item 2.02 (earnings release) for the names we have, reaction day = filing day (or next day if after 16:00 ET).
For the reporting stock and for its 8 most-correlated peers (prior 120 days), market-relative (minus SPY):
  run5   close(t-6) -> close(t-1)        how far it ran into the report
  hold   close(t-1) -> close(t)          short at the close BEFORE the report (holds the overnight gap)
  gap    close(t-1) -> open(t)
  after  open(t)    -> close(t+4)        short at the open of the reaction day, ride 5 sessions
"""
import numpy as np
import pandas as pd
from pathlib import Path

Q = Path.home() / "QuantLocal"
d = pd.read_parquet(Q / "long_daily/daily.parquet")
d = d[d.date >= "2024-10-01"]
d["date"] = pd.to_datetime(d.date)
dv = (d.close * d.volume).groupby(d.symbol).median()
d = d[d.symbol.isin(dv[dv > 2e8].index) | (d.symbol == "SPY")]
C = d.pivot(index="date", columns="symbol", values="close").sort_index()
O = d.pivot(index="date", columns="symbol", values="open").reindex_like(C)
R = C.pct_change()
spy_c, spy_o = C["SPY"], O["SPY"]

f = pd.read_parquet(Q / "stock_dossier/filings_all.parquet")
f = f[(f.form == "8-K") & f["items"].astype(str).str.contains("2.02")]
t = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
f = f.assign(react=np.where(t.dt.hour >= 16, (t + pd.Timedelta(days=1)).dt.normalize(), t.dt.normalize()))
f["react"] = pd.to_datetime(f.react).dt.tz_localize(None)
idx = C.index


def meas(s, i):
    if i < 21 or i + 4 >= len(idx) or s not in C:
        return None
    c, o = C[s].values, O[s].values
    sc, so = spy_c.values, spy_o.values
    run5 = (c[i - 1] / c[i - 6] - 1) - (sc[i - 1] / sc[i - 6] - 1)
    run20 = (c[i - 1] / c[i - 21] - 1) - (sc[i - 1] / sc[i - 21] - 1)
    hold = (c[i] / c[i - 1] - 1) - (sc[i] / sc[i - 1] - 1)
    gap = (o[i] / c[i - 1] - 1) - (so[i] / sc[i - 1] - 1)
    after = (c[i + 4] / o[i] - 1) - (sc[i + 4] / so[i] - 1)
    if not np.all(np.isfinite([run5, run20, hold, gap, after])):
        return None
    return dict(run5=run5, run20=run20, hold=hold, gap=gap, after=after)


rows = []
corr_cache = {}
for e in f.itertuples():
    i = idx.searchsorted(e.react)
    if i >= len(idx) or e.symbol not in C:
        continue
    m = meas(e.symbol, i)
    if m:
        rows.append(dict(date=idx[i], s=e.symbol, rep=e.symbol, who="own", **m))
    mon = str(idx[i])[:7]
    if mon not in corr_cache:
        corr_cache[mon] = R.iloc[max(0, i - 121):i - 1].corr(min_periods=80)
    cm = corr_cache[mon]
    if e.symbol in cm:
        peers = cm[e.symbol].drop([e.symbol, "SPY"], errors="ignore").dropna().nlargest(8)
        for p in peers.index:
            m = meas(p, i)
            if m:
                rows.append(dict(date=idx[i], s=p, rep=e.symbol, who="peer", **m))
E = pd.DataFrame(rows).drop_duplicates(["date", "s", "who"])
E.to_parquet(Path(__file__).with_name("earn_events.parquet"))
E["bucket"] = pd.cut(E.run5, [-9, -.05, 0, .05, .10, 9], labels=["ran <-5%", "-5..0", "0..+5%", "+5..+10%", "ran >+10%"])
E["period"] = np.where(E.date < "2026-01-01", "2025H2", np.where(E.date < "2026-07-01", "2026H1", "2026H2"))


def tab(g):
    return g.groupby("bucket", observed=True).agg(
        n=("hold", "size"), days=("date", "nunique"),
        down_day=("hold", lambda x: round((x < 0).mean() * 100)),
        short_before=("hold", lambda x: round(-x.mean() * 100, 2)),
        gap=("gap", lambda x: round(x.mean() * 100, 2)),
        short_after_open=("after", lambda x: round(-x.mean() * 100, 2)),
        after_gapdown=("after", lambda x: round(-x[g.loc[x.index, "gap"] < -.02].mean() * 100, 2)))


pd.set_option("display.width", 220)
print(f"earnings events {E[E.who == 'own'].shape[0]} own, {E[E.who == 'peer'].shape[0]} peer reactions, {E.date.min().date()}..{E.date.max().date()}")
print("columns: down_day = % of reaction days that closed down vs SPY; short_before = avg % made shorting at the prior close;"
      "\n         short_after_open = avg % shorting at the reaction-day open, 5 sessions; after_gapdown = same, only when it gapped down >2%")
for who in ("own", "peer"):
    print(f"\n=== {who.upper()} reaction by how far the stock ran in the 5 days before ===")
    print(tab(E[E.who == who]))
    for per in ("2025H2", "2026H1", "2026H2"):
        g = E[(E.who == who) & (E.period == per)]
        hot = g[g.run5 > .05]
        print(f"   {per}: ran >5% n={len(hot):4d}  down_day {(hot.hold < 0).mean() * 100:3.0f}%  short_before {-hot.hold.mean() * 100:+.2f}%  "
              f"short_after_open {-hot.after.mean() * 100:+.2f}%   | all: down_day {(g.hold < 0).mean() * 100:3.0f}% short_before {-g.hold.mean() * 100:+.2f}%")
