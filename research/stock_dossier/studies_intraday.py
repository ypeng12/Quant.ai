#!/usr/bin/env python3
"""Pre-registered intraday studies on 5-minute bars (DEV 2018-2022, HOLDOUT 2023-2026-12-04).

I1 intraday momentum (Gao, Han, Li & Zhou 2018): sign(prev close -> 10:00) predicts 15:30 -> 16:00
I2 late-day flow -> overnight: sign(15:30 -> 16:00) predicts next close -> open
I3 overnight-intraday reversal (Akbas et al. 2022): sign(overnight) predicts 10:00 -> 16:00
I4 overnight holder conditioned on late-day flow: hold trend names overnight only if 15:00->16:00 > 0
Results in bp; "_abn" versions subtract SMH over the same window.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from studies import DATA, STOCKS, SPLIT, stat, split, panel

HERE = Path(__file__).resolve().parent

def snapshots():
    b = pd.read_parquet(DATA / "bars5m.parquet")
    b["date"] = b.t.dt.strftime("%Y-%m-%d")
    b["hm"] = b.t.dt.strftime("%H:%M")
    # price at a time = close of the last bar starting before that time
    def at(hm):
        x = b[b.hm < hm].groupby(["symbol", "date"]).close.last()
        return x.rename(f"p{hm.replace(':', '')}")
    o = b.groupby(["symbol", "date"]).open.first().rename("p0930")
    c = b.groupby(["symbol", "date"]).close.last().rename("p1600")
    d = pd.concat([o, at("10:00"), at("15:00"), at("15:30"), c], axis=1).reset_index()
    return d

def main():
    d = snapshots().sort_values(["symbol", "date"])
    g = d.groupby("symbol")
    d["prev"] = g.p1600.shift(1)
    d["first30"] = d.p1000 / d.prev - 1
    d["last30"] = d.p1600 / d.p1530 - 1
    d["last60"] = d.p1600 / d.p1500 - 1
    d["rest"] = d.p1600 / d.p1000 - 1
    d["on"] = d.p0930 / d.prev - 1
    d["next_on"] = g.on.shift(-1)
    d["next_id"] = (g.p1600.shift(-1) / g.p0930.shift(-1) - 1)
    smh = d[d.symbol == "SMH"].set_index("date")
    for col in ("last30", "rest", "next_on"):
        d[col + "_abn"] = d[col] - d.date.map(smh[col])
    s = d[d.symbol.isin(STOCKS)].dropna(subset=["prev"]).copy()
    res = {}
    s["I1"] = np.sign(s.first30) * s.last30
    s["I2"] = np.sign(s.last30) * s.next_on
    s["I2_abn"] = np.sign(s.last30_abn) * s.next_on_abn
    s["I3"] = -np.sign(s.on) * s.rest
    s["I3_abn"] = -np.sign(s.on) * s.rest_abn
    for k in ("I1", "I2", "I2_abn", "I3", "I3_abn"):
        res[k] = split(s, k)
    big = s[s.first30.abs() >= 0.01]
    res["I1_first30_abs>=1%"] = split(big, "I1")
    # I4 conditioned overnight holder
    p = panel()[["symbol", "date", "ma50", "close"]]
    s = s.merge(p, on=["symbol", "date"], how="left")
    s["trend"] = s.close > s.ma50
    dates = sorted(s.date.unique())
    out = {}
    for name, m in [("trend", s.trend), ("trend&last60>0", s.trend & (s.last60 > 0)), ("trend&last60<=0", s.trend & (s.last60 <= 0))]:
        r = s[m].groupby("date").next_on.mean().sub(0.0003).reindex(dates).fillna(0)
        out[name] = {k: {"sharpe": round(x.mean() / x.std() * np.sqrt(252), 2), "usd_day_90k": round(x.mean() * 90000)}
                     for k, x in (("DEV", r[r.index < SPLIT]), ("HOLDOUT", r[r.index >= SPLIT]),
                                  ("last2m", r[r.index >= "2026-10-06"]))}
    res["I4_overnight_by_late_flow"] = out
    (HERE / "studies_intraday_results.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)

if __name__ == "__main__":
    main()
