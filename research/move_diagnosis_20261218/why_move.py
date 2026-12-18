#!/usr/bin/env python3
"""Big single-day moves of liquid names, diagnosed by cause: sector-wide vs stock-specific, with or without own news,
after a run-up or not; then what the stock did next relative to its peers."""
import numpy as np
import pandas as pd
from pathlib import Path

Q = Path.home() / "QuantLocal"
d = pd.read_parquet(Q / "long_daily/daily_2025on.parquet")
d["date"] = pd.to_datetime(d.date)
dv = (d.close * d.volume).groupby(d.symbol).median()
liq = dv[dv > 3e8].index  # liquid names only
d = d[d.symbol.isin(liq)]
C = d.pivot(index="date", columns="symbol", values="close").sort_index()
O = d.pivot(index="date", columns="symbol", values="open").reindex_like(C)
R = C.pct_change()
print("names", C.shape[1], "days", C.shape[0])

# peers: 8 most correlated names over the prior 120 days, refreshed monthly (no look-ahead)
peer = pd.DataFrame(np.nan, index=R.index, columns=R.columns)
months = R.index.to_period("M")
for m in months.unique():
    idx = R.index[months == m]
    hist = R.loc[:idx[0]].iloc[-121:-1]
    if len(hist) < 60:
        continue
    cm = hist.corr(min_periods=50).values
    np.fill_diagonal(cm, np.nan)
    cm = np.nan_to_num(cm, nan=-9)
    top = np.argsort(-cm, axis=1)[:, :8]
    rv = R.loc[idx].values
    peer.loc[idx] = np.nanmean(rv[:, top], axis=2)
idio = R - peer

# own news in the window (prior close 16:00 ET .. today 16:00 ET)
n = pd.read_parquet(Q / "news_alpha_data/news.parquet", columns=["created_at", "symbols"])
n["t"] = pd.to_datetime(n.created_at, utc=True).dt.tz_convert("America/New_York")
n["day"] = (n.t + pd.Timedelta(hours=8)).dt.normalize().dt.tz_localize(None)  # after 16:00 counts for next day
n = n.explode("symbols")
has = set(zip(n.symbols, n.day))
news_start, news_end = n.day.min(), n.day.max()

fwd = {h: (C.shift(-h) / C - 1) - (peer.rolling(h).sum().shift(-h)) for h in (1, 5, 10)}  # vs peers
fwd_abs = {h: C.shift(-h) / C - 1 for h in (1, 5, 10)}
run5 = C / C.shift(5) - 1
rows = []
for dt in R.index:
    if not (news_start + pd.Timedelta(days=2) <= dt <= news_end):
        continue
    r = R.loc[dt]
    for s in r.index[(r.abs() > .05).values]:
        p, i = peer.at[dt, s], idio.at[dt, s]
        if np.isnan(p):
            continue
        rows.append(dict(date=dt, s=s, r=r[s], peer=p, idio=i, run5=run5.at[dt, s] - r[s],
                         news=(s, dt) in has, **{f"f{h}": fwd[h].at[dt, s] for h in fwd},
                         **{f"a{h}": fwd_abs[h].at[dt, s] for h in fwd_abs}))
E = pd.DataFrame(rows).dropna(subset=["f1"])
E["side"] = np.where(E.r > 0, "UP", "DOWN")
E["kind"] = np.where(E.peer.abs() >= E.r.abs() * .5, "sector", np.where(E.news, "own-news", "no-news"))
E["runup"] = np.where(E.run5 * np.sign(E.r) < -.05, "after opposite run", "plain")
E.to_parquet(Path(__file__).with_name("moves.parquet"))


def tab(g):
    out = g.groupby(["side", "kind"]).agg(n=("f1", "size"), next1=("f1", "mean"), next5=("f5", "mean"),
                                           next10=("f10", "mean"),
                                           cont5=("f5", lambda x: (np.sign(x) == np.sign(g.loc[x.index, "r"])).mean()))
    for c in ("next1", "next5", "next10"):
        out[c] = (out[c] * 100).round(2)
    out["cont5"] = (out.cont5 * 100).round(0)
    return out


pd.set_option("display.width", 200)
print(f"events {len(E)}  window {news_start.date()}..{news_end.date()}  (next-N returns vs the stock's peers, %)")
print(tab(E))
print("\nDOWN days that came right after a 5-day run-up of >5% (sell-the-news shape):")
print(tab(E[E.runup == "after opposite run"]))
for half, g in (("May-Aug", E[E.date < "2026-09-01"]), ("Sep-Dec", E[E.date >= "2026-09-01"])):
    print("\n", half); print(tab(g))
