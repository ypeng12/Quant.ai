#!/usr/bin/env python3
"""Would the mirror image of the strategy work? Buy at the open, sell at the close of the fifth session.

Same replay, universe, costs and capital rules as the short rule, mirrored: the stock trailed SPY by at least 10% in
three sessions and its accumulated sentiment is in the bottom half. Also the two sides together, sharing the capital.
Nothing here was tuned: each case is the direct mirror of a condition of the short rule."""
from pathlib import Path
import numpy as np
import pandas as pd

here = Path(__file__).resolve().parent
exec(compile((here / "replay_shadow.py").read_text().split("# 2) decisions")[0], str(here / "replay_shadow.py"), "exec"))
src = (here / "make_dashboard.py").read_text()
START, COST = 100_000.0, 0.001
days = sessions[(sessions >= START_DECIDE) & (sessions <= END)]
exec(src[src.index("def simulate"):src.index("data = {")])
pg = pr.pivot(index="session", columns="symbol", values="pred_gap")
pg = pg.reindex(sessions[(sessions >= pg.index.min()) & (sessions <= END)])
acc = pg.fillna(0).ewm(halflife=sh.RULES["hl"], adjust=False).mean()
active = pg.notna().rolling(20, min_periods=1).max() > 0
prev = C.shift(1)
dv = (C * V).shift(1).rolling(20).median()
run3 = (prev / C.shift(4) - 1).sub(prev["SPY"] / C["SPY"].shift(4) - 1, axis=0)
hi60 = prev / H.shift(1).rolling(60, min_periods=40).max() - 1
uni = active & (prev.reindex_like(pg) >= 5) & (dv.reindex_like(pg) >= sh.RULES["uni_dv"])
rank = acc.where(uni).rank(axis=1, pct=True)
rows = []
for d in days:
    i = sessions.get_loc(d)
    if i + 4 >= len(sessions):
        continue
    x = sessions[i + 4]
    ers = set(earn.symbol[(earn.ri >= i - sh.RULES["no_earn_sessions"]) & (earn.ri <= i)])
    for s in rank.columns[rank.loc[d].notna()]:
        e, c = O.at[d, s], C.at[x, s]
        g = run3.at[d, s]
        if abs(g) < 0.10 or s in ers or not np.isfinite([e, c, g]).all():
            continue
        rows.append((d, s, g, rank.at[d, s], pd.notna(pg.at[d, s]), hi60.at[d, s], c / e - 1, (c / e - 1) - (C.at[x, "SPY"] / O.at[d, "SPY"] - 1), str(x.date())))
T = pd.DataFrame(rows, columns=["date", "symbol", "run3", "rank", "news", "dist_hi60", "ret", "ret_spy", "exit_date"]).assign(rule="check")


def show(name, t, side, per=True):
    r = t.ret * side - COST
    days_ = r.groupby(t.date).mean()
    tstat = days_.mean() / days_.std() * len(days_) ** .5
    o = (t.date < "2026-07-01") | (t.date >= "2026-10-01")
    s = simulate(t.assign(short_ret=-t.ret)) if side < 0 else simulate_long(t)
    print(f"{name:44s} n {len(t):5d} win {(r > 0).mean() * 100:3.0f}% avg {r.mean() * 100:+6.2f}% vsSPY {(t.ret_spy * side).mean() * 100:+6.2f}% t(day) {tstat:+5.1f} other months {r[o].mean() * 100:+6.2f}% | capital {s['kpi']['total_pct']:+7.1f}% dd {s['kpi']['max_dd_pct']:6.1f}% trades {s['kpi']['trades']}")


def simulate_long(t):
    """The capital simulation with the sign of each trade reversed."""
    code = src[src.index("def simulate"):src.index("data = {")].replace('p["notional"] * (-(px / p["entry"] - 1))', 'p["notional"] * (px / p["entry"] - 1)')
    ns = dict(globals()); exec(code, ns)
    return ns["simulate"](t.assign(short_ret=t.ret))


show("SHORT rule (check)", T[(T.run3 >= .1) & (T["rank"] >= .5) & T.news & (T.dist_hi60 <= -.07)], -1)
D = T[T.run3 <= -.1]
show("LONG fell 10%", D, 1)
show("LONG fell 10%, news", D[D.news], 1)
show("LONG fell 10%, news, low sentiment (mirror)", D[D.news & (D["rank"] <= .5)], 1)
show("LONG fell 10%, news, high sentiment", D[D.news & (D["rank"] > .5)], 1)
show("SHORT fell 10%, news (momentum)", D[D.news], -1)
m = D[D.news & (D["rank"] <= .5)]
print((m.ret.groupby(m.date.dt.to_period("M")).agg(["size", "mean"]) * [1, 100]).round(2).T)
