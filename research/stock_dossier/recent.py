#!/usr/bin/env python3
"""Short/medium-term multi-source model on the focused stocks, 2026-05 .. 2026-12-04.

Every feature is known at the close of day t. Sources: price/trend, options (IV, IV-RV,
put/call, skew), VIX and SMH regime, insider Form 4 sales, earnings calendar, news flow.
Walk-forward: on each day t the model is fit only on rows whose target ended by t
(expanding window), then predicts each stock's next-H-day return. Positions: sign(pred)
per stock (long or short), sized by |pred| rank, held H days in 1/H overlapping tranches.
Gross exposure 2x of $45k. Cost 5 bp per side.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

HERE = Path(__file__).resolve().parent
from studies import DATA, STOCKS, earnings, panel  # noqa: E402

EQUITY, GROSS, COST = 45_000.0, 2.0, 0.0005
NEWS = Path.home() / "QuantLocal" / "news_alpha_data" / "news.parquet"
START, FIRST_TEST = "2026-05-01", "2026-07-01"


def build():
    p = panel()
    g = p.groupby("symbol", group_keys=False)
    p["ret5"] = g.close.pct_change(5)
    p["ret20"] = g.close.pct_change(20)
    p["dist_ma50"] = p.close / p.ma50 - 1
    p["ma20"] = g.close.transform(lambda c: c.rolling(20).mean())
    p["dist_ma20"] = p.close / p.ma20 - 1
    p["rv20"] = g.r_cc.transform(lambda r: r.rolling(20).std() * np.sqrt(252))
    for h in (1, 3, 5, 10):
        p[f"y{h}"] = g.close.shift(-h) / p.close - 1
    smh = p[p.symbol == "SMH"].set_index("date")
    p["smh_ret5"] = p.date.map(smh.ret5)
    p["smh_dist50"] = p.date.map(smh.dist_ma50)
    p["vix_rel"] = p.vix / p.vix_ma20 - 1
    p["vix_chg5"] = p.date.map(p[p.symbol == "SPY"].set_index("date").vix.pct_change(5))
    s = p[p.symbol.isin(STOCKS) & (p.date >= "2026-03-01")].copy()

    o = pd.read_parquet(DATA / "options_signals.parquet")[
        ["symbol", "date", "iv_atm30", "skew", "O1", "O3", "O4", "O5"]]
    s = s.merge(o, on=["symbol", "date"], how="left")
    s["iv_pct60"] = s.groupby("symbol").iv_atm30.transform(lambda x: x.rolling(60, min_periods=15).rank(pct=True))

    # insider: opportunistic (non-plan) and planned net sales in trailing 30 calendar days, as % of 20d dollar volume
    ins = pd.read_parquet(DATA / "insiders.parquet")
    ins["avail"] = pd.to_datetime(ins.filed_at, utc=True).dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None)
    s["dt"] = pd.to_datetime(s.date)
    s["dollar_vol20"] = s.groupby("symbol").apply(lambda x: (x.close * x.volume).rolling(20).mean()).reset_index(level=0, drop=True)
    for plan, col in ((False, "ins_opp"), (True, "ins_plan")):
        q = ins[ins.planned_10b5_1 == plan]
        vals = []
        for r in s[["symbol", "dt"]].itertuples(index=False):
            m = q[(q.symbol == r.symbol) & (q.avail < r.dt + pd.Timedelta(hours=20)) & (q.avail >= r.dt - pd.Timedelta(days=30))]
            vals.append(m.value.sum())
        s[col] = np.array(vals) / s.dollar_vol20

    # earnings calendar: sessions since last release; expected next release ~ last + 63 sessions
    e = earnings(p)
    sess = pd.Index(sorted(p.date.unique()))
    pos = {d: i for i, d in enumerate(sess)}
    since = []
    for r in s[["symbol", "date"]].itertuples(index=False):
        past = e[(e.symbol == r.symbol) & (e.reaction <= r.date)].reaction
        since.append(pos[r.date] - pos[past.max()] if len(past) else np.nan)
    s["days_since_earn"] = since
    s["pre_earn_window"] = ((s.days_since_earn >= 55) & (s.days_since_earn <= 63)).astype(float)
    s["post_earn"] = (s.days_since_earn <= 3).astype(float)

    # news flow: articles tagged with the stock, last 3 sessions vs trailing 40-session mean
    n = pd.read_parquet(NEWS, columns=["session", "symbols"])
    n = n.assign(sym=n.symbols.str.split(",")).explode("sym")
    cnt = n[n.sym.isin(STOCKS)].groupby(["sym", "session"]).size().rename("n").reset_index()
    cnt = cnt.rename(columns={"sym": "symbol", "session": "date"})
    s = s.merge(cnt, on=["symbol", "date"], how="left").fillna({"n": 0})
    s["news3"] = s.groupby("symbol").n.transform(lambda x: x.rolling(3).sum())
    s["news_abn"] = s.news3 / (s.groupby("symbol").n.transform(lambda x: x.rolling(40, min_periods=10).mean()) * 3 + 1)
    return s[s.date >= START].reset_index(drop=True)


FEATURES = ["r_cc", "r_on", "r_id", "ret5", "ret20", "dist_ma20", "dist_ma50", "rv20",
            "smh_ret5", "smh_dist50", "vix", "vix_rel", "vix_chg5",
            "iv_atm30", "iv_pct60", "skew", "O1", "O3", "O4", "O5",
            "ins_opp", "ins_plan", "pre_earn_window", "post_earn", "news_abn"]


def walk_forward(s, h, alpha=50.0):
    dates = sorted(s.date.unique())
    X = s[FEATURES].astype(float)
    # robust scaling with expanding statistics would leak nothing; use clipping + per-feature expanding z
    preds = pd.Series(np.nan, index=s.index)
    for i, d in enumerate(dates):
        if d < FIRST_TEST:
            continue
        train_end = dates[i - h] if i - h >= 0 else None  # targets of rows <= dates[i-h] are fully known by d
        tr = s.index[(s.date <= train_end)]
        te = s.index[s.date == d]
        Xtr = X.loc[tr]
        mu, sd = Xtr.mean(), Xtr.std().replace(0, 1)
        Z = ((X.loc[tr] - mu) / sd).clip(-4, 4).fillna(0)
        y = s.loc[tr, f"y{h}"].clip(-0.3, 0.3)
        ok = y.notna()
        m = Ridge(alpha=alpha).fit(Z[ok], y[ok])
        preds.loc[te] = m.predict(((X.loc[te] - mu) / sd).clip(-4, 4).fillna(0))
        if d == dates[-1]:
            coef = pd.Series(m.coef_, index=FEATURES)
    return preds, coef


def backtest(s, pred, h):
    """Daily P&L of overlapping tranches: each day's book is the average of the last h signal days."""
    s = s.assign(pred=pred)
    dates = sorted(s.date.unique())
    w = {}
    for d, g in s[s.pred.notna()].groupby("date"):
        x = g.set_index("symbol").pred
        wt = x / x.abs().sum() if x.abs().sum() > 0 else x * 0
        w[d] = wt
    W = pd.DataFrame(w).T.reindex(dates).fillna(0)
    book = W.rolling(h, min_periods=1).mean().shift(1)  # signal at close d, traded at close d, earns d+1
    R = s.pivot(index="date", columns="symbol", values="r_cc").reindex(dates)
    gross = (book * R).sum(axis=1) * GROSS
    turnover = book.diff().abs().sum(axis=1) * GROSS
    pnl = gross - turnover * COST
    started = book.abs().sum(axis=1) > 0
    return pnl[started], book[started]


def summary(pnl, a, b=None):
    x = pnl[(pnl.index >= a) & ((pnl.index <= b) if b else True)]
    return {"days": int(len(x)), "total_pct": round(((1 + x).prod() - 1) * 100, 1), "usd_per_day": round(x.mean() * EQUITY),
            "sharpe": round(x.mean() / x.std() * np.sqrt(252), 2) if x.std() > 0 else None,
            "hit": round((x > 0).mean(), 2), "worst_day_usd": round(x.min() * EQUITY)}


def main():
    s = build()
    s.to_parquet(DATA / "recent_features.parquet", index=False)
    res = {}
    for h in (1, 3, 5, 10):
        pred, coef = walk_forward(s, h)
        pnl, book = backtest(s, pred, h)
        res[f"H{h}"] = {"Jul-Sep": summary(pnl, "2026-07-01", "2026-10-05"),
                        "last_2m": summary(pnl, "2026-10-06"), "last_2w": summary(pnl, "2026-11-20"),
                        "all_test": summary(pnl, "2026-07-01"),
                        "avg_net_exposure": round(float(book.sum(axis=1).mean() * GROSS), 2),
                        "top_coefs": coef.abs().sort_values(ascending=False).head(8).index.tolist(),
                        "coef_signs": coef.round(4).to_dict()}
        s[f"pred{h}"] = pred
        pnl.to_csv(DATA / f"recent_pnl_H{h}.csv")
    # baselines
    dates = sorted(s.date.unique())
    R = s.pivot(index="date", columns="symbol", values="r_cc").reindex(dates)
    bh = R.mean(axis=1) * GROSS
    res["buy_hold_2x"] = {"Jul-Sep": summary(bh, "2026-07-01", "2026-10-05"), "last_2m": summary(bh, "2026-10-06"),
                          "last_2w": summary(bh, "2026-11-20")}
    res["latest_predictions"] = s[s.date == s.date.max()].set_index("symbol")[[f"pred{h}" for h in (1, 3, 5, 10)]].mul(100).round(2).to_dict(orient="index")
    (HERE / "recent_results.json").write_text(json.dumps(res, indent=1, default=str))
    for k, v in res.items():
        print(k, json.dumps(v, default=str)[:900])


if __name__ == "__main__":
    main()
