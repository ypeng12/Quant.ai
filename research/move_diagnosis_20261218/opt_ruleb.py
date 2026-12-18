#!/usr/bin/env python3
"""Optimise the earnings-peer short (rule B) on recent data. Design 2025-01..2026-06-16, test 2026-06-17.. (recent half).
Per (reporter, peer) event: run-ups, opening gap, the reporter's own gap, correlation rank, ATR, and the path after a
short at the open with stops (gap fill = previous close, or k x ATR above entry; stop checked on the daily high, filled at
the stop or at the open if it gaps through) for holds of 1..10 sessions. All returns market-relative (minus SPY), 5bp/side.
Scoring: per entry date average (events cluster on days), t-stat across dates; >= 15 dates required.
"""
import itertools
import numpy as np
import pandas as pd
from pathlib import Path

Q = Path.home() / "QuantLocal"
H = "2026-06-17"
d = pd.read_parquet(Q / "long_daily/daily.parquet")
d = d[d.date >= "2024-09-01"]
d["date"] = pd.to_datetime(d.date)
dv = (d.close * d.volume).groupby(d.symbol).median()
d = d[d.symbol.isin(dv[dv > 1e8].index) | (d.symbol == "SPY")]
P = {k: d.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "low", "close")}
C, O, Hh, L = P["close"], P["open"].reindex_like(P["close"]), P["high"].reindex_like(P["close"]), P["low"].reindex_like(P["close"])
idx = C.index
R = C.pct_change()
tr = np.maximum(Hh - L, np.maximum((Hh - C.shift()).abs(), (L - C.shift()).abs()))
ATR = (tr.rolling(14).mean() / C).shift(1)
f = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
t = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
f["react"] = pd.to_datetime(np.where((t.dt.hour * 60 + t.dt.minute) >= 570, (t + pd.Timedelta(days=1)).dt.normalize(), t.dt.normalize())).tz_localize(None)
f = f[(f.react >= "2025-01-01") & f.symbol.isin(C.columns)].drop_duplicates(["symbol", "react"])
spyC, spyO = C["SPY"].values, O["SPY"].values
HOLDS = (1, 2, 3, 5, 7, 10)
STOPS = ("none", "gapfill", "atr1", "atr2", "atr3")
rows, cc = [], {}
reporters_by_day = f.groupby(f.react.map(lambda x: idx[min(idx.searchsorted(x), len(idx) - 1)])).symbol.apply(set).to_dict()
for e in f.itertuples():
    i = idx.searchsorted(e.react)
    if i < 125 or i + 10 >= len(idx):
        continue
    key = str(idx[i])[:7]
    if key not in cc:
        cc[key] = R.iloc[i - 121:i - 1].drop(columns="SPY").corr(min_periods=80)
    cm = cc[key]
    if e.symbol not in cm:
        continue
    rs = e.symbol
    rep_gap = O[rs].iloc[i] / C[rs].iloc[i - 1] - 1 - (spyO[i] / spyC[i - 1] - 1)
    rep_run5 = C[rs].iloc[i - 1] / C[rs].iloc[i - 6] - 1 - (spyC[i - 1] / spyC[i - 6] - 1)
    for rank, p in enumerate(cm[rs].drop(rs).dropna().nlargest(15).index, 1):
        if p in reporters_by_day.get(idx[i], ()):
            continue
        c, o, h = C[p].values, O[p].values, Hh[p].values
        if not np.all(np.isfinite([c[i - 21], c[i - 1], o[i], c[i + 10]])):
            continue
        sr = lambda a, b: spyC[b] / spyC[a] - 1
        ev = dict(date=idx[i], rep=rs, s=p, rank=rank, corr=cm.at[rs, p], rep_gap=rep_gap, rep_run5=rep_run5,
                  run5=c[i - 1] / c[i - 6] - 1 - sr(i - 6, i - 1), run20=c[i - 1] / c[i - 21] - 1 - sr(i - 21, i - 1),
                  gap=o[i] / c[i - 1] - 1 - (spyO[i] / spyC[i - 1] - 1), atr=ATR[p].iloc[i])
        entry = o[i]
        for st in STOPS:
            lvl = {"none": np.inf, "gapfill": c[i - 1], "atr1": entry * (1 + ev["atr"]), "atr2": entry * (1 + 2 * ev["atr"]),
                   "atr3": entry * (1 + 3 * ev["atr"])}[st]
            stopped_at = None
            for j in range(10):
                k = i + j
                if h[k] >= lvl:
                    stopped_at = (j, max(lvl, o[k]) if j > 0 else lvl)
                    break
            for hd in HOLDS:
                if stopped_at and stopped_at[0] < hd:
                    j, px = stopped_at
                    k = i + j
                    spy_end = spyC[k]
                else:
                    k = i + hd - 1
                    px, spy_end = c[k], spyC[k]
                ev[f"{st}_{hd}"] = -(px / entry - 1 - (spy_end / spyO[i] - 1)) - .001
        rows.append(ev)
E = pd.DataFrame(rows).drop_duplicates(["date", "s"]).reset_index(drop=True)
E.to_parquet(Path(__file__).with_name("ruleb_events.parquet"))
print("peer events", len(E), "dates", E.date.nunique())
des, tst = (E.date < H).values, (E.date >= H).values
dcode = E.date.values


def tstat(pnl, mask):
    s = pd.Series(pnl[mask]).groupby(dcode[mask]).mean()
    if len(s) < 15:
        return np.nan, len(s), np.nan
    return s.mean() / (s.std() + 1e-9) * np.sqrt(len(s)), len(s), s.mean()


GRID = dict(run5=[.05, .075, .10, .15, .20], gap=[0, -.01, -.02, -.04, -.06], rep=["any", "rep_down", "rep_up", "rep_ran"],
            hold=list(HOLDS), stop=list(STOPS), peers=[5, 8, 15], corr=[0, .5, .7])
res = []
for run5, gap, rep, hold, stop, peers, corr in itertools.product(*GRID.values()):
    m = (E.run5.values > run5) & (E.gap.values < gap) & (E["rank"].values <= peers) & (E["corr"].values >= corr)
    if rep == "rep_down":
        m &= E.rep_gap.values < 0
    elif rep == "rep_up":
        m &= E.rep_gap.values > 0
    elif rep == "rep_ran":
        m &= E.rep_run5.values > .05
    pnl = E[f"{stop}_{hold}"].values
    td, nd, md = tstat(pnl, m & des)
    tt, nt, mt = tstat(pnl, m & tst)
    res.append(dict(run5=run5, gap=gap, rep=rep, hold=hold, stop=stop, peers=peers, corr=corr,
                    t_des=td, days_des=nd, avg_des=md, t_tst=tt, days_tst=nt, avg_tst=mt))
X = pd.DataFrame(res).dropna(subset=["t_des"])
X.to_parquet(Path(__file__).with_name("ruleb_grid.parquet"))
ok = X.dropna(subset=["t_tst"])
print(f"configs {len(X)}; with test data {len(ok)}; rank corr design t vs test t: {ok.t_des.corr(ok.t_tst, method='spearman'):+.2f}")
top = ok.sort_values("t_des", ascending=False)
for nm, sl in (("top 20", slice(0, 20)), ("top 100", slice(0, 100)), ("all", slice(None))):
    g = top.iloc[sl]
    print(f"  {nm:8s} by design: test t median {g.t_tst.median():+.2f}, test avg/day median {g.avg_tst.median() * 100:+.2f}%, share positive {(g.avg_tst > 0).mean() * 100:.0f}%")
pd.set_option("display.width", 250)
cols = ["run5", "gap", "rep", "hold", "stop", "peers", "corr", "t_des", "days_des", "avg_des", "t_tst", "days_tst", "avg_tst"]
print("\ntop 15 by design t:")
print(top[cols].head(15).round(3).to_string(index=False))
print("\nfrozen rule B (run5 .10, gap -.02, any, hold 5, no stop, 8 peers, corr 0):")
print(X[(X.run5 == .10) & (X.gap == -.02) & (X.rep == "any") & (X.hold == 5) & (X.stop == "none") & (X.peers == 8) & (X["corr"] == 0)][cols].round(3).to_string(index=False))
print("\nmarginal effect of each choice (median test t over all configs with that value):")
for k in GRID:
    print(f"  {k:6s} " + "  ".join(f"{v}: des {ok[ok[k] == v].t_des.median():+.2f} / tst {ok[ok[k] == v].t_tst.median():+.2f}" for v in GRID[k]))
