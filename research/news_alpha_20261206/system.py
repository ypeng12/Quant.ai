#!/usr/bin/env python3
"""One trading system, several independent pieces of our own logic, 2026-07-01..2026-12-04.

Rules are fixed here before looking at the combined result. Account $45,000.
  ON   overnight drift: at the close buy the 30 most-traded stocks (price >= $10) that closed
       above their 50-day average; sell at the next open. $90k (2x). Cost 3 bp round trip.
  GAP  intraday: among the ~80 in-play names (news importance model), a stock that gapped down
       and fell again in the first 5 minutes is shorted at 10:00 and covered at 15:58.
       $45k split equally across that day's names. Cost 6 bp round trip.
  STR  news importance -> options: ATM straddle on the top-10 predicted movers, open to close
       (only if straddles.parquet exists). $500 premium per name. Cost 3% of premium.
News is one input (it picks the in-play list and straddle names); it never sets direction alone.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from diagnose import DATA

HERE = Path(__file__).resolve().parent
EQ = 45_000.0
START = "2026-07-01"

def sleeve_on():
    b = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"])
    g = b.groupby("symbol")
    b["ma50"] = g.close.transform(lambda c: c.rolling(50, min_periods=45).mean())
    b["dv20"] = g.apply(lambda x: (x.close * x.volume).rolling(20).mean()).reset_index(level=0, drop=True)
    b["next_on"] = g.open.shift(-1) / b.close - 1
    b["next_date"] = g.date.shift(-1)
    x = b[(b.close >= 10) & (b.close > b.ma50) & b.next_on.notna() & (b.date >= "2026-06-30")]
    x = x[~x.symbol.isin(["SPY", "QQQ", "IWM", "DIA", "SMH", "TQQQ", "SQQQ", "SOXL", "SOXS"])]
    x = x.sort_values("dv20", ascending=False).groupby("date").head(30)
    r = x.groupby("next_date").next_on.mean() - 0.0003
    return (r * 2 * EQ).rename("ON")

def sleeve_gap():
    i = pd.read_parquet(DATA / "intraday_paths.parquet")
    s = i[(i.state == "gap_down_first5_down")].dropna(subset=["r_10:00_15:58"])
    r = s.groupby("session")["r_10:00_15:58"].mean().mul(-1) - 0.0006
    return (r * EQ).rename("GAP"), s.groupby("session").size()

def sleeve_str():
    f = DATA / "straddles.parquet"
    if not f.exists():
        return None, None
    s = pd.read_parquet(f)
    s = s[(s.prem_open > 0) & (s.min_leg_volume >= 10)]
    s["ret"] = s.prem_close / s.prem_open - 1 - 0.03
    out = {}
    for grp, x in s.groupby("group"):
        out[grp] = {"n": int(len(x)), "mean_ret_pct": round(x.ret.mean() * 100, 1), "median_pct": round(x.ret.median() * 100, 1),
                    "t": round(x.ret.mean() / x.ret.std() * np.sqrt(len(x)), 2), "win": round((x.ret > 0).mean(), 3),
                    "Oct-Dec_mean_pct": round(x[x.session >= "2026-10-01"].ret.mean() * 100, 1)}
    top = s[s.group == "top"]
    return (top.groupby("session").ret.sum() * 500).rename("STR"), out

def stats(x):
    x = x.dropna()
    return {"days": int(len(x)), "usd_per_day": round(x.mean()), "total_usd": round(x.sum()),
            "sharpe": round(x.mean() / x.std() * np.sqrt(252), 2) if x.std() > 0 else None,
            "win_days": round((x > 0).mean(), 2), "worst_day": round(x.min()), "best_day": round(x.max())}

def main():
    on = sleeve_on()
    gap, gap_n = sleeve_gap()
    stra, str_detail = sleeve_str()
    parts = [on, gap] + ([stra] if stra is not None else [])
    days = sorted(set(on.index) | set(gap.index))
    days = [d for d in days if START <= d <= "2026-12-04"]
    P = pd.concat(parts, axis=1).reindex(days).fillna(0.0)
    P["TOTAL"] = P.sum(axis=1)
    res = {"note": "USD per day on a $45k account; all rules fixed before the combined run"}
    for c in P.columns:
        res[c] = {"Jul-Dec": stats(P[c]), "last_2m(Oct6-)": stats(P[c][P.index >= "2026-10-06"]),
                  "last_2w(Nov20-)": stats(P[c][P.index >= "2026-11-20"]),
                  "by_month_usd": {m: round(v) for m, v in P[c].groupby(P.index.str[:7]).sum().items()}}
    res["GAP_avg_names_per_day"] = round(float(gap_n[gap_n.index >= START].mean()), 1)
    res["STR_detail"] = str_detail
    P.to_csv(DATA / "system_daily_pnl.csv")
    (HERE / "system_results.json").write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(res, indent=1, default=str))

if __name__ == "__main__":
    main()
