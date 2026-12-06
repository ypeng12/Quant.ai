#!/usr/bin/env python3
"""Walk-forward test: does our own reading of overnight news predict the day's move?

Each test month is predicted by models fit only on earlier sessions (with a
one-session gap). Strategy per session: buy the top-K predicted names at the
open (MOO), short the bottom-K, close all at the close (MOC), equal dollars,
$50,000 gross per side, 5 bp cost per side per trade.

Feature sets
  price  : prior returns/volatility/liquidity/news counts (09:25-known)
  text   : 384-d semantic vector of the news
  both   : price + text
"""
import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
PRICE = ["ret1", "ret5", "ret20", "vol20", "log_adv", "vol_ratio1", "ret1_z", "n_items", "n_sources",
         "news_surprise", "spy_ret1"]
K, SIDE_USD, COST = 10, 25_000.0, 0.0005
MIN_TRAIN_SESSIONS = 40


def winsor(y, q=0.01):
    lo, hi = np.nanquantile(y, [q, 1 - q])
    return np.clip(y, lo, hi)


def fit_predict(kind, tr, te, emb_tr, emb_te):
    ytr = winsor(tr.y.values)
    preds = {}
    Xp_tr = tr[PRICE].fillna(0).values
    Xp_te = te[PRICE].fillna(0).values
    sc = StandardScaler().fit(Xp_tr)
    Xp_tr, Xp_te = np.clip(sc.transform(Xp_tr), -5, 5), np.clip(sc.transform(Xp_te), -5, 5)
    if kind in ("text", "both"):
        pca = PCA(32, random_state=0).fit(emb_tr)
        Z_tr, Z_te = pca.transform(emb_tr), pca.transform(emb_te)
    if kind == "price":
        A_tr, A_te, R_tr, R_te = Xp_tr, Xp_te, Xp_tr, Xp_te
    elif kind == "text":
        A_tr, A_te, R_tr, R_te = Z_tr, Z_te, emb_tr, emb_te
    else:
        A_tr, A_te = np.hstack([Xp_tr, Z_tr]), np.hstack([Xp_te, Z_te])
        R_tr, R_te = np.hstack([Xp_tr, emb_tr]), np.hstack([Xp_te, emb_te])
    # Scale-free target for the ridge so volatile names do not dominate.
    vtr = tr.vol20.values
    ridge = Ridge(alpha=30.0).fit(R_tr, ytr / vtr)
    preds["ridge"] = ridge.predict(R_te) * te.vol20.values
    gbm = lgb.LGBMRegressor(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=200,
                            subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0,
                            verbose=-1, random_state=0)
    gbm.fit(A_tr, ytr)
    preds["gbm"] = gbm.predict(A_te)
    return preds


def backtest(te, score):
    rows = []
    for s, d in te.assign(score=score).groupby("session"):
        if len(d) < 2 * K:
            continue
        d = d.sort_values("score")
        longs, shorts = d.tail(K), d.head(K)
        # Raw open-to-close returns are what the trades earn; the SPY leg nets out roughly.
        long_r = longs.oc.mean() - 2 * COST
        short_r = -shorts.oc.mean() - 2 * COST
        rows.append({"session": s, "long": long_r * SIDE_USD, "short": short_r * SIDE_USD,
                     "pnl": (long_r + short_r) * SIDE_USD,
                     "ic": d[["score", "y"]].corr("spearman").iloc[0, 1]})
    return pd.DataFrame(rows)


def stats(bt, col="pnl"):
    x = bt[col]
    eq = x.cumsum()
    return {"days": int(len(x)), "per_day": round(x.mean(), 1), "total": round(x.sum(), 0),
            "sharpe": round(x.mean() / x.std() * np.sqrt(252), 2) if x.std() > 0 else None,
            "t_stat": round(x.mean() / x.std() * np.sqrt(len(x)), 2) if x.std() > 0 else None,
            "win_rate": round((x > 0).mean(), 3), "max_dd": round((eq.cummax() - eq).max(), 0),
            "mean_ic": round(bt.ic.mean(), 4)}


def main(events="events.parquet", emb_name="emb.npy", tag="alpaca"):
    df = pd.read_parquet(DATA / events)
    emb = np.load(DATA / emb_name)
    assert len(emb) == len(df)
    sessions = sorted(df.session.unique())
    months = sorted({s[:7] for s in sessions})
    out = {k: [] for k in ("price", "text", "both")}
    preds_all = []
    for m in months:
        test_s = [s for s in sessions if s[:7] == m]
        train_s = [s for s in sessions if s < test_s[0]][:-1]  # one-session gap
        if len(train_s) < MIN_TRAIN_SESSIONS:
            continue
        tr_mask, te_mask = df.session.isin(train_s).values, df.session.isin(test_s).values
        tr, te = df[tr_mask], df[te_mask]
        print(m, "train", len(tr), "test", len(te), flush=True)
        rec = te[["session", "symbol", "y", "oc"]].copy()
        for kind in out:
            p = fit_predict(kind, tr, te, emb[tr_mask], emb[te_mask])
            for name, v in p.items():
                rec[f"{kind}_{name}"] = v
        preds_all.append(rec)
    P = pd.concat(preds_all, ignore_index=True)
    P.to_parquet(DATA / f"walkforward_preds_{tag}.parquet", index=False)
    results = {}
    for col in [c for c in P.columns if "_" in c and c.split("_")[0] in out]:
        bt = backtest(P, P[col].values)
        results[col] = {"long_short": stats(bt), "long_only": stats(bt.assign(pnl=bt.long)),
                        "monthly_pnl": bt.groupby(bt.session.str[:7]).pnl.sum().round(0).to_dict()}
        bt.to_csv(DATA / f"bt_{tag}_{col}.csv", index=False)
    (HERE / f"results_{tag}.json").write_text(json.dumps(results, indent=1))
    for k, v in results.items():
        print(k, v["long_short"], "| long-only", v["long_only"]["per_day"])


def cross_era():
    """Fit on all FNSPID years (2016-2023), test once on 2026 Alpaca headlines."""
    tr = pd.read_parquet(DATA / "fnspid_events.parquet")
    te = pd.read_parquet(DATA / "events_headline.parquet")
    etr, ete = np.load(DATA / "emb_fnspid.npy"), np.load(DATA / "emb_headline.npy")
    rec = te[["session", "symbol", "y", "oc"]].copy()
    for kind in ("price", "text", "both"):
        for name, v in fit_predict(kind, tr, te, etr, ete).items():
            rec[f"{kind}_{name}"] = v
    results = {}
    for col in [c for c in rec.columns if c.split("_")[0] in ("price", "text", "both")]:
        bt = backtest(rec, rec[col].values)
        results[col] = {"long_short": stats(bt), "long_only": stats(bt.assign(pnl=bt.long)),
                        "monthly_pnl": bt.groupby(bt.session.str[:7]).pnl.sum().round(0).to_dict()}
        bt.to_csv(DATA / f"bt_cross_{col}.csv", index=False)
    (HERE / "results_cross_era.json").write_text(json.dumps(results, indent=1))
    for k, v in results.items():
        print(k, v["long_short"], "| long-only", v["long_only"]["per_day"])


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "alpaca"
    if arg == "fnspid":
        main("fnspid_events.parquet", "emb_fnspid.npy", "fnspid")
    elif arg == "cross":
        cross_era()
    else:
        main()
