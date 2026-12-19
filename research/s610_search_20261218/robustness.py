#!/usr/bin/env python3
"""Robustness checks of the News Reversal Strategy, on the replayed signals in ablation.parquet.

1. Mean return per signal with a 95% interval that resamples entry dates.
2. Same-day random selection: replace each morning's signals with random stocks that pass the price rules.
3. Trading cost and borrow fee sensitivity of the capital simulation.
4. Market exposure: regression of daily strategy returns on SPY.
5. Concentration: the simulation without its best trades or best stocks.
Output: ~/QuantLocal/s610_search/robustness.json and reversal_candidates.csv (inputs of checks 1 and 2)."""
import json
from pathlib import Path
import numpy as np
import pandas as pd

here = Path(__file__).resolve().parent
exec((here / "make_dashboard.py").read_text().split("\ndata = {}")[0])
A = pd.read_parquet(Q / "s610_search/ablation.parquet")
rng = np.random.default_rng(610)
full, news, price = (A[A.case == c].copy() for c in ("full", "no_hype_cut", "no_610_no_news"))
key = lambda t: t.symbol + t.date.astype(str)
assert key(full).isin(key(news)).all() and key(news).isin(key(price)).all()
res = {}
net = lambda t: (t.short_ret - 0.001) * 100


def boot(t, n=10000):
    g = net(t).groupby(t.date.values).agg(["sum", "size"])
    i = rng.integers(0, len(g), (n, len(g)))
    return [round(float(x), 2) for x in np.quantile(g["sum"].values[i].sum(1) / g["size"].values[i].sum(1), [.025, .975])]


for k, t in (("price", price), ("news", news), ("full", full)):
    res[k] = {"signals": len(t), "dates": int(t.date.nunique()), "mean": round(net(t).mean(), 2), "ci95": boot(t),
              "win": round(float((net(t) > 0).mean() * 100), 1)}

# 2) same-day random selection
groups = [(net(g).values, int(key(g).isin(key(full)).sum())) for _, g in price.groupby("date")]
groups = [(v, k) for v, k in groups if k]
obs = net(full).mean()
n = sum(k for _, k in groups)
free = sum(len(v) > k for v, k in groups)
draws = np.array([sum(rng.permutation(v)[:k].sum() for v, k in groups) / n for _ in range(10000)])
res["same_day_random"] = {"observed": round(obs, 2), "random_mean": round(draws.mean(), 2), "random_95": [round(x, 2) for x in np.quantile(draws, [.025, .975])],
                          "p_one_sided": round(float((1 + (draws >= obs - 1e-9).sum()) / 10001), 4), "dates": len(groups), "dates_with_choice": int(free)}
# the same for the second step only: news candidates -> sentiment filter
groups = [(net(g).values, int(key(g).isin(key(full)).sum())) for _, g in news.groupby("date")]
groups = [(v, k) for v, k in groups if k]
d2 = np.array([sum(rng.permutation(v)[:k].sum() for v, k in groups) / n for _ in range(10000)])
res["same_day_random_news"] = {"random_mean": round(d2.mean(), 2), "p_one_sided": round(float((1 + (d2 >= obs - 1e-9).sum()) / 10001), 4),
                               "dates_with_choice": int(sum(len(v) > k for v, k in groups))}

# 3) cost; a borrow fee is charged for the 7 calendar days a trade is open at most
def cap(t, cost):
    globals()["COST"] = cost
    k = simulate(t)["kpi"]
    globals()["COST"] = 0.001
    return {"total": k["total_pct"], "dd": k["max_dd_pct"], "trades": k["trades"], "win": k["win_pct"], "avg": k["avg_pct"]}


res["capital"] = {k: cap(t, .001) for k, t in (("price", price), ("news", news), ("full", full))}
res["cost"] = {f"{int(c * 1e4)}bp": cap(full, c) for c in (.001, .002, .005, .01, .02)}
res["borrow"] = {f"{int(f * 100)}%": cap(full, .001 + f * 7 / 365) for f in (.05, .2, .5, 1.0)}

# 2b) the same test on the capital simulation: random stocks that pass the price rules, as many per morning as the full rule selects
def random_capital(pool, n=1000):
    take = full.groupby("date").size()
    pool = pool[pool.date.isin(take.index)]
    idx = {d: g.index.values for d, g in pool.reset_index(drop=True).groupby("date")}
    pool = pool.reset_index(drop=True)
    v = np.array([simulate(pool.loc[np.concatenate([rng.choice(idx[d], k, replace=False) for d, k in take.items()])])["kpi"]["total_pct"] for _ in range(n)])
    return {"draws": n, "median": round(float(np.median(v)), 1), "range95": [round(float(x), 1) for x in np.quantile(v, [.025, .975])],
            "p_one_sided": round(float((1 + (v >= res["capital"]["full"]["total"]).sum()) / (n + 1)), 4), "share_positive": round(float((v > 0).mean()), 3)}


res["random_capital_price"] = random_capital(price)
res["random_capital_news"] = random_capital(news)

# 4) market exposure
s = simulate(full)
e = pd.Series(s["curve"]["equity"], index=days)
r = e.pct_change().fillna(e.iloc[0] / START - 1) * 100
m = C["SPY"].pct_change().reindex(days) * 100
m.iloc[0] = (C["SPY"] / O["SPY"] - 1).reindex(days).iloc[0] * 100
X = np.column_stack([np.ones(len(m)), m])
b = np.linalg.lstsq(X, r.values, rcond=None)[0]
u = r.values - X @ b
S = (X * u[:, None]).T @ (X * u[:, None])
for k in range(1, 5):
    w = 1 - k / 5
    G = (X[k:] * u[k:, None]).T @ (X[:-k] * u[:-k, None])
    S += w * (G + G.T)
V = np.linalg.inv(X.T @ X) @ S @ np.linalg.inv(X.T @ X)
res["market"] = {"alpha_daily_pct": round(b[0], 3), "alpha_t": round(b[0] / V[0, 0] ** .5, 2), "beta": round(b[1], 2), "beta_t": round(b[1] / V[1, 1] ** .5, 2),
                 "r2": round(float(1 - u.var() / r.var(ddof=0)), 3), "days": len(m)}

# 5) concentration: drop the taken trades with the largest gains, then whole stocks
T = pd.DataFrame(s["trades"])
fk = full.symbol + full.entry_date.astype(str)
res["without_best"] = {}
for k in (5, 10):
    best = T.nlargest(k, "pnl")
    res["without_best"][f"{k} trades"] = cap(full[~fk.isin(best.symbol + best.entry_date)], .001)
top = T.groupby("symbol").pnl.sum().nlargest(5).index
res["without_best"]["5 stocks"] = {**cap(full[~full.symbol.isin(top)], .001), "names": list(top)}
res["stocks_traded"] = int(T.symbol.nunique())
(Q / "s610_search/robustness.json").write_text(json.dumps(res, indent=1))
out = price.assign(return_pct=net(price).round(3), news=key(price).isin(key(news)).astype(int), selected=key(price).isin(key(full)).astype(int))
out[["symbol", "entry_date", "exit_date", "return_pct", "news", "selected"]].sort_values(["entry_date", "symbol"]).to_csv(Q / "s610_search/reversal_candidates.csv", index=False)
print(json.dumps(res, indent=1))
