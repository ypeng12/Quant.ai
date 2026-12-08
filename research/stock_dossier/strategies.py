#!/usr/bin/env python3
"""Turn the two findings that held in both DEV and HOLDOUT into costed strategies.

A. Overnight holder: each session, buy equal weight at the close (MOC) every stock
   that closed above its 50-day average, sell at the next open (MOO). Cost 3 bp
   per round trip (auction fills, no spread crossing; assumption). Variants:
   exclude nights with an earnings release; compare with holding close-to-close
   and with intraday-only.
B. Pre-earnings run-up: buy at the close 6 sessions before the earnings reaction
   session, sell at the close of the session before it (before the release),
   short SMH for the same window as a hedge. Cost 10 bp round trip per leg.

Money: $45,000 account. Overnight exposure is capped at 2x (Reg T), so A uses
$90,000 per night spread across the names. B uses $15,000 per event (up to six
overlapping events).
"""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from studies import DATA, SPLIT, STOCKS, earnings, panel

HERE = Path(__file__).resolve().parent
EQUITY = 45_000.0


def perf(r, per_year=252):
    r = r.dropna()
    eq = (1 + r).cumprod()
    return {"days": int(len(r)), "ann_return_pct": round(((eq.iloc[-1]) ** (per_year / len(r)) - 1) * 100, 1),
            "ann_vol_pct": round(r.std() * np.sqrt(per_year) * 100, 1),
            "sharpe": round(r.mean() / r.std() * np.sqrt(per_year), 2),
            "max_dd_pct": round((1 - eq / eq.cummax()).max() * 100, 1),
            "mean_bp": round(r.mean() * 1e4, 1)}


def main():
    p = panel()
    s = p[p.symbol.isin(STOCKS)].copy()
    e = earnings(p)
    # nights that carry an earnings release: reaction session's overnight return
    earn_nights = set(zip(e.symbol, e.reaction))
    s["earn_night"] = [(a, b) in earn_nights for a, b in zip(s.symbol, s.date)]
    s["signal"] = s.groupby("symbol").apply(lambda g: (g.close > g.ma50.shift(-1))).reset_index(level=0, drop=True)
    # Position decided at close t-1 using close(t-1) vs 50d MA known then -> trade overnight into t.
    s["hold"] = s.groupby("symbol").signal.shift(1).fillna(False).astype(bool)
    res = {}
    cost = 0.0003
    for name, mask, col, c in [
        ("A_overnight_trend", s.hold, "r_on", cost),
        ("A_overnight_trend_ex_earnings", s.hold & ~s.earn_night, "r_on", cost),
        ("A_intraday_trend", s.hold, "r_id", cost),
        ("A_close_to_close_trend", s.hold, "r_cc", 0.0),
        ("A_buy_and_hold_all", pd.Series(True, index=s.index), "r_cc", 0.0),
    ]:
        d = s[mask].groupby("date")[col].mean() - c
        d = d.reindex(sorted(s.date.unique())).fillna(0.0)
        res[name] = {"DEV": perf(d[d.index < SPLIT]), "HOLDOUT": perf(d[d.index >= SPLIT])}
        if name == "A_overnight_trend":
            daily = d
    # Dollar view of the overnight strategy at 2x ($90k per night).
    h = daily[daily.index >= SPLIT]
    res["A_overnight_trend_usd_45k_2x"] = {
        "per_day": round(h.mean() * 2 * EQUITY, 0), "per_year": round(h.mean() * 2 * EQUITY * 252, 0),
        "worst_day": round(h.min() * 2 * EQUITY, 0), "best_day": round(h.max() * 2 * EQUITY, 0),
        "by_year": {y: round(g.sum() * 2 * EQUITY, 0) for y, g in h.groupby(h.index.str[:4])}}

    # B pre-earnings run-up with SMH hedge.
    ev = pd.read_csv(DATA / "earnings_events.csv")
    ev["net"] = ev.pre_runup_abn - 0.002
    res["B_pre_earnings_runup_net"] = {
        "DEV": {"n": int((ev.date < SPLIT).sum()), "mean_bp": round(ev.loc[ev.date < SPLIT, "net"].mean() * 1e4, 1),
                "hit": round((ev.loc[ev.date < SPLIT, "net"] > 0).mean(), 3)},
        "HOLDOUT": {"n": int((ev.date >= SPLIT).sum()), "mean_bp": round(ev.loc[ev.date >= SPLIT, "net"].mean() * 1e4, 1),
                    "hit": round((ev.loc[ev.date >= SPLIT, "net"] > 0).mean(), 3)},
        "holdout_by_stock_bp": ev[ev.date >= SPLIT].groupby("symbol").net.mean().mul(1e4).round(0).to_dict(),
        "holdout_usd_per_event_15k": round(ev.loc[ev.date >= SPLIT, "net"].mean() * 15_000, 0),
        "holdout_events_per_year": round((ev.date >= SPLIT).sum() / 3.93, 1)}
    (HERE / "strategies_results.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)


if __name__ == "__main__":
    main()
