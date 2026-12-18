#!/usr/bin/env python3
"""Sector / story patterns on recent data, point-in-time story groups, every variant reported (no cherry picking).
Story groups: each month, liquid names clustered on market-removed daily returns of the prior 120 sessions (average
linkage, distance 1-corr <= 0.75, groups >= 4 names). Windows: first 2025-03..2026-06-16, test (recent half) 2026-06-17..
All P&L market-relative (minus SPY) unless the trade is itself hedged, 5 bp/side, per-day averaged, t-stat over days.
P1 earnings laggards: reporter moves >5% vs SPY on its reaction day; same-story peers that moved <1/4 as much
   -> trade the peer in the reporter's direction (catch-up) from that close, hold k   [negative = peers were right]
P2 story shock day: story average beats/loses SPY by >3% in a day -> trade the story the same direction from the close
   (continuation; negative = reversal), split by the story's 5-day run before
P3 within-story reversal: 5-day return vs own story; long the bottom 10%, short the top 10% (hedged by construction),
   rebalanced every 5 sessions
P4 story momentum: 20-day story return; long top 3 stories, short bottom 3, rebalanced every 5 / 10 sessions
P5 lead-lag: the story's 3 biggest names move >2% vs SPY together -> the rest of the story the next day,
   close->next open and next open->close
"""
import numpy as np
import pandas as pd
from pathlib import Path
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

Q = Path.home() / "QuantLocal"
H, S0 = "2026-06-17", "2025-03-01"
COST = .0005
d = pd.read_parquet(Q / "long_daily/daily.parquet")
d = d[d.date >= "2024-08-01"]
d["date"] = pd.to_datetime(d.date)
dvs = (d.close * d.volume).groupby(d.symbol).median()
d = d[d.symbol.isin(dvs[dvs > 1e8].index) | (d.symbol == "SPY")]
C = d.pivot(index="date", columns="symbol", values="close").sort_index()
O = d.pivot(index="date", columns="symbol", values="open").reindex_like(C)
idx = C.index
spy = C.pop("SPY"); spyo = O.pop("SPY")
R = C.pct_change()
X = R.sub(spy.pct_change(), axis=0)                 # market-relative daily return
ON = (O / C.shift() - 1).sub(spyo / spy.shift() - 1, axis=0)      # close -> open, relative
ID = (C / O - 1).sub(spy / spyo - 1, axis=0)                      # open -> close, relative
DV = dvs.reindex(C.columns)

# point-in-time monthly story labels
LAB = pd.DataFrame(np.nan, index=idx, columns=C.columns)
months = idx.to_period("M")
for m in months.unique():
    rows = np.where(months == m)[0]
    i0 = rows[0]
    if i0 < 121:
        continue
    hist = X.iloc[i0 - 120:i0]
    hist = hist.loc[:, hist.notna().mean() > .95]
    cm = hist.corr().fillna(0).values
    np.fill_diagonal(cm, 1)
    lab = fcluster(linkage(squareform(1 - cm, checks=False), "average"), t=.75, criterion="distance")
    lab = pd.Series(lab, index=hist.columns)
    size = lab.map(lab.value_counts())
    lab = lab.where(size >= 4)
    LAB.iloc[rows] = np.broadcast_to(lab.reindex(C.columns).values, (len(rows), C.shape[1]))
print("names", C.shape[1], "| stories per month ~", int(LAB.iloc[-1].nunique()))
LAB.to_parquet(Path(__file__).with_name("story_labels.parquet"))
import sys
if "--labels-only" in sys.argv:
    raise SystemExit


def win(dates):
    dates = pd.DatetimeIndex(dates)
    return np.where(dates >= H, "test", np.where(dates >= S0, "first", "pre"))


def report(name, daily):
    """daily: Series of per-day P&L (date -> return of that day's trades / portfolio)."""
    s = daily.dropna()
    s = s[s.index >= S0]
    out = []
    for w in ("first", "test"):
        z = s[win(s.index) == w]
        if len(z) < 8:
            out.append(f"{w}: n/a ({len(z)})")
            continue
        t = z.mean() / (z.std() + 1e-12) * np.sqrt(len(z))
        out.append(f"{w}: days {len(z):3d} avg {z.mean() * 100:+.2f}% t {t:+.1f}")
    print(f"  {name:58s} | " + " | ".join(out))
    return s


def fwd(k):   # relative return from close t to close t+k
    return (C.shift(-k) / C - 1).sub(spy.shift(-k) / spy - 1, axis=0)


# ---------- P1 earnings laggards
f = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
t = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
f["react"] = pd.to_datetime(np.where((t.dt.hour * 60 + t.dt.minute) >= 570, (t + pd.Timedelta(days=1)).dt.normalize(), t.dt.normalize())).tz_localize(None)
f = f[f.symbol.isin(C.columns) & (f.react >= S0)]
F = {k: fwd(k) for k in (1, 3, 5, 10)}
print("\nP1 earnings laggards (peer traded in the reporter's direction, from the reaction-day close):")
rows = []
for e in f.itertuples():
    i = idx.searchsorted(e.react)
    if i >= len(idx) - 1:
        continue
    g = LAB.iloc[i][e.symbol]
    rm = X.iloc[i][e.symbol]
    if not np.isfinite(g) or not np.isfinite(rm) or abs(rm) < .05:
        continue
    peers = LAB.columns[(LAB.iloc[i] == g).values].drop(e.symbol)
    for p in peers:
        pm = X.iloc[i][p]
        if np.isfinite(pm):
            rows.append(dict(date=idx[i], sign=np.sign(rm), lag=pm * np.sign(rm) < abs(rm) / 4, up=rm > 0,
                             **{f"k{k}": F[k].iloc[i][p] * np.sign(rm) for k in F}))
P1 = pd.DataFrame(rows)
for k in (1, 3, 5, 10):
    for sub, m in (("all directions", P1.lag), ("reporter UP", P1.lag & P1.up), ("reporter DOWN", P1.lag & ~P1.up)):
        report(f"laggard catch-up, {sub}, hold {k}", P1[m].groupby("date")[f"k{k}"].mean() - 2 * COST)

# ---------- story-level series
G = pd.DataFrame(index=idx)
gx = {}
for i, dt in enumerate(idx):
    lab = LAB.iloc[i]
    if lab.notna().sum() == 0:
        continue
    gx[dt] = X.iloc[i].groupby(lab).mean()
GX = pd.DataFrame(gx).T                     # date x story-id (ids are only comparable within a month)
print("\nP2 story shock day (trade the story in the shock's direction from the close):")
run5 = {}
rows = []
for i, dt in enumerate(idx[:-10]):
    if dt < pd.Timestamp(S0) or dt not in GX.index:
        continue
    lab = LAB.iloc[i]
    gm = GX.loc[dt].dropna()
    for g, v in gm.items():
        if abs(v) < .03:
            continue
        mem = lab.index[(lab == g).values]
        pre = X.iloc[i - 5:i][mem].sum().mean()
        rows.append(dict(date=dt, sign=np.sign(v), pre=pre * np.sign(v),
                         **{f"k{k}": F[k].iloc[i][mem].mean() * np.sign(v) for k in (1, 3, 5, 10)}))
P2 = pd.DataFrame(rows)
for k in (1, 3, 5, 10):
    for sub, m in (("DOWN shock, plain", (P2.sign < 0) & (P2.pre > -.05)), ("DOWN shock after a >5% run-up", (P2.sign < 0) & (P2.pre <= -.05)),
                   ("UP shock, plain", (P2.sign > 0) & (P2.pre < .05)), ("UP shock after a >5% run-up", (P2.sign > 0) & (P2.pre >= .05))):
        report(f"{sub}, hold {k}", P2[m].groupby("date")[f"k{k}"].mean() - 2 * COST)

# ---------- P3 within-story reversal / P4 story momentum (portfolios)
def portfolio(weights_on, every, hold_ret):
    """weights_on(i) -> Series of weights at close i; held for `every` sessions."""
    pnl = pd.Series(0.0, index=idx)
    prev = None
    for i in range(130, len(idx) - every, every):
        w = weights_on(i)
        if w is None or w.abs().sum() == 0:
            continue
        r = (C.iloc[i + every] / C.iloc[i] - 1)
        hedge = spy.iloc[i + every] / spy.iloc[i] - 1
        gross = (w * (r.reindex(w.index) - hedge)).sum()
        turn = w.abs().sum() if prev is None else (w.sub(prev, fill_value=0)).abs().sum()
        pnl.iloc[i + every] = gross - turn * COST
        prev = w
    return pnl[pnl != 0]


def w_rev(i, q=.1):
    lab = LAB.iloc[i]
    r5 = X.iloc[i - 4:i + 1].sum()
    rel = (r5 - r5.groupby(lab).transform("mean")).where(lab.notna()).dropna()
    lo, hi = rel.quantile(q), rel.quantile(1 - q)
    w = pd.Series(0.0, index=rel.index)
    w[rel <= lo] = 1; w[rel >= hi] = -1
    return w / w.abs().sum() * 2


print("\nP3 within-story reversal (long laggards vs own story, short leaders):")
report("5-day residual vs story, deciles, rebalance 5", portfolio(w_rev, 5, None))
report("5-day residual vs story, quintiles, rebalance 5", portfolio(lambda i: w_rev(i, .2), 5, None))
report("5-day residual vs story, deciles, rebalance 10", portfolio(w_rev, 10, None))


def w_mom(i, n=3, look=20):
    lab = LAB.iloc[i]
    r = X.iloc[i - look + 1:i + 1].sum()
    gr = r.groupby(lab).mean()
    gr = gr[lab.value_counts().reindex(gr.index) >= 4]
    if len(gr) < 2 * n:
        return None
    top, bot = gr.nlargest(n).index, gr.nsmallest(n).index
    w = pd.Series(0.0, index=lab.dropna().index)
    for g in top:
        mem = lab.index[(lab == g).values]; w[mem] += 1 / len(mem) / n
    for g in bot:
        mem = lab.index[(lab == g).values]; w[mem] -= 1 / len(mem) / n
    return w


print("\nP4 story momentum (long 3 strongest stories, short 3 weakest):")
for look in (5, 20, 60):
    for every in (5, 10):
        report(f"look {look}d, rebalance {every}", portfolio(lambda i, l=look: w_mom(i, 3, l), every, None))

# ---------- P5 lead-lag
print("\nP5 lead-lag (3 biggest names of a story move >2% together -> rest of the story next day):")
rows = []
for i, dt in enumerate(idx[:-2]):
    if dt < pd.Timestamp(S0):
        continue
    lab = LAB.iloc[i]
    for g in lab.dropna().unique():
        mem = lab.index[(lab == g).values]
        if len(mem) < 6:
            continue
        lead = DV[mem].nlargest(3).index
        lm = X.iloc[i][lead]
        if not (lm.abs() > .02).all() or not (np.sign(lm) == np.sign(lm.iloc[0])).all():
            continue
        s = np.sign(lm.iloc[0])
        rest = mem.drop(lead)
        rows.append(dict(date=dt, up=s > 0, same=X.iloc[i][rest].mean() * s, on=ON.iloc[i + 1][rest].mean() * s,
                         intra=ID.iloc[i + 1][rest].mean() * s, both=(F[1].iloc[i][rest].mean()) * s))
P5 = pd.DataFrame(rows)
for col, nm in (("on", "close -> next open"), ("intra", "next open -> close"), ("both", "close -> next close")):
    for sub, m in (("leaders UP", P5.up), ("leaders DOWN", ~P5.up)):
        report(f"{nm}, {sub}", P5[m].groupby("date")[col].mean() - (2 * COST if col != "both" else 2 * COST))
