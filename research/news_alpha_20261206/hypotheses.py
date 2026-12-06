#!/usr/bin/env python3
"""Pre-registered tests of published cross-sectional anomalies on 2026 US stocks.

Rules are fixed before looking at results (no parameter search). Universe each
day: price >= $5 and 20-day average dollar volume >= $20M (liquid, no pennies).
Each test is a daily long-short portfolio: equal-weight top decile vs bottom
decile of a signal known before entry; costs 5 bp per side per leg (10 bp round
trip on each leg). We report net bps/day of the long-short book, t-stat, and the
$ figure for a $45,000 account at 4x gross ($90k long + $90k short).

H1 short-term reversal (Jegadeesh 1990; Lehmann 1990)
    signal: yesterday's close-to-close return; trade: close(t-1) -> close(t), short winners.
H2 news momentum vs no-news reversal (Chan 2003)
    H1 split by whether the stock had overnight news before session t-1.
H3 overnight gap reverses intraday (Lou, Polk & Skouras 2019 tug of war)
    signal: open(t)/close(t-1)-1; trade open(t) -> close(t), short gap-ups.
H4 high-volume return premium (Gervais, Kaniel & Mingelgrin 2001)
    signal: dollar volume(t-1)/adv20; trade close(t-1) -> close(t+4), long high volume.
H6 post-news drift
    news stocks only, signal: market-relative return on the news session t;
    trade close(t) -> close(t+5).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
COST = 0.0005
GROSS_SIDE = 90_000.0  # $45k at 4x: $90k long + $90k short


def panel():
    b = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"]).reset_index(drop=True)
    g = b.groupby("symbol", group_keys=False)
    b["prev_close"] = g.close.shift(1)
    b["r_cc"] = b.close / b.prev_close - 1
    b["r_oc"] = b.close / b.open - 1
    b["gap"] = b.open / b.prev_close - 1
    b["dv"] = b.close * b.volume
    g = b.groupby("symbol", group_keys=False)
    b["adv20"] = g.dv.transform(lambda d: d.shift(1).rolling(20, min_periods=15).mean())
    b["fwd_cc1"] = g.r_cc.shift(-1)                       # close(t) -> close(t+1)
    b["fwd_cc5"] = g.close.shift(-5) / b.close - 1        # close(t) -> close(t+5)
    b["abn_vol"] = b.dv / b.adv20
    spy = b[b.symbol == "SPY"].set_index("date")[["r_cc", "r_oc", "fwd_cc1", "fwd_cc5"]].add_prefix("spy_")
    b = b.join(spy, on="date")
    b["liquid"] = (b.prev_close >= 5) & (b.adv20 >= 20e6) & (b.symbol != "SPY")
    ev = pd.read_parquet(DATA / "events.parquet", columns=["symbol", "session"])
    b = b.merge(ev.assign(news=True).rename(columns={"session": "date"}), on=["symbol", "date"], how="left")
    b["news"] = b.news.fillna(False).astype(bool)
    return b


def long_short(df, signal, ret, long_high=True, bucket=0.1, min_names=50):
    rows = []
    for d, g in df.dropna(subset=[signal, ret]).groupby("date"):
        if len(g) < min_names:
            continue
        lo, hi = g[signal].quantile([bucket, 1 - bucket])
        top, bot = g[g[signal] >= hi], g[g[signal] <= lo]
        L, S = (top, bot) if long_high else (bot, top)
        rows.append((d, L[ret].mean() - S[ret].mean() - 4 * COST, len(L)))
    return pd.DataFrame(rows, columns=["date", "ls", "n"]).set_index("date")


def summarize(ls, hold_days=1):
    x = ls.ls / hold_days  # overlapping multi-day holds -> per-day contribution
    t = x.mean() / x.std() * np.sqrt(len(x) / hold_days)  # crude overlap correction
    return {"days": int(len(x)), "net_bps_per_day": round(x.mean() * 1e4, 1), "t_stat": round(t, 2),
            "win_days": round((x > 0).mean(), 3), "usd_per_day_45k_4x": round(x.mean() * GROSS_SIDE, 0),
            "names_per_side": int(ls.n.median())}


def main():
    b = panel()
    u = b[b.liquid]
    first_news = b.loc[b.news, "date"].min()
    res = {}
    # H1: signal r_cc(t), hold close(t)->close(t+1); short the winners.
    res["H1_short_term_reversal"] = summarize(long_short(u, "r_cc", "fwd_cc1", long_high=False))
    # H2: split by news on session t (overnight news before t's open).
    un = u[u.date >= first_news]
    res["H2_reversal_no_news"] = summarize(long_short(un[~un.news], "r_cc", "fwd_cc1", long_high=False))
    res["H2_momentum_with_news"] = summarize(long_short(un[un.news], "r_cc", "fwd_cc1", long_high=True, min_names=30))
    # H3: gap reverses intraday; short gap-ups, buy gap-downs, open->close.
    res["H3_gap_intraday_reversal_all"] = summarize(long_short(u, "gap", "r_oc", long_high=False))
    res["H3_gap_reversal_no_news"] = summarize(long_short(un[~un.news], "gap", "r_oc", long_high=False))
    res["H3_gap_reversal_with_news"] = summarize(long_short(un[un.news], "gap", "r_oc", long_high=False, min_names=30))
    # H4: high abnormal volume premium, 5-day hold.
    res["H4_high_volume_premium"] = summarize(long_short(u, "abn_vol", "fwd_cc5", long_high=True), hold_days=5)
    # H6: post-news drift on market-relative news-day return, 5-day hold.
    nn = un[un.news].assign(abn_r=lambda d: d.r_cc - d.spy_r_cc)
    res["H6_post_news_drift"] = summarize(long_short(nn, "abn_r", "fwd_cc5", long_high=True, min_names=30), hold_days=5)
    res["_sample"] = {"first_date": str(u.date.min()), "last_date": str(u.date.max()),
                      "news_from": str(first_news), "liquid_names_per_day": int(u.groupby("date").size().median())}
    (HERE / "hypotheses_results.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)


if __name__ == "__main__":
    main()
