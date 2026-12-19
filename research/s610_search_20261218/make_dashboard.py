#!/usr/bin/env python3
"""Build the public News Reversal Strategy page (610 hype fade, rule S10R) (self-contained HTML, served by the app at /charts/).

Inputs: replay_ledger.parquet (recursive day-by-day replay of the live shadow code from 2026-06-01),
daily bars, the live shadow ledger. Capital simulation: $100,000 start; each new trade gets 20% of current equity
(scaled down when more than 5 would be open); shorts are marked to market at every close; 10 bp round-trip cost.
Output: backend/data/charts/news_reversal_strategy.html"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
Q = Path.home() / "QuantLocal"
OUT = ROOT / "backend/data/charts/news_reversal_strategy.html"
COST = 0.001
START = 100_000.0

L = pd.read_parquet(Q / "s610_search/replay_ledger.parquet")
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2026-05-01"]
bars["date"] = pd.to_datetime(bars.date)
C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
O = bars.pivot(index="date", columns="symbol", values="open").reindex_like(C)
days = C.index[(C.index >= "2026-06-01") & (C.index <= "2026-12-17")]


def simulate(t, gross=1.0):
    """Day-by-day capital path with mark-to-market of open shorts."""
    # when money is short, the stock farthest below its 60-day high goes first (chosen on Jul-Sep, held in Jun and Oct-Dec)
    t = t.dropna(subset=["short_ret"]).assign(_d=lambda x: x.dist_hi60.fillna(0)).sort_values(["date", "_d", "symbol"])
    by_day = {d: g for d, g in t.groupby("date")}
    cash_eq, open_pos, rows, trades = START, [], [], []
    realized = START
    skipped = 0
    for d in days:
        # close positions whose exit is today (after marking)
        new = by_day.get(d)
        if new is not None:
            # 20% of equity per trade; total short exposure never above `gross` x equity; no room -> skip
            for r in new.itertuples():
                room = gross * realized - sum(p["notional"] for p in open_pos)
                notional = min(0.2 * realized, room)
                if notional < 0.02 * realized:
                    skipped += 1
                    continue
                open_pos.append({"symbol": r.symbol, "entry": O.at[d, r.symbol], "notional": notional, "exit": pd.Timestamp(r.exit_date),
                                 "date": d, "rule": r.rule})
        mtm = 0.0
        still = []
        for p in open_pos:
            px = C.at[d, p["symbol"]]
            pnl = p["notional"] * (-(px / p["entry"] - 1))
            if d >= p["exit"]:
                pnl -= p["notional"] * COST
                realized += pnl
                trades.append({"symbol": p["symbol"], "entry_date": str(p["date"].date()), "exit_date": str(d.date()),
                               "entry_px": round(float(p["entry"]), 2), "exit_px": round(float(px), 2), "notional": round(p["notional"]),
                               "ret": round(float(-(px / p["entry"] - 1) - COST) * 100, 2), "pnl": round(float(pnl))})
            else:
                mtm += pnl
                still.append(p)
        open_pos = still
        expo = sum(p["notional"] for p in open_pos)
        eq = realized + mtm
        rows.append({"date": str(d.date()), "equity": round(eq, 2), "open": len(open_pos), "gross_pct": round(100 * expo / eq, 1)})
    E = pd.DataFrame(rows)
    e = E.equity.values
    dd = e / np.maximum.accumulate(e) - 1
    mon = E.assign(m=pd.to_datetime(E.date).dt.to_period("M")).groupby("m").equity.last()
    prev = mon.shift(1).fillna(START)
    T = pd.DataFrame(trades)
    return {"curve": E.to_dict("list"), "drawdown": [round(x * 100, 2) for x in dd],
            "monthly": {str(k): round((v / p - 1) * 100, 1) for k, v, p in zip(mon.index, mon.values, prev.values)},
            "kpi": {"final": round(e[-1]), "total_pct": round((e[-1] / START - 1) * 100, 1), "max_dd_pct": round(dd.min() * 100, 1),
                    "trades": len(T), "win_pct": round((T.ret > 0).mean() * 100) if len(T) else 0,
                    "avg_pct": round(T.ret.mean(), 2) if len(T) else 0, "best_pct": round(T.ret.max(), 1) if len(T) else 0,
                    "worst_pct": round(T.ret.min(), 1) if len(T) else 0, "skipped": skipped},
            "trades": T.sort_values("exit_date", ascending=False).to_dict("records")}


data = {}
data["best"] = simulate(L[L.rule == "S10R"])            # the page shows only the rule the Paper account trades
data["n_signals"] = int((L.rule == "S10R").sum())
spy = C["SPY"].reindex(days)
data["spy"] = [round(float(x), 2) for x in START * spy / O["SPY"].reindex(days).iloc[0]]
data["dates"] = [str(d.date()) for d in days]

# live shadow ledger (today's and recent signals, outcomes when scored)
live = []
p = Q / "s610_shadow/ledger.jsonl"
if p.exists():
    recs = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    outs = {r["id"]: r for r in recs if r["kind"] == "outcome"}
    for r in recs:
        if r["kind"] == "signal" and r["rule"] == "S10R":
            o = outs.get(r["id"])
            live.append({"rule": r["rule"], "symbol": r["symbol"], "entry_date": r["entry_date"], "decided_at": r["decided_at"], "hype_rank": r.get("hype_rank"),
                         "run3": round(100 * r.get("run3_rel", 0), 1), "dist_hi60": None if r.get("dist_hi60") is None else round(100 * r["dist_hi60"], 1),
                         "status": "open" if o is None else f"{100 * o['short_ret']:+.2f}%"})
data["live"] = sorted(live, key=lambda x: (x["entry_date"], -["S5", "S10", "S10R"].index(x["rule"]), x["symbol"]), reverse=False)[::-1]
data["walkforward"] = {"months": ["Sep", "Oct", "Nov", "Dec"], "search": [7.8, 3.5, 2.1, 6.7], "total": 21.7}
data["generated"] = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d %H:%M ET")

html = (Path(__file__).with_name("dashboard_template.html").read_text()
        .replace("/*__DATA__*/null", json.dumps(data, separators=(",", ":"))))
OUT.write_text(html)
print(OUT, f"{OUT.stat().st_size / 1e3:.0f} kB")
print(json.dumps({"kpi": data["best"]["kpi"], "monthly": data["best"]["monthly"]}, indent=1))
