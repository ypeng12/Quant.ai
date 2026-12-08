#!/usr/bin/env python3
"""Daily option-market panel for the focused stocks (Alpaca option bars, incl. expired contracts).

For each stock and session: call/put volume and dollar volume, put/call ratios,
30-day ATM implied volatility (Black-Scholes on near-ATM closes, interpolated between
the two expiries around 30 days) and 25-delta-ish skew proxy (OTM put IV - OTM call IV
at 0.9 / 1.1 moneyness). Output: DATA/options_daily.parquet.
"""
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "news_alpha_20261206"))
from fetch import Client  # noqa: E402
from studies import DATA, STOCKS  # noqa: E402

START = os.getenv("OPT_START", "2026-05-01")
END = os.getenv("OPT_END", "2026-12-04")
TAG = os.getenv("OPT_TAG", "")
RATE = 0.04


def contracts(c, sym, lo, hi):
    out = []
    for status in ("inactive", "active"):
        token = None
        while True:
            q = {"underlying_symbols": sym, "status": status, "expiration_date_gte": START,
                 "expiration_date_lte": str((pd.Timestamp(END) + pd.Timedelta(days=75)).date()), "limit": 10000}
            if token:
                q["page_token"] = token
            d = c.get("https://paper-api.alpaca.markets/v2/options/contracts", q)
            out += d.get("option_contracts", [])
            token = d.get("next_page_token")
            if not token:
                break
    df = pd.DataFrame(out)
    df["strike"] = df.strike_price.astype(float)
    df = df[(df.strike >= lo) & (df.strike <= hi)]
    exp = pd.to_datetime(df.expiration_date)
    df = df[exp <= pd.Timestamp(END) + pd.Timedelta(days=75)]
    return df[["symbol", "type", "strike", "expiration_date"]].drop_duplicates("symbol")


def bars(c, syms):
    rows = []
    for i in range(0, len(syms), 100):
        chunk = syms[i:i + 100]
        token = None
        while True:
            q = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": START, "end": END, "limit": 10000}
            if token:
                q["page_token"] = token
            d = c.get("https://data.alpaca.markets/v1beta1/options/bars", q)
            for s, bs in (d.get("bars") or {}).items():
                rows += [(s, b["t"][:10], b["c"], b["v"], b.get("vw") or b["c"]) for b in bs]
            token = d.get("next_page_token")
            if not token:
                break
    return pd.DataFrame(rows, columns=["contract", "date", "close", "volume", "vwap"])


def bs_price(S, K, T, sig, call):
    if sig <= 0 or T <= 0:
        return max(0.0, (S - K) if call else (K - S))
    d1 = (math.log(S / K) + (RATE + sig * sig / 2) * T) / (sig * math.sqrt(T))
    d2 = d1 - sig * math.sqrt(T)
    N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    if call:
        return S * N(d1) - K * math.exp(-RATE * T) * N(d2)
    return K * math.exp(-RATE * T) * N(-d2) - S * N(-d1)


def implied_vol(price, S, K, T, call):
    lo, hi = 0.01, 5.0
    intrinsic = max(0.0, (S - K) if call else (K - S))
    if price <= intrinsic + 1e-6 or T <= 0:
        return np.nan
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(S, K, T, mid, call) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def daily_features(ob, px):
    ob = ob.merge(px, on="date", how="inner")
    ob["T"] = (pd.to_datetime(ob.expiration_date) - pd.to_datetime(ob.date)).dt.days / 365.0
    ob["m"] = ob.strike / ob.spot
    ob["dollar"] = ob.volume * ob.vwap * 100
    out = []
    for d, g in ob.groupby("date"):
        call, put = g[g.type == "call"], g[g.type == "put"]
        row = {"date": d, "call_vol": call.volume.sum(), "put_vol": put.volume.sum(),
               "call_usd": call.dollar.sum(), "put_usd": put.dollar.sum(),
               "otm_call_usd": call[call.m > 1.05].dollar.sum(), "otm_put_usd": put[put.m < 0.95].dollar.sum(),
               "short_dated_call_usd": call[call["T"] <= 8 / 365].dollar.sum()}
        # IV from liquid contracts with T between 7 and 75 days (last trade on that day only)
        liq = g[(g.volume >= 5) & (g["T"] >= 7 / 365) & (g["T"] <= 75 / 365)].copy()
        if len(liq):
            liq["iv"] = [implied_vol(r.close, r.spot, r.strike, r.T, r.type == "call") for r in liq.itertuples()]
            liq = liq.dropna(subset=["iv"])
            liq = liq[(liq.iv > 0.05) & (liq.iv < 4)]
            atm = liq[(liq.m > 0.95) & (liq.m < 1.05)]
            if len(atm):
                w = 1 / (1 + (atm["T"] * 365 - 30).abs())
                row["iv_atm30"] = float(np.average(atm.iv, weights=w * atm.volume))
            p, cl = liq[(liq.type == "put") & liq.m.between(0.85, 0.95)], liq[(liq.type == "call") & liq.m.between(1.05, 1.15)]
            if len(p) and len(cl):
                row["skew"] = float(np.average(p.iv, weights=p.volume) - np.average(cl.iv, weights=cl.volume))
        out.append(row)
    return pd.DataFrame(out)


def main():
    c = Client()
    px_all = pd.read_parquet(DATA / "prices.parquet")
    frames = []
    for sym in STOCKS:
        px = px_all[(px_all.symbol == sym) & (px_all.date >= START)][["date", "close"]].rename(columns={"close": "spot"})
        lo, hi = px.spot.min() * 0.7, px.spot.max() * 1.3
        cs = contracts(c, sym, lo, hi)
        ob = bars(c, cs.symbol.tolist()).merge(cs.rename(columns={"symbol": "contract"}), on="contract")
        ob.to_parquet(DATA / f"option_bars_{sym}{TAG}.parquet", index=False)
        f = daily_features(ob, px)
        f["symbol"] = sym
        frames.append(f)
        print(sym, len(cs), "contracts", len(ob), "bars", flush=True)
    df = pd.concat(frames, ignore_index=True)
    df.to_parquet(DATA / f"options_daily{TAG}.parquet", index=False)
    print(df.groupby("symbol")[["iv_atm30", "skew"]].describe().round(2).to_string())


if __name__ == "__main__":
    main()
