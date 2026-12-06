#!/usr/bin/env python3
"""How do in-play news stocks actually move after the open? (our own exploration)

Sample: every stock-day we have minute bars for (top-40 candidates per day by
three selection scores, Jul 1 - Dec 4 2026). Split:
  DEV      2026-07-01 .. 2026-09-30  (explore freely)
  HOLDOUT  2026-10-01 .. 2026-12-04  (only confirm what DEV found, unchanged)

For each stock-day: gap (open vs prior close, in vol units), first 5-minute move
(open -> 09:35 close), and forward returns from 09:35 over several windows,
market-relative to SPY's same window is not available minute-wise here, so raw.
We report mean bps and t-stats by state:
  state = sign(gap) x sign(first 5-min move)  ("gap-and-go" vs "gap-and-fade")
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
MARKS = ["09:35", "10:00", "10:30", "11:30", "13:00", "15:30", "15:58"]


def load():
    s = pd.read_parquet(DATA / "orb_scores.parquet")
    ev = pd.read_parquet(DATA / "events.parquet", columns=["symbol", "session", "gap", "vol20", "n_items",
                                                          "news_surprise"])
    rows = []
    for f in sorted((DATA / "minute_parts").glob("*.parquet")):
        m = pd.read_parquet(f)
        if m.empty:
            continue
        et = pd.to_datetime(m.t, utc=True).dt.tz_convert("America/New_York").dt.strftime("%H:%M")
        m = m.assign(et=et)
        m = m[(m.et >= "09:30") & (m.et < "16:00")]
        for sym, g in m.groupby("symbol"):
            g = g.sort_values("et")
            if len(g) < 300 or g.et.iloc[0] != "09:30":
                continue
            o = g.o.iloc[0]
            px = {}
            for k in MARKS:
                last = g[g.et < k]
                px[k] = last.c.iloc[-1] if len(last) else np.nan
            vw = (g.c * g.v).cumsum() / g.v.cumsum()
            v935 = vw[g.et < "09:35"].iloc[-1]
            vol5 = g[g.et < "09:35"].v.sum()
            rows.append({"session": f.stem, "symbol": sym, "open": o, **{f"p{k}": v for k, v in px.items()},
                         "vwap935": v935, "vol5": vol5, "hi5": g[g.et < "09:35"].h.max(),
                         "lo5": g[g.et < "09:35"].l.min()})
    d = pd.DataFrame(rows).merge(ev, on=["symbol", "session"], how="left").merge(
        s[["symbol", "session", "s_both"]], on=["symbol", "session"], how="left")
    d["first5"] = d["p09:35"] / d.open - 1
    d["gap_z"] = d.gap / d.vol20
    for a, b in [("09:35", "10:00"), ("09:35", "10:30"), ("09:35", "11:30"), ("09:35", "15:58"),
                 ("10:00", "15:58"), ("11:30", "15:58"), ("15:30", "15:58")]:
        d[f"r_{a}_{b}"] = d[f"p{b}"] / d[f"p{a}"] - 1
    d["state"] = pd.Series(np.where(d.gap > 0, "gap_up", "gap_down"), index=d.index) + "_" + \
        pd.Series(np.where(d.first5 > 0, "first5_up", "first5_down"), index=d.index)
    d["period"] = np.where(d.session <= "2026-09-30", "DEV", "HOLDOUT")
    return d


def table(d, cols):
    out = {}
    for (per, st), g in d.groupby(["period", "state"]):
        out.setdefault(per, {})[st] = {"n": int(len(g)), **{
            c.replace("r_", ""): f"{g[c].mean() * 1e4:+.1f}bp (t={g[c].mean() / g[c].std() * np.sqrt(len(g)):+.2f})"
            for c in cols}}
    return out


def main():
    d = load()
    d.to_parquet(DATA / "intraday_paths.parquet", index=False)
    cols = [c for c in d.columns if c.startswith("r_")]
    res = {"by_state": table(d, cols)}
    # Strength of the first 5 minutes in volatility units, among big gaps only.
    d["first5_z"] = d.first5 / d.vol20
    d["big_gap"] = d.gap_z.abs() > 1
    res["big_gap_by_state"] = table(d[d.big_gap], cols)
    (HERE / "explore_intraday.json").write_text(json.dumps(res, indent=1))
    print("stock-days", len(d), "DEV", int((d.period == "DEV").sum()), "HOLDOUT", int((d.period == "HOLDOUT").sum()))
    for per in ("DEV", "HOLDOUT"):
        print(f"\n=== {per} ===")
        for st, v in res["by_state"][per].items():
            print(st, v)
        print("-- big gaps (|gap| > 1 sigma)")
        for st, v in res["big_gap_by_state"][per].items():
            print(st, v)


if __name__ == "__main__":
    main()
