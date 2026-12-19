#!/usr/bin/env python3
"""Daily candles around every simulated trade of the News Reversal Strategy, for the Trade Replay page, with the values
that the rule saw before each open (same definitions as app.research.s610_shadow.decide and kline_context).
Reads the trades from news_reversal_strategy.html (run make_dashboard.py first), so both pages show the same trades.
Output: backend/data/charts/strategy_trades.json
Bar: [date, open, high, low, close, volume, 3-day gain vs SPY %, sentiment rank %, % below the 60-day high, flags].
Flags: 1 = news that morning, 2 = earnings release in the last 5 sessions. Rank is null outside the liquid universe."""
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

here = Path(__file__).resolve().parent
exec(compile((here / "replay_shadow.py").read_text().split("# 2) decisions")[0], str(here / "replay_shadow.py"), "exec"))
CH = ROOT / "backend/data/charts"
html = (CH / "news_reversal_strategy.html").read_text()
data, _ = json.JSONDecoder().raw_decode(html[re.search(r"const D=(?=\{)", html).end():])
trades = data["best"]["trades"]
L = bars.pivot(index="date", columns="symbol", values="low").reindex_like(C)

pg = pr.pivot(index="session", columns="symbol", values="pred_gap")
pg = pg.reindex(sessions[(sessions >= pg.index.min()) & (sessions <= END)])
acc = pg.fillna(0).ewm(halflife=sh.RULES["hl"], adjust=False).mean()
prev = C.shift(1)
run3 = (prev / C.shift(4) - 1).sub(prev["SPY"] / C["SPY"].shift(4) - 1, axis=0) * 100
high60 = H.shift(1).rolling(60, min_periods=1).max()
below = (1 - prev / high60) * 100
dv = (C * V).shift(1).rolling(20, min_periods=1).median()
active = pg.notna().rolling(sh.RULES["active_sessions"], min_periods=1).max() > 0
uni = active & (prev.reindex_like(pg) >= 5) & (dv.reindex_like(pg) >= sh.RULES["uni_dv"])
rank = acc.where(uni).rank(axis=1, pct=True) * 100
earn_idx = {s: g.ri.values for s, g in earn.groupby("symbol")}
num = lambda v, n=1: None if not np.isfinite(v) else round(float(v), n)

led = pd.read_parquet(Q / "s610_search/replay_ledger.parquet")
led = led[led.rule == "S10R"].set_index(["symbol", "entry_date"])
out = []
for t in trades:
    s = t["symbol"]
    ok = sessions[C[s].notna()]
    a, b = ok.get_loc(pd.Timestamp(t["entry_date"])), ok.get_loc(pd.Timestamp(t["exit_date"]))
    rows = []
    for d in ok[max(0, a - 35):b + 6]:
        i = sessions.get_loc(d)
        e = earn_idx.get(s, np.array([]))
        in_pg = d in pg.index
        flags = int(in_pg and pd.notna(pg.at[d, s])) + 2 * int(((e >= i - sh.RULES["no_earn_sessions"]) & (e <= i)).any())
        rows.append([str(d.date()), *(num(M.at[d, s], 2) for M in (O, H, L, C)), int(V.at[d, s]), num(run3.at[d, s]),
                     num(rank.at[d, s], 0) if in_pg else None, num(below.at[d, s]), flags])
    e = next(r for r in rows if r[0] == t["entry_date"])
    g = led.loc[(s, t["entry_date"])]
    assert abs(e[7] - g.hype_rank * 100) < 3 and abs(e[6] - g.run3_rel * 100) < 0.2, (t, e)
    e[6], e[7], e[8] = num(g.run3_rel * 100), num(g.hype_rank * 100, 0), num(-g.dist_hi60 * 100)      # as recorded by the replay
    assert e[6] >= 9.95 and e[7] >= 50 and e[8] >= 6.95 and e[9] == 1, (t, e)      # every entry must satisfy the rule
    out.append({**t, "bars": rows})
p = CH / "strategy_trades.json"
p.write_text(json.dumps({"from": data["dates"][0], "to": data["dates"][-1], "trades": out}, separators=(",", ":")))
print(p, f"{p.stat().st_size / 1e3:.0f} kB", len(out), "trades; every entry passes the rule")
