#!/usr/bin/env python3
"""Option-market features for every candidate short day (liquid, news this morning, 3-day run vs SPY >= 3%).
For stock-day (s, d): contracts expiring d..d+45 with strikes within +-15% of the raw close of d-1; daily option bars
for the 6 sessions before d (nothing from d itself -> known before the open). Features from options.daily_features:
call/put volume and $, OTM call $, short-dated call $, ATM 30-day IV, skew; plus surges vs the earlier days.
Cached per symbol in ~/QuantLocal/s610_search/opt_cache/ (resumable). -> opt_feats.parquet"""
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "stock_dossier"))
sys.path.insert(0, str(HERE.parent / "news_alpha_20261206"))
from fetch import Client  # noqa: E402
from options import daily_features  # noqa: E402

Q = Path.home() / "QuantLocal/s610_search"
CACHE = Q / "opt_cache"
CACHE.mkdir(exist_ok=True)
c = Client(per_minute=190)


def raw_closes(sym, start, end):
    rows, q = [], {"symbols": sym, "timeframe": "1Day", "start": start, "end": end, "adjustment": "raw", "feed": "sip", "limit": 10000}
    while True:
        d = c.get("https://data.alpaca.markets/v2/stocks/bars", q)
        rows += [(b["t"][:10], b["c"]) for b in (d.get("bars") or {}).get(sym, [])]
        if not d.get("next_page_token"):
            return pd.DataFrame(rows, columns=["date", "spot"])
        q["page_token"] = d["next_page_token"]


def contracts(sym, exp_lo, exp_hi, k_lo, k_hi):
    out = []
    for status in ("inactive", "active"):
        q = {"underlying_symbols": sym, "status": status, "expiration_date_gte": exp_lo, "expiration_date_lte": exp_hi,
             "strike_price_gte": f"{k_lo:.2f}", "strike_price_lte": f"{k_hi:.2f}", "limit": 10000}
        while True:
            d = c.get("https://paper-api.alpaca.markets/v2/options/contracts", q)
            out += d.get("option_contracts", [])
            if not d.get("next_page_token"):
                break
            q["page_token"] = d["next_page_token"]
    if not out:
        return pd.DataFrame(columns=["symbol", "type", "strike", "expiration_date"])
    df = pd.DataFrame(out)
    df["strike"] = df.strike_price.astype(float)
    return df[["symbol", "type", "strike", "expiration_date"]].drop_duplicates("symbol")


def opt_bars(syms, start, end):
    rows = []
    for i in range(0, len(syms), 100):
        q = {"symbols": ",".join(syms[i:i + 100]), "timeframe": "1Day", "start": start, "end": end, "limit": 10000}
        while True:
            d = c.get("https://data.alpaca.markets/v1beta1/options/bars", q)
            for s, bs in (d.get("bars") or {}).items():
                rows += [(s, b["t"][:10], b["c"], b["v"], b.get("vw") or b["c"]) for b in bs]
            if not d.get("next_page_token"):
                break
            q["page_token"] = d["next_page_token"]
    return pd.DataFrame(rows, columns=["contract", "date", "close", "volume", "vwap"])


def do_symbol(sym, dates, days):
    f = CACHE / f"{sym}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    px = raw_closes(sym, str((dates.min() - pd.Timedelta(days=20)).date()), str(dates.max().date()))
    if px.empty:
        return pd.DataFrame()
    px["date"] = pd.to_datetime(px.date)
    out = []
    for d in dates:
        i = days.searchsorted(d)
        win = days[max(0, i - 6):i]
        prev = px[px.date < d]
        if len(win) < 3 or prev.empty:
            continue
        spot = prev.spot.iloc[-1]
        cs = contracts(sym, str(d.date()), str((d + pd.Timedelta(days=45)).date()), spot * .85, spot * 1.15)
        if cs.empty:
            continue
        ob = opt_bars(cs.symbol.tolist(), str(win[0].date()), str(win[-1].date()))
        if ob.empty:
            continue
        ob = ob.merge(cs.rename(columns={"symbol": "contract"}), on="contract")
        ob["date"] = pd.to_datetime(ob.date)
        feat = daily_features(ob, px[px.date.isin(win)][["date", "spot"]])
        if feat.empty:
            continue
        feat = feat.sort_values("date")
        last, early = feat.iloc[-1], feat.iloc[:-1]
        tot = last.call_vol + last.put_vol
        row = {"symbol": sym, "date": d, "opt_days": len(feat), "pc_vol": last.put_vol / max(last.call_vol, 1),
               "pc_usd": last.put_usd / max(last.call_usd, 1), "opt_vol": tot,
               "opt_surge": tot / max((early.call_vol + early.put_vol).mean(), 1) if len(early) else np.nan,
               "otm_call_share": last.otm_call_usd / max(last.call_usd + last.put_usd, 1),
               "short_call_share": last.short_dated_call_usd / max(last.call_usd + last.put_usd, 1),
               "call_usd_surge": last.call_usd / max(early.call_usd.mean(), 1) if len(early) else np.nan,
               "iv": last.get("iv_atm30", np.nan), "skew": last.get("skew", np.nan)}
        ivs = feat.get("iv_atm30")
        if ivs is not None and ivs.notna().sum() >= 2:
            row["iv_chg"] = ivs.dropna().iloc[-1] - ivs.dropna().iloc[0]
        out.append(row)
    df = pd.DataFrame(out)
    df.to_parquet(f, index=False)
    return df


def main():
    P = pd.read_parquet(Q / "panel_short_slim.parquet", columns=["date", "symbol", "dv", "fresh", "run3"])
    days = pd.DatetimeIndex(np.sort(P.date.unique()))
    cand = P[(P.dv >= 3e8) & (P.fresh > 0) & (P.run3 >= .03)]
    groups = {s: pd.DatetimeIndex(sorted(g.date.unique())) for s, g in cand.groupby("symbol")}
    print(f"{len(cand)} stock-days, {len(groups)} symbols", flush=True)
    frames, done = [], 0
    with ThreadPoolExecutor(8) as ex:
        futs = {ex.submit(do_symbol, s, d, days): s for s, d in groups.items()}
        for fu in as_completed(futs):
            done += 1
            try:
                frames.append(fu.result())
            except Exception as e:  # keep going; the symbol is retried next run (no cache file)
                print("fail", futs[fu], repr(e)[:120], flush=True)
            if done % 25 == 0:
                print(f"{done}/{len(groups)} symbols", flush=True)
    df = pd.concat([f for f in frames if len(f)], ignore_index=True)
    df.to_parquet(Q / "opt_feats.parquet", index=False)
    print("stock-days with option features", len(df), "| IV available", int(df.iv.notna().sum()))


if __name__ == "__main__":
    main()
