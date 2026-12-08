#!/usr/bin/env python3
"""Can the news-importance (|move|) signal be monetized? Buy an ATM straddle at the open on the
top-K names by predicted abnormal magnitude (s_both, walk-forward), sell at the close.
Compare with the same trade on K names drawn from the bottom of the ranking (control) and with
the price-only score. Option prices: Alpaca daily option bars (o = first trade, c = last trade),
nearest expiry 2-10 calendar days out, strike closest to the stock's open. Cost: 3% of premium
round trip (assumption for liquid ATM options). Output DATA/straddles.parquet.
"""
import json, sys
from pathlib import Path
import numpy as np
import pandas as pd
from fetch import Client
from diagnose import DATA

HERE = Path(__file__).resolve().parent
K = 10

def straddle(c, sym, day, spot):
    d0 = pd.Timestamp(day)
    q = {"underlying_symbols": sym, "expiration_date_gte": str((d0 + pd.Timedelta(days=2)).date()),
         "expiration_date_lte": str((d0 + pd.Timedelta(days=10)).date()),
         "strike_price_gte": round(spot * 0.9, 2), "strike_price_lte": round(spot * 1.1, 2), "limit": 1000}
    cs = []
    for status in ("inactive", "active"):
        cs += c.get("https://paper-api.alpaca.markets/v2/options/contracts", {**q, "status": status}).get("option_contracts", [])
    if not cs:
        return None
    df = pd.DataFrame(cs)
    df["k"] = df.strike_price.astype(float)
    exp = df.expiration_date.min()
    df = df[df.expiration_date == exp]
    k = df.k.iloc[(df.k - spot).abs().argmin()]
    legs = df[df.k == k]
    if set(legs.type) != {"call", "put"}:
        return None
    b = c.get("https://data.alpaca.markets/v1beta1/options/bars",
              {"symbols": ",".join(legs.symbol), "timeframe": "1Day", "start": day, "end": day}).get("bars") or {}
    if len(b) < 2:
        return None
    o = sum(v[0]["o"] for v in b.values()); cl = sum(v[0]["c"] for v in b.values())
    vol = min(v[0]["v"] for v in b.values())
    return {"expiry": exp, "strike": k, "prem_open": o, "prem_close": cl, "min_leg_volume": vol}

def main():
    c = Client()
    s = pd.read_parquet(DATA / "orb_scores.parquet")
    ev = pd.read_parquet(DATA / "events.parquet", columns=["symbol", "session", "open", "close", "oc"])
    s = s.merge(ev, on=["symbol", "session"])
    s = s[s.prev_close >= 10]
    from concurrent.futures import ThreadPoolExecutor
    out = DATA / "straddles.parquet"
    done = pd.read_parquet(out) if out.exists() else pd.DataFrame(columns=["session"])
    rows = done.to_dict("records")
    jobs = []
    for d, g in s.groupby("session"):
        if d in set(done.session):
            continue
        g = g.sort_values("s_both", ascending=False)
        jobs += [(d, "top", r) for r in g.head(K).itertuples()]
        jobs += [(d, "control", r) for r in g.iloc[len(g) // 2: len(g) // 2 + K].itertuples()]

    def work(job):
        d, grp, r = job
        try:
            x = straddle(c, r.symbol, d, r.open)
        except Exception:
            return None
        return {"session": d, "group": grp, "symbol": r.symbol, "oc": r.oc, **x} if x else None

    with ThreadPoolExecutor(8) as ex:
        for i, x in enumerate(ex.map(work, jobs), 1):
            if x:
                rows.append(x)
            if i % 100 == 0:
                print(i, len(jobs), len(rows), flush=True)
                pd.DataFrame(rows).to_parquet(out, index=False)
    pd.DataFrame(rows).to_parquet(out, index=False)
    print("done", len(rows))


if __name__ == "__main__":
    main()
