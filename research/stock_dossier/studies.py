#!/usr/bin/env python3
"""Pre-registered studies on large AI-linked stocks. Rules are fixed before results.

DEV = 2016-01-01..2022-12-31, HOLDOUT = 2023-01-01..2026-12-04 (the AI cycle).
A finding counts only if it has the same sign in both and |t| >= 2 in HOLDOUT.
Returns are in basis points; "abn" = minus SMH (semiconductor ETF) over the same window.

S1 overnight vs intraday returns (Lou, Polk & Skouras 2019)
S2 pre-earnings run-up: close(t-6) -> close(t-1) before the reaction session (Frazzini & Lamont 2007)
S3 post-earnings drift: sign of day-1 reaction -> close(day1) -> close(day20)
S4 peer information transfer: peer's abnormal reaction on another firm's earnings day -> next 5 days
S5 panic in a bull market: VIX >= 1.25 x its 20d mean while stock > 200d MA -> next 5/20 days
S6 NVDA lead-lag: NVDA abnormal return day t -> peers' return day t+1
S7 large gaps (|gap| >= 2% and >= 1 sigma): same-day fill rate and open->close by gap direction
S8 3-sigma down day in an uptrend -> next 5 days
"""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("STOCK_DOSSIER_DATA", Path.home() / "QuantLocal" / "stock_dossier"))
STOCKS = ["SNDK", "NVDA", "TSLA", "MU", "AMD", "AVGO", "TSM", "WDC"]
SEMIS = ["SNDK", "NVDA", "MU", "AMD", "AVGO", "TSM", "WDC"]
SPLIT = "2023-01-01"


def stat(x):
    x = pd.Series(x).dropna()
    if len(x) < 3:
        return {"n": int(len(x))}
    return {"n": int(len(x)), "mean_bp": round(x.mean() * 1e4, 1), "t": round(x.mean() / x.std() * np.sqrt(len(x)), 2),
            "hit": round((x > 0).mean(), 3)}


def split(df, col, date="date"):
    return {"DEV": stat(df.loc[df[date] < SPLIT, col]), "HOLDOUT": stat(df.loc[df[date] >= SPLIT, col])}


def panel():
    p = pd.read_parquet(DATA / "prices.parquet").sort_values(["symbol", "date"]).reset_index(drop=True)
    g = p.groupby("symbol", group_keys=False)
    p["prev_close"] = g.close.shift(1)
    p["r_cc"] = p.close / p.prev_close - 1
    p["r_on"] = p.open / p.prev_close - 1
    p["r_id"] = p.close / p.open - 1
    p["vol20"] = g.r_cc.transform(lambda r: r.shift(1).rolling(20, min_periods=15).std())
    p["ma200"] = g.close.transform(lambda c: c.shift(1).rolling(200, min_periods=150).mean())
    p["ma50"] = g.close.transform(lambda c: c.shift(1).rolling(50, min_periods=40).mean())
    for h in (1, 5, 20):
        p[f"fwd{h}"] = g.close.shift(-h) / p.close - 1
    smh = p[p.symbol == "SMH"].set_index("date")
    for c in ("r_cc", "r_on", "r_id", "fwd1", "fwd5", "fwd20"):
        p[f"smh_{c}"] = p.date.map(smh[c])
        p[f"abn_{c}"] = p[c] - p[f"smh_{c}"]
    v = pd.read_parquet(DATA / "vix.parquet")[["date", "close"]].rename(columns={"close": "vix"})
    v["vix_ma20"] = v.vix.shift(1).rolling(20).mean()
    p = p.merge(v, on="date", how="left")
    return p


def earnings(p):
    """Reaction sessions for 8-K item 2.02 (earnings results), using EDGAR acceptance time."""
    f = pd.read_parquet(DATA / "filings.parquet")
    f = f[f.form.isin(["8-K"]) & f["items"].fillna("").str.contains("2.02")]
    et = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
    f = f.assign(et=et, day=et.dt.strftime("%Y-%m-%d"), mins=et.dt.hour * 60 + et.dt.minute)
    sessions = pd.Index(sorted(p.date.unique()))
    pos_left = sessions.searchsorted(f.day, side="left")
    pos_right = sessions.searchsorted(f.day, side="right")
    on_session = (pos_left < len(sessions)) & (sessions[np.minimum(pos_left, len(sessions) - 1)] == f.day.values)
    pre = on_session & (f.mins.values < 570)
    idx = np.where(pre, pos_left, pos_right)  # intraday/after-close -> next session
    ok = idx < len(sessions)
    e = f[ok].assign(reaction=sessions[idx[ok]])[["symbol", "reaction", "et"]]
    return e.drop_duplicates(["symbol", "reaction"])


def main():
    p = panel()
    s = p[p.symbol.isin(STOCKS)].copy()
    res = {}

    # S1 overnight vs intraday
    res["S1_overnight"] = split(s, "r_on")
    res["S1_intraday"] = split(s, "r_id")
    up = s[s.close.shift(0) > 0]
    res["S1_overnight_in_uptrend(>50dMA)"] = split(s[s.prev_close > s.ma50], "r_on")
    res["S1_intraday_in_uptrend(>50dMA)"] = split(s[s.prev_close > s.ma50], "r_id")
    res["S1_by_stock_holdout"] = {k: {"overnight": stat(g.r_on)["mean_bp"], "intraday": stat(g.r_id)["mean_bp"]}
                                  for k, g in s[s.date >= SPLIT].groupby("symbol")}

    # Earnings-based studies
    e = earnings(p)
    idx = {(r.symbol, r.date): i for i, r in enumerate(s[["symbol", "date"]].itertuples(index=False))}
    s = s.reset_index(drop=True)
    by_sym = {k: g.reset_index(drop=True) for k, g in s.groupby("symbol")}
    rows = []
    for r in e.itertuples():
        g = by_sym.get(r.symbol)
        if g is None:
            continue
        hit = g.index[g.date == r.reaction]
        if not len(hit):
            continue
        i = hit[0]
        if i < 7 or i + 21 >= len(g):
            continue
        smh = p[p.symbol == "SMH"].set_index("date").close
        def abn(a, b):
            da, db = g.date[a], g.date[b]
            return (g.close[b] / g.close[a] - 1) - (smh.get(db, np.nan) / smh.get(da, np.nan) - 1)
        rows.append({"symbol": r.symbol, "date": r.reaction,
                     "pre_runup_abn": abn(i - 6, i - 1),           # S2
                     "day1_abn": abn(i - 1, i),                     # reaction
                     "drift_abn": abn(i, i + 20),                   # S3 base
                     "drift5_abn": abn(i, i + 5)})
    ev = pd.DataFrame(rows)
    ev["drift_signed"] = np.sign(ev.day1_abn) * ev.drift_abn
    res["S2_pre_earnings_runup"] = split(ev, "pre_runup_abn")
    res["S3_post_earnings_drift_signed_20d"] = split(ev, "drift_signed")
    big = ev[ev.day1_abn.abs() >= 0.05]
    res["S3_drift_after_big_reaction(>=5%)"] = split(big, "drift_signed")
    res["S3_reaction_mean_abs_bp"] = round(ev.day1_abn.abs().mean() * 1e4, 1)

    # S4 peer transfer: on reporter's reaction day, peers' abnormal move -> peers' next 5 days
    peer_rows = []
    sp = s.set_index(["symbol", "date"])
    for r in ev.itertuples():
        if r.symbol not in SEMIS:
            continue
        for peer in SEMIS:
            if peer == r.symbol or (peer, r.date) not in sp.index:
                continue
            q = sp.loc[(peer, r.date)]
            peer_rows.append({"date": r.date, "reporter": r.symbol, "peer": peer, "reporter_day1": r.day1_abn,
                              "peer_day1": q.abn_r_cc, "peer_next5": q.abn_fwd5})
    pr = pd.DataFrame(peer_rows)
    pr["continuation"] = np.sign(pr.peer_day1) * pr.peer_next5
    pr["follow_reporter"] = np.sign(pr.reporter_day1) * pr.peer_next5
    res["S4_peer_continuation_5d"] = split(pr, "continuation")
    res["S4_peer_follows_reporter_5d"] = split(pr, "follow_reporter")
    mu = pr[(pr.reporter == "MU") & pr.peer.isin(["SNDK", "WDC"])]
    res["S4_MU_reports_to_SNDK_WDC_5d"] = split(mu, "follow_reporter")

    # S5 panic in a bull market (de-clustered: first signal per symbol per 10 sessions)
    sig = s[(s.vix >= 1.25 * s.vix_ma20) & (s.prev_close > s.ma200)].copy()
    sig = sig.sort_values(["symbol", "date"])
    keep, last = [], {}
    for r in sig.itertuples():
        d = pd.Timestamp(r.date)
        if r.symbol not in last or (d - last[r.symbol]).days > 14:
            keep.append(r.Index)
            last[r.symbol] = d
    ps = sig.loc[keep]
    res["S5_panic_in_bull_fwd5"] = split(ps, "fwd5")
    res["S5_panic_in_bull_fwd20"] = split(ps, "fwd20")
    res["S5_unconditional_fwd5"] = split(s.iloc[::5], "fwd5")
    res["S5_unconditional_fwd20"] = split(s.iloc[::20], "fwd20")
    res["S5_panic_in_bear(<200dMA)_fwd20"] = split(s[(s.vix >= 1.25 * s.vix_ma20) & (s.prev_close < s.ma200)].iloc[::5], "fwd20")

    # S6 NVDA lead-lag
    nv = p[p.symbol == "NVDA"].set_index("date").abn_r_cc
    peers = s[s.symbol.isin(["SNDK", "MU", "AMD", "AVGO", "TSM", "WDC"])].copy()
    peers["nvda_today"] = peers.date.map(nv)
    peers["follow"] = np.sign(peers.nvda_today) * peers.groupby("symbol").abn_r_cc.shift(-1)
    res["S6_peers_follow_NVDA_next_day"] = split(peers, "follow")
    peers["big"] = peers.nvda_today.abs() >= 0.03
    res["S6_after_big_NVDA_move(>=3%)"] = split(peers[peers.big], "follow")

    # S7 large gaps
    gp = s[(s.r_on.abs() >= 0.02) & (s.r_on.abs() >= s.vol20)].copy()
    gp["filled"] = np.where(gp.r_on > 0, gp.low <= gp.prev_close, gp.high >= gp.prev_close).astype(float)
    gp["with_gap"] = np.sign(gp.r_on) * gp.r_id
    res["S7_gap_fill_rate"] = {k: round(g.filled.mean(), 3) for k, g in (("DEV", gp[gp.date < SPLIT]), ("HOLDOUT", gp[gp.date >= SPLIT]))}
    res["S7_open_to_close_in_gap_direction"] = split(gp, "with_gap")
    res["S7_gap_up_with_news_of_earnings"] = None

    # S8 3-sigma down day in an uptrend
    crash = s[(s.r_cc <= -3 * s.vol20) & (s.prev_close > s.ma200)]
    res["S8_3sigma_drop_in_uptrend_fwd5"] = split(crash, "fwd5")
    res["S8_3sigma_drop_in_uptrend_abn_fwd5"] = split(crash, "abn_fwd5")

    res.pop("S7_gap_up_with_news_of_earnings")
    (HERE / "studies_results.json").write_text(json.dumps(res, indent=1, default=str))
    ev.to_csv(DATA / "earnings_events.csv", index=False)
    for k, v in res.items():
        print(k, v)


if __name__ == "__main__":
    main()
