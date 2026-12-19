#!/usr/bin/env python3
"""What does each S10R condition add? Same day-by-day replay as replay_shadow.py (frozen live code), with one condition
removed at a time. Capital: make_dashboard.simulate (20% per trade, exposure <= 100%, marked to market, 10 bp).
Uncertainty: bootstrap over entry dates, since signals of one morning move together."""
from pathlib import Path
import numpy as np
import pandas as pd

here = Path(__file__).resolve().parent
src = (here / "replay_shadow.py").read_text().split("# 2) decisions")[0]
exec(compile(src, str(here / "replay_shadow.py"), "exec"))       # data + walk-forward 610 predictions
dash = (here / "make_dashboard.py").read_text()
START, COST = 100_000.0, 0.001
days = sessions[(sessions >= START_DECIDE) & (sessions <= END)]
exec(dash[dash.index("def simulate"):dash.index("data = {")])

pg_all = pr.pivot(index="session", columns="symbol", values="pred_gap")
pg_all = pg_all.reindex(sessions[(sessions >= pg_all.index.min()) & (sessions <= END)])
allsyms = [s for s in C.columns if s != "SPY"]
ones = pd.DataFrame(1.0, index=pg_all.index, columns=allsyms)
dvC = C * V


def rules(hype=0.5, run3=0.10):
    return {**sh.RULES, "hype_rank_min": hype, "run3_min": {"S10": run3}}


CASES = {"full": (pg_all, rules(), True), "no_hype_cut": (pg_all, rules(hype=0.0), True), "no_610_no_news": (ones, rules(hype=0.0), True),
         "no_run3": (pg_all, rules(run3=-9.0), True), "no_earnings_filter": (pg_all, rules(), False)}
out = {k: [] for k in CASES}
for d in days:
    i = sessions.get_loc(d)
    dv = dvC[dvC.index < d].iloc[-20:].median()
    ers = set(earn.symbol[(earn.ri >= i - sh.RULES["no_earn_sessions"]) & (earn.ri <= i)])
    for k, (pg, ru, use_e) in CASES.items():
        for s in sh.variant_signals(sh.decide(pg.loc[:d], C, dv, ers if use_e else set(), d, ru), H, C, d):
            r = sh.score(s, O, C)
            if r:
                out[k].append({**s, **r, "date": d})
        if k == "full":
            for s in sh.decide(pg.loc[:d], C, dv, ers, d, ru):
                r = sh.score(s, O, C)
                if r:
                    out.setdefault("no_resistance", []).append({**s, **sh.kline_context(H, C, d, s["symbol"]), **r, "date": d})
T = {k: pd.DataFrame(v) for k, v in out.items()}
T["hype_low_half"] = T["no_hype_cut"][T["no_hype_cut"].hype_rank < 0.5]
key = lambda t: t.symbol + t.date.astype(str)
T["run3_without_news"] = T["no_610_no_news"][~key(T["no_610_no_news"]).isin(key(T["no_hype_cut"]))]
rng = np.random.default_rng(0)


def boot(a, b=None, n=4000):
    """90% interval of mean(a) or mean(a)-mean(b), resampling dates."""
    ds = np.array(days)
    def agg(t):
        g = t.groupby("date").short_ret.agg(["sum", "size"]).reindex(days).fillna(0)
        return g["sum"].values, g["size"].values
    A, B = agg(a), agg(b) if b is not None else None
    ix = rng.integers(0, len(ds), (n, len(ds)))
    v = A[0][ix].sum(1) / A[1][ix].sum(1)
    if B:
        v = v - B[0][ix].sum(1) / B[1][ix].sum(1)
    return np.nanquantile(v, [.05, .95]) * 100


for k, t in T.items():
    r = t.short_ret - COST
    s = simulate(t)
    lo, hi = boot(t)
    oos = t[(t.date < "2026-07-01") | (t.date >= "2026-10-01")]
    print(f"{k:20s} n {len(t):4d} days {t.date.nunique():3d} win {(r > 0).mean()*100:3.0f}% avg {r.mean()*100:+.2f}% [{lo:+.1f},{hi:+.1f}] vsSPY {t.short_vs_spy.mean()*100:+.2f}% "
          f"| Jun+Oct-Dec n {len(oos)} avg {(oos.short_ret-COST).mean()*100:+.2f}% | capital {s['kpi']['total_pct']:+.0f}% dd {s['kpi']['max_dd_pct']}% taken {s['kpi']['trades']}")
for a, b in (("full", "hype_low_half"), ("full", "run3_without_news"), ("full", "no_610_no_news")):
    d0 = (T[a].short_ret.mean() - T[b].short_ret.mean()) * 100
    print(f"diff {a} - {b}: {d0:+.2f}% 90% {boot(T[a], T[b]).round(2)}")
f = T["full"]
print("\nfull: top symbols", f.symbol.value_counts().head(10).to_dict())
print("from 12-05:", len(f[f.date >= "2026-12-05"]), round((f[f.date >= "2026-12-05"].short_ret.mean() - COST) * 100, 2))
pd.concat([t.assign(case=k) for k, t in T.items()]).to_parquet(Q / "s610_search/ablation.parquet", index=False)
