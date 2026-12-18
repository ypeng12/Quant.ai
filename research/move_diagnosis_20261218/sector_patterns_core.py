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

LAB = pd.read_parquet(Path(__file__).with_name("story_labels.parquet"))

def portfolio(weights_on, every, hold_ret=None):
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


