#!/usr/bin/env python3
"""Option-market signals on the focused stocks, 2026-05..2026-12-04.

Signals are known at the close of day t (option bars are daily closes), so targets start at close t.
O1 put/call dollar-volume ratio, abnormal vs own trailing 20d mean (Pan & Poteshman 2006)  -> sign -
O2 OTM put IV - OTM call IV "skew" (Xing, Zhang & Zhao 2010)                                -> sign -
O3 1-day change in 30d ATM IV (An, Ang, Bali & Cakici 2014: rising IV -> lower returns)     -> sign -
O4 IV minus realized 20d vol (variance risk premium; Bali & Hovakimian 2009)                 -> sign +
O5 OTM call dollar volume share, abnormal (speculative call buying; lottery demand)           -> sign -
Evaluation: daily cross-sectional Spearman IC over the 8 stocks vs next-day abnormal return
(stock - SMH) and next 5-day abnormal return. "early" = 2026-05..09, "recent" = 2026-10-06..12-04.
A signal counts only if the IC sign matches the literature sign in both periods.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from studies import DATA, STOCKS, panel

HERE = Path(__file__).resolve().parent
RECENT = "2026-10-06"

def ic_stats(df, sig, tgt, overlap=1):
    ics = df.dropna(subset=[sig, tgt]).groupby("date").apply(
        lambda g: g[sig].rank().corr(g[tgt].rank()) if len(g) >= 5 else np.nan).dropna()
    t = ics.mean() / ics.std() * np.sqrt(len(ics) / overlap) if len(ics) > 2 else np.nan
    return {"days": int(len(ics)), "ic": round(ics.mean(), 3), "t": round(t, 2)}

def main():
    o = pd.read_parquet(DATA / "options_daily.parquet")
    p = panel()
    s = p[p.symbol.isin(STOCKS)][["symbol", "date", "r_cc", "vol20", "abn_fwd1", "abn_fwd5", "fwd1", "fwd5"]]
    s = s.copy()
    g0 = s.groupby("symbol")
    s["next_on_abn"] = g0.r_cc.shift(-1)  # placeholder overwritten below
    on = p.assign(next_on=p.groupby("symbol").r_on.shift(-1))
    smh_on = on[on.symbol == "SMH"].set_index("date").next_on
    on["next_on_abn"] = on.next_on - on.date.map(smh_on)
    s = s.drop(columns="next_on_abn").merge(on[["symbol", "date", "next_on_abn"]], on=["symbol", "date"])
    d = o.merge(s, on=["symbol", "date"], how="inner").sort_values(["symbol", "date"])
    g = d.groupby("symbol")
    d["pc"] = np.log((d.put_usd + 1) / (d.call_usd + 1))
    d["O1"] = d.pc - g.pc.transform(lambda x: x.shift(1).rolling(20, min_periods=10).mean())
    d["O2"] = d["skew"]
    d["O3"] = g.iv_atm30.diff()
    d["O4"] = d.iv_atm30 - d.vol20 * np.sqrt(252)
    d["otm_call_share"] = d.otm_call_usd / (d.call_usd + d.put_usd + 1)
    d["O5"] = d.otm_call_share - g.otm_call_share.transform(lambda x: x.shift(1).rolling(20, min_periods=10).mean())
    lit = {"O1": -1, "O2": -1, "O3": -1, "O4": 1, "O5": -1}
    res = {}
    for k, sign in lit.items():
        row = {"literature_sign": sign}
        for per, m in (("early", d.date < RECENT), ("recent", d.date >= RECENT)):
            x = d[m]
            row[per] = {"next_day_abn": ic_stats(x, k, "abn_fwd1"), "next_overnight_abn": ic_stats(x, k, "next_on_abn"),
                        "next_5d_abn": ic_stats(x, k, "abn_fwd5", overlap=5)}
        res[k] = row
    # current snapshot for the report
    last = d[d.date == d.date.max()].set_index("symbol")
    res["snapshot"] = {"date": d.date.max(), **last[["iv_atm30", "skew", "O1", "O4", "put_usd", "call_usd"]].round(3).to_dict(orient="index")}
    hist = d.groupby("symbol").iv_atm30.agg(lambda x: round(float((x.iloc[-1] > x).mean()), 2))
    res["snapshot"]["iv_percentile_since_may"] = hist.to_dict()
    (HERE / "studies_options_results.json").write_text(json.dumps(res, indent=1, default=str))
    for k, v in res.items():
        print(k, v)
    d.to_parquet(DATA / "options_signals.parquet", index=False)

if __name__ == "__main__":
    main()
