#!/usr/bin/env python3
"""MSML610 project core: sentiment trained on price-response labels.

Events: news published between the previous close and 09:25 ET, one row per (stock, session).
Two price-response labels:
  L_gap  = open/prev_close - 1 minus SPY's  (the market's immediate reaction to the news)
  L_oc   = close/open - 1   minus SPY's     (what happens after the reaction; tradable at the open)
Model: ridge on MiniLM text embeddings, monthly walk-forward (train only on earlier sessions).
Questions:
  Q1 Does text learn real sentiment?  IC(pred_gap, L_gap) on unseen months.
  Q2 Is it already priced in?         IC(pred_gap, L_oc) and IC(pred_oc, L_oc).
  Q3 Underreaction (our own idea):    U = z(pred_gap) - z(L_gap). News says more than the open
     priced -> does the stock keep going open->close?  Known at 09:30, traded at the open.
  Q4 Baselines: FinBERT (pos - neg) and momentum (ret1, ret5) on the same tests.
"""
import json
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from diagnose import DATA, daily_ic, walk_forward

HERE = Path(__file__).resolve().parent
TEST = "2026-06-29"


def zs(x):
    return (x - x.mean()) / (x.std() + 1e-12)


def main():
    df = pd.read_parquet(DATA / "events.parquet")
    emb = np.load(DATA / "emb.npy")
    bars = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"])
    bars["prev_close"] = bars.groupby("symbol").close.shift(1)
    spy = bars[bars.symbol == "SPY"].set_index("date")
    df["spy_gap"] = df.date.map(spy.open / spy.prev_close - 1)
    df["L_gap"] = df.gap - df.spy_gap
    df["L_oc"] = df.y
    df["gap_z"] = df.gap / df.vol20
    df["pred_gap"] = walk_forward(df, emb, "L_gap", ("text",))
    df["pred_oc"] = walk_forward(df, emb, "L_oc", ("text",))
    fb = DATA / "finbert.npy"
    if fb.exists():
        f = np.load(fb)
        df["finbert"] = f[:, 0] - f[:, 1]
    t = df[(df.session >= TEST) & df.pred_gap.notna()].copy()
    t["U"] = t.groupby("session").pred_gap.transform(zs) - t.groupby("session").L_gap.transform(zs)
    res = {"events_test": int(len(t)), "sessions_test": int(t.session.nunique())}
    res["Q1_text_predicts_reaction(gap)"] = daily_ic(t, "pred_gap", "L_gap")
    res["Q2_pred_gap_vs_later_oc"] = daily_ic(t, "pred_gap", "L_oc")
    res["Q2_pred_oc_vs_oc(direct price-label)"] = daily_ic(t, "pred_oc", "L_oc")
    res["Q3_underreaction_U_vs_oc"] = daily_ic(t, "U", "L_oc")
    res["gap_alone_vs_oc"] = daily_ic(t, "gap_z", "L_oc")
    for k in ("ret1", "ret5"):
        res[f"Q4_momentum_{k}_vs_oc"] = daily_ic(t, k, "L_oc")
    if "finbert" in t:
        res["Q4_finbert_vs_gap"] = daily_ic(t, "finbert", "L_gap")
        res["Q4_finbert_vs_oc"] = daily_ic(t, "finbert", "L_oc")
        t["U_fb"] = t.groupby("session").finbert.transform(zs) - t.groupby("session").L_gap.transform(zs)
        res["Q4_finbert_underreaction_vs_oc"] = daily_ic(t, "U_fb", "L_oc")
    # Q3 as a portfolio: each day long top-decile U, short bottom-decile U, open->close, equal weight
    def ls(col):
        rows = []
        for d, g in t.dropna(subset=[col]).groupby("session"):
            if len(g) < 30:
                continue
            q = g[col].rank(pct=True)
            rows.append((d, g.L_oc[q >= 0.9].mean() - g.L_oc[q <= 0.1].mean(), g.L_oc[q >= 0.9].mean()))
        r = pd.DataFrame(rows, columns=["d", "ls", "long"]).set_index("d")
        out = {}
        for c in ("ls", "long"):
            x = r[c]
            out[c] = {"mean_bp": round(x.mean() * 1e4, 1), "t": round(x.mean() / x.std() * np.sqrt(len(x)), 2),
                      "hit": round((x > 0).mean(), 3), "days": len(x),
                      "Oct-Dec_mean_bp": round(x[x.index >= "2026-10-01"].mean() * 1e4, 1)}
        return out, r
    res["Q3_portfolio_U_decile"], r = ls("U")
    res["pred_oc_portfolio_decile"], _ = ls("pred_oc")
    r.to_csv(DATA / "underreaction_daily.csv")
    t[["symbol", "session", "pred_gap", "pred_oc", "U", "L_gap", "L_oc", "gap_z"] + (["finbert"] if "finbert" in t else [])] \
        .to_parquet(DATA / "price_label_preds.parquet", index=False)
    (HERE / "price_label_results.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)


if __name__ == "__main__":
    main()
