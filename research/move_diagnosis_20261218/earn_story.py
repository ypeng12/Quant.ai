#!/usr/bin/env python3
"""Stories and sectors, recent data only.
1) Story groups: liquid names clustered by how their daily returns moved together in the last half year (2026-06-17..);
   each group named by its biggest members, with its half-year path and its earnings behaviour.
2) Earnings after a run-up, own and same-story peers, recent half year first, 2025-01..2026-06 as a second sample.
3) Three fixed rules (no search), scored per window:
   A  short at the close before your own report when you ran >10% vs SPY in the 5 days before; cover next close
   B  peer of a reporter ran >10% in 5 days and gaps down >2% on the reaction day: short at the open, hold 5 sessions
   C  peer of a reporter ran >10% in 5 days: short at the close before the report, cover next close
Peers for the rules = 8 most-correlated names over the prior 120 days (no look-ahead).
"""
import numpy as np
import pandas as pd
from pathlib import Path
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

Q = Path.home() / "QuantLocal"
H = "2026-06-17"
d = pd.read_parquet(Q / "long_daily/daily.parquet")
d = d[d.date >= "2024-09-01"]
d["date"] = pd.to_datetime(d.date)
dvv = (d.close * d.volume)
dv = dvv.groupby(d.symbol).median()
d = d[d.symbol.isin(dv[dv > 1e8].index) | (d.symbol == "SPY")]
C = d.pivot(index="date", columns="symbol", values="close").sort_index()
O = d.pivot(index="date", columns="symbol", values="open").reindex_like(C)
R = C.pct_change()
idx = C.index
sc, so = C["SPY"].values, O["SPY"].values

# ---------- 1) story groups
rh = R.loc[H:].drop(columns="SPY")
rh = rh.loc[:, rh.notna().mean() > .95]
res = rh.sub(rh.mean(axis=1), axis=0)          # remove the common market move first
cm = res.corr().fillna(0).values
np.fill_diagonal(cm, 1)
Z = linkage(squareform(1 - cm, checks=False), "average")
lab = pd.Series(fcluster(Z, t=0.75, criterion="distance"), index=rh.columns)
dvr = dvv.groupby(d.symbol).median()
meta = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
sic = meta.drop_duplicates("symbol").set_index("symbol").sic_desc
stories = []
for g, mem in lab.groupby(lab):
    if len(mem) < 3:
        continue
    names = mem.index.tolist()
    big = dvr.reindex(names).sort_values(ascending=False).index[:5].tolist()
    path = (1 + rh[names].mean(axis=1)).cumprod()
    stories.append(dict(group=g, n=len(names), names=names, top=" ".join(big),
                        industry=sic.reindex(names).value_counts().index[0] if sic.reindex(names).notna().any() else "",
                        half_year=path.iloc[-1] - 1, max_dd=(path / path.cummax() - 1).min(),
                        last_month=path.iloc[-1] / path.iloc[-22] - 1))
S = pd.DataFrame(stories).sort_values("n", ascending=False)
story_of = {s: r.top for r in S.itertuples() for s in r.names}
print(f"story groups (clustered on {H}.. market-removed returns): {len(S)} groups with >=3 names, {sum(S.n)} names")
pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 60)
print(S[["n", "top", "industry", "half_year", "max_dd", "last_month"]].head(30).round(2).to_string(index=False))

# ---------- 2) earnings events
f = meta.copy()
t = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
f["react"] = pd.to_datetime(np.where(t.dt.hour >= 16, (t + pd.Timedelta(days=1)).dt.normalize(), t.dt.normalize())).tz_localize(None)
f = f[(f.react >= "2025-01-01") & f.symbol.isin(C.columns)].drop_duplicates(["symbol", "react"])


def meas(s, i):
    if i < 21 or i + 4 >= len(idx) or s not in C:
        return None
    c, o = C[s].values, O[s].values
    v = dict(run5=(c[i - 1] / c[i - 6] - 1) - (sc[i - 1] / sc[i - 6] - 1),
             hold=(c[i] / c[i - 1] - 1) - (sc[i] / sc[i - 1] - 1),
             gap=(o[i] / c[i - 1] - 1) - (so[i] / sc[i - 1] - 1),
             after=(c[i + 4] / o[i] - 1) - (sc[i + 4] / so[i] - 1))
    return v if np.all(np.isfinite(list(v.values()))) else None


rows, cc = [], {}
for e in f.itertuples():
    i = idx.searchsorted(e.react)
    if i >= len(idx):
        continue
    m = meas(e.symbol, i)
    if m:
        rows.append(dict(date=idx[i], s=e.symbol, rep=e.symbol, who="own", **m))
    key = str(idx[i])[:7]
    if key not in cc:
        cc[key] = R.iloc[max(0, i - 121):i - 1].drop(columns="SPY").corr(min_periods=80)
    cmx = cc[key]
    if e.symbol in cmx:
        for p in cmx[e.symbol].drop(e.symbol).dropna().nlargest(8).index:
            m = meas(p, i)
            if m:
                rows.append(dict(date=idx[i], s=p, rep=e.symbol, who="peer", **m))
E = pd.DataFrame(rows)
E = pd.concat([E[E.who == "own"], E[E.who == "peer"].drop_duplicates(["date", "s"])])
E = E[~((E.who == "peer") & E.set_index(["date", "s"]).index.isin(E[E.who == "own"].set_index(["date", "s"]).index))]
E["win"] = np.where(E.date >= H, "recent half", "2025-01..06/2026")
E["story"] = E.s.map(story_of).fillna("(other)")
E.to_parquet(Path(__file__).with_name("earn_story_events.parquet"))
E["bucket"] = pd.cut(E.run5, [-9, -.05, 0, .05, .10, 9], labels=["<-5%", "-5..0", "0..5", "5..10", ">10%"])
print(f"\nevents: own {sum(E.who == 'own')}, peer {sum(E.who == 'peer')}")
for who in ("own", "peer"):
    print(f"\n=== {who.upper()} reaction day vs SPY, by 5-day run-up before (short_before = avg % shorting at prior close) ===")
    print(E[E.who == who].groupby(["win", "bucket"], observed=True).agg(
        n=("hold", "size"), days=("date", "nunique"), down=("hold", lambda x: round((x < 0).mean() * 100)),
        short_before=("hold", lambda x: round(-x.mean() * 100, 2)), median=("hold", lambda x: round(-x.median() * 100, 2)),
        short_open_5d=("after", lambda x: round(-x.mean() * 100, 2))).to_string())

# ---------- 3) fixed rules
A = E[(E.who == "own") & (E.run5 > .10)].assign(pnl=lambda x: -x.hold)
B = E[(E.who == "peer") & (E.run5 > .10) & (E.gap < -.02)].assign(pnl=lambda x: -x.after)
Cr = E[(E.who == "peer") & (E.run5 > .10)].assign(pnl=lambda x: -x.hold)
print("\n=== fixed rules, per trade, vs SPY, 3bp/side cost ===")
for nm, X in (("A own ran>10%, short before report (1 day)", A), ("B peer ran>10% + gap down>2%, short open, 5 days", B),
              ("C peer ran>10%, short before report (1 day)", Cr)):
    for w in ("recent half", "2025-01..06/2026"):
        x = X[X.win == w].pnl - .0006
        if len(x):
            print(f"  {nm:52s} {w:17s} n={len(x):4d} days={X[X.win == w].date.nunique():3d} avg {x.mean() * 100:+.2f}% "
                  f"median {x.median() * 100:+.2f}% win {(x > 0).mean() * 100:.0f}% worst {x.min() * 100:+.1f}%")
print("\nrecent-half rule B/C trades by story:")
print(pd.concat([B.assign(rule="B"), Cr.assign(rule="C")]).query("win == 'recent half'").groupby(["story", "rule"]).pnl.agg(
    ["size", lambda x: round(x.mean() * 100, 2), lambda x: round((x > 0).mean() * 100)]).sort_values("size", ascending=False).head(20).to_string())
