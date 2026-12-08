#!/usr/bin/env python3
"""Spec part 2: start from big moves, look back for news that explains them.

Universe: stock-days with price >= $5 and 20d dollar volume >= $20M, 2026-05-01..2026-12-04.
Big move: |close-to-close return - SPY| >= 3 x 20d vol. Candidate news: items tagged with the
stock published from the previous close up to 09:25 (the window we collected).
Outputs: share of big moves with any candidate news ("explained" upper bound), the same share on
ordinary days (base rate -> how often an explanation would be found by chance), and whether the
price-trained text model's direction agrees with the move (explanation quality, vs FinBERT).
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from diagnose import DATA

HERE = Path(__file__).resolve().parent

def main():
    b = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"])
    g = b.groupby("symbol")
    b["prev_close"] = g.close.shift(1)
    b["r"] = b.close / b.prev_close - 1
    b["gap"] = b.open / b.prev_close - 1
    spy = b[b.symbol == "SPY"].set_index("date")
    b["abn"] = b.r - b.date.map(spy.r)
    b["vol20"] = g.r.transform(lambda x: x.shift(1).rolling(20, min_periods=15).std())
    b["adv20"] = g.apply(lambda x: (x.close * x.volume).shift(1).rolling(20).mean()).reset_index(level=0, drop=True)
    u = b[(b.date >= "2026-05-01") & (b.prev_close >= 5) & (b.adv20 >= 20e6) & b.vol20.notna()].copy()
    u["z"] = u.abn / u.vol20
    ev = pd.read_parquet(DATA / "events.parquet", columns=["symbol", "session", "n_items"])
    preds = pd.read_parquet(DATA / "price_label_preds.parquet")
    u = u.merge(ev.rename(columns={"session": "date"}), on=["symbol", "date"], how="left")
    u = u.merge(preds.rename(columns={"session": "date"})[["symbol", "date", "pred_gap"] + (["finbert"] if "finbert" in preds else [])],
                on=["symbol", "date"], how="left")
    u["has_news"] = u.n_items.notna()
    big = u[u.z.abs() >= 3]
    calm = u[u.z.abs() < 1]
    res = {"stock_days": int(len(u)), "big_moves": int(len(big)), "big_up": int((big.z > 0).sum()),
           "share_big_with_news": round(big.has_news.mean(), 3),
           "share_calm_days_with_news(base rate)": round(calm.has_news.mean(), 3),
           "share_all_days_with_news": round(u.has_news.mean(), 3)}
    res["share_big_moves_unexplained"] = round(1 - res["share_big_with_news"], 3)
    # news present on big-move days beyond chance -> lift
    res["lift"] = round(res["share_big_with_news"] / res["share_calm_days_with_news(base rate)"], 2)
    # where the move happened: at the open (gap) vs during the session
    big = big.assign(gap_share=(big.gap / big.r).clip(-1, 2))
    res["big_moves_mostly_at_open(gap>=50%)"] = {
        "with_news": round((big[big.has_news].gap_share >= 0.5).mean(), 3),
        "without_news": round((big[~big.has_news].gap_share >= 0.5).mean(), 3)}
    # direction agreement among big moves with news and a model score
    s = big.dropna(subset=["pred_gap"])
    res["text_model_direction_agrees"] = {"n": int(len(s)), "rate": round((np.sign(s.pred_gap - s.groupby('date').pred_gap.transform('median')) == np.sign(s.z)).mean(), 3)}
    if "finbert" in s:
        res["finbert_direction_agrees"] = {"n": int(len(s)), "rate": round((np.sign(s.finbert) == np.sign(s.z)).mean(), 3)}
    # monthly table
    res["by_month"] = {m: {"big": int(len(x)), "with_news": round(x.has_news.mean(), 3)} for m, x in big.groupby(big.date.str[:7])}
    big[["symbol", "date", "abn", "z", "gap", "has_news", "n_items"]].to_csv(DATA / "big_moves.csv", index=False)
    (HERE / "attribution_results.json").write_text(json.dumps(res, indent=1))
    for k, v in res.items():
        print(k, v)

if __name__ == "__main__":
    main()
