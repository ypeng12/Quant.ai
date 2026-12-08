#!/usr/bin/env python3
"""Fit the in-play (abnormal move size) model on all labeled events and export it for the
live runner as plain JSON: scaler + ridge coefficients over 10 price features and the
384-d all-MiniLM-L6-v2 embedding. news_surprise is left out (needs 20 sessions of news
history live; walk-forward IC 0.158 vs 0.161 with it, top-80 lists 95% identical).
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
from diagnose import DATA

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "backend" / "models" / "inplay_v1.json"
PRICE = ["ret1", "ret5", "ret20", "vol20", "log_adv", "vol_ratio1", "ret1_z", "n_items", "n_sources", "spy_ret1"]

def main():
    df = pd.read_parquet(DATA / "events.parquet")
    E = np.load(DATA / "emb.npy")
    y = (df.oc.abs() / df.vol20).values
    ok = np.isfinite(y)
    df, E, y = df[ok].reset_index(drop=True), E[ok], y[ok]
    lo, hi = np.quantile(y, [0.01, 0.99])
    sc = StandardScaler().fit(df[PRICE].fillna(0))
    X = np.hstack([np.clip(sc.transform(df[PRICE].fillna(0)), -5, 5), E])
    m = Ridge(alpha=30.0).fit(X, np.clip(y, lo, hi))
    OUT.write_text(json.dumps({
        "kind": "inplay_ridge_v1", "trained_sessions": [df.session.min(), df.session.max()],
        "n_events": int(len(df)), "price_features": PRICE, "encoder": "sentence-transformers/all-MiniLM-L6-v2",
        "scaler_mean": sc.mean_.round(8).tolist(), "scaler_scale": sc.scale_.round(8).tolist(),
        "coef": m.coef_.round(8).tolist(), "intercept": float(m.intercept_),
        "min_price": 5.0, "min_adv": 20e6, "validation": "walk-forward Jul-Dec 2026 daily Spearman IC 0.158 (t=17)"}))
    print("wrote", OUT, OUT.stat().st_size)

if __name__ == "__main__":
    main()
