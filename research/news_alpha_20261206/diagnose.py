#!/usr/bin/env python3
"""What CAN overnight news predict? Walk-forward, same monthly protocol as evaluate.py.

1. magnitude: |open-to-close| (is the stock "in play" today?)
2. gap follow-through: does the open gap continue or reverse into the close,
   among news stocks (gap is ~known from the 09:25 pre-market price)?
3. next-day drift: does today's news predict tomorrow's open-to-close?
"""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("NEWS_ALPHA_DATA", Path.home() / "QuantLocal" / "news_alpha_data"))  # outside iCloud-synced folders
PRICE = ["ret1", "ret5", "ret20", "vol20", "log_adv", "vol_ratio1", "ret1_z", "n_items", "n_sources",
         "news_surprise", "spy_ret1"]


def daily_ic(df, a, b):
    ics = df.groupby("session").apply(lambda d: d[[a, b]].corr("spearman").iloc[0, 1])
    ics = ics.dropna()
    return {"mean_ic": round(ics.mean(), 4), "t_stat": round(ics.mean() / ics.std() * np.sqrt(len(ics)), 2),
            "days": int(len(ics))}


def walk_forward(df, emb, target, feats):
    sessions = sorted(df.session.unique())
    out = pd.Series(np.nan, index=df.index)
    for m in sorted({s[:7] for s in sessions}):
        test_s = [s for s in sessions if s[:7] == m]
        train_s = [s for s in sessions if s < test_s[0]][:-1]
        if len(train_s) < 40:
            continue
        tr, te = df.session.isin(train_s).values, df.session.isin(test_s).values
        ok = tr & df[target].notna().values
        X = []
        if "price" in feats:
            sc = StandardScaler().fit(df.loc[ok, PRICE].fillna(0))
            X.append((np.clip(sc.transform(df.loc[ok, PRICE].fillna(0)), -5, 5),
                      np.clip(sc.transform(df.loc[te, PRICE].fillna(0)), -5, 5)))
        if "text" in feats:
            X.append((emb[ok], emb[te]))
        Xtr, Xte = np.hstack([x[0] for x in X]), np.hstack([x[1] for x in X])
        y = df.loc[ok, target].values
        lo, hi = np.nanquantile(y, [0.01, 0.99])
        out[te] = Ridge(alpha=30.0).fit(Xtr, np.clip(y, lo, hi)).predict(Xte)
    return out


def main():
    df = pd.read_parquet(DATA / "events.parquet")
    emb = np.load(DATA / "emb.npy")
    bars = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"])
    bars["next_oc"] = bars.groupby("symbol").apply(
        lambda g: (g.close / g.open - 1).shift(-1)).reset_index(level=0, drop=True)
    df = df.merge(bars[["symbol", "date", "next_oc"]], on=["symbol", "date"], how="left")
    df["abs_oc"] = df.oc.abs()
    df["gap_z"] = df.gap / df.vol20
    res = {}
    test = df.session >= "2026-06-29"  # same test window as evaluate.py (first month with 40+ training sessions)

    # 1. magnitude
    for feats in (("price",), ("text",), ("price", "text")):
        p = walk_forward(df, emb, "abs_oc", feats)
        d = df.assign(p=p)[test & p.notna()]
        res[f"magnitude_{'+'.join(feats)}"] = daily_ic(d, "p", "abs_oc")
    res["magnitude_naive_vol20"] = daily_ic(df[test], "vol20", "abs_oc")

    # 2. gap follow-through among news stocks
    d = df[test]
    res["gap_vs_open_to_close"] = daily_ic(d, "gap_z", "y")
    for lo_, hi_ in ((-99, -2), (-2, -0.5), (-0.5, 0.5), (0.5, 2), (2, 99)):
        s = d[(d.gap_z > lo_) & (d.gap_z <= hi_)]
        res[f"gap_z_bucket_{lo_}_{hi_}"] = {"n": int(len(s)), "mean_y_bps": round(s.y.mean() * 1e4, 1),
                                            "t": round(s.y.mean() / s.y.std() * np.sqrt(len(s)), 2)}
    # text predicting whether a gap continues: sign(gap) * y
    df["cont"] = np.sign(df.gap) * df.y
    p = walk_forward(df, emb, "cont", ("price", "text"))
    d = df.assign(p=p)[test & p.notna()]
    res["text_predicts_gap_continuation"] = daily_ic(d, "p", "cont")

    # 3. next-day drift
    p = walk_forward(df, emb, "next_oc", ("price", "text"))
    d = df.assign(p=p)[test & p.notna() & df.next_oc.notna()]
    res["next_day_open_to_close"] = daily_ic(d, "p", "next_oc")

    (HERE / "diagnostics.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)


if __name__ == "__main__":
    main()
