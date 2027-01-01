#!/usr/bin/env python3
"""Does it pay to hold SPY against the shorts (strategy s610_s10r_v2)? Needs no private data.

1. 2026: the trades of the S10R replay, from backend/data/charts/strategy_trades.json. SPY before June is rebuilt from the
   "3-day gain vs SPY" column, and its open is taken as the previous close. Signals the replay skipped are not in the file.
2. 2013 to 2018: the price part of the rule on the S&P 500 members of early 2018 (public file, plotly/datasets). No news,
   sentiment or earnings condition. The equal-weighted mean of the members stands in for SPY. Companies that left the
   index are missing, which flatters the market leg and hurts the shorts.
Usage: python hedge_check.py [all_stocks_5yr.csv]"""
import copy
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.research import s610_risk as rk  # noqa: E402

CH = ROOT / "backend/data/charts"
URL = "https://raw.githubusercontent.com/plotly/datasets/master/all_stocks_5yr.csv"
V = copy.deepcopy(rk.VARIANTS)
V["books"] = {"v1 no hedge": {"cap": .2}, "v1 stop 15%": {"cap": .2, "stop": .15}, "v1 stop 30%": {"cap": .2, "stop": .30},
              "v2 hedge 70%": {"cap": .2, "hedge": .7}}


def report(title, plans, O, H, C):
    print(f"\n{title}: {len(plans)} signals")
    m = C["SPY"].pct_change()
    for book, b in V["books"].items():
        x = rk.simulate([{**p, "sizes": {book: b["cap"]}} for p in plans], book, O, H, C, v=V)
        r = pd.Series([1.0] + x["curve"]).pct_change().dropna().values
        print(f"  {book:13s} total {x['total_pct']:+7.1f}%  max drawdown {x['max_dd_pct']:6.1f}%  worst day {x['worst_day_pct']:5.1f}%  "
              f"Sharpe {r.mean() / r.std() * 252 ** .5:5.2f}  market beta {np.polyfit(m.values[-len(r):], r, 1)[0]:+.2f}  trades {x['trades']}  stops {x['stops']}")


def trades_2026():
    d = json.loads((CH / "strategy_trades.json").read_text())
    t = (CH / "news_reversal_strategy.html").read_text()
    page = json.JSONDecoder().raw_decode(t[t.find("const D=") + 8:])[0]
    cols = "symbol date open high low close volume run3 rank below flags".split()
    b = pd.DataFrame([(x["symbol"], *r) for x in d["trades"] for r in x["bars"]], columns=cols).drop_duplicates(["symbol", "date"])
    b["date"] = pd.to_datetime(b.date)
    O, H, C = (b.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "close"))
    gain = b.pivot(index="date", columns="symbol", values="run3").reindex_like(C) / 100
    spy3 = (C.shift(1) / C.shift(4) - gain).median(axis=1)                      # SPY(d-1) / SPY(d-4)
    spy = pd.Series(page["spy"], index=pd.to_datetime(page["dates"])).reindex(C.index)
    for i in range(len(spy) - 1, 3, -1):
        if np.isnan(spy.iloc[i - 4]):
            spy.iloc[i - 4] = spy.iloc[i - 1] / spy3.iloc[i]
    O["SPY"], H["SPY"], C["SPY"] = spy.shift(1), spy, spy
    plans = []
    for x in d["trades"]:
        r = next(r for r in x["bars"] if r[0] == x["entry_date"])
        plans.append({"symbol": x["symbol"], "entry_date": x["entry_date"], "dist_hi60": -r[8] / 100, "easy_to_borrow": True})
    return plans, O, H, C


def price_rule(F, run3_min, dv_min, start="2013-06-01", blocked=None):
    O, H, C, vol = F
    p = C.shift(1)
    run3 = (p / C.shift(4) - 1).sub(p["SPY"] / C["SPY"].shift(4) - 1, axis=0)
    dist = p / H.shift(1).rolling(60, min_periods=40).max() - 1
    ok = (run3 >= run3_min) & (dist <= -.07) & ((C * vol).shift(1).rolling(20).median() >= dv_min) & (p >= 5)
    ok["SPY"] = False
    if blocked is not None:
        ok &= ~blocked.reindex_like(ok).fillna(False).astype(bool)
    ok = ok[(ok.index >= start) & (ok.index < ok.index[-4])].stack()
    return [{"symbol": s, "entry_date": str(d.date()), "dist_hi60": dist.at[d, s], "easy_to_borrow": True} for d, s in ok[ok].index]


if __name__ == "__main__":
    plans, O, H, C = trades_2026()
    report("2026 June to December, S10R replay trades", plans, O, H, C)
    b = pd.read_csv(sys.argv[1] if len(sys.argv) > 1 else URL, parse_dates=["date"])
    O, H, C, W = (b.pivot_table(index="date", columns="Name", values=k).sort_index() for k in ("open", "high", "close", "volume"))
    market = (1 + C.pct_change(fill_method=None).mean(axis=1)).cumprod()
    at_open = market.shift(1) * (1 + (O / C.shift(1) - 1).mean(axis=1))
    O["SPY"], H["SPY"], C["SPY"], W["SPY"] = at_open, market, market, 1e9
    for run3_min, dv_min in ((.10, 3e8), (.10, 1e8), (.05, 1e8)):
        name = f"2013 to 2018, price rule only, 3-day gain {run3_min:.0%}, ${dv_min / 1e6:.0f}M a day"
        report(name, price_rule((O, H, C, W), run3_min, dv_min), O, H, C)
