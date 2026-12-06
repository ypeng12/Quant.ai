#!/usr/bin/env python3
"""Daily "in-play" forecast: which news stocks will move abnormally today?

Validated out of sample (Jul-Dec 2026, 110 sessions): mean daily Spearman IC
0.16 (t=17) for abnormal move size |open-to-close| / 20-day volatility. The
model says nothing about direction.

    predict  [--date YYYY-MM-DD]   run after 09:25 ET: writes data/inplay/<date>.json
    score    [--date YYYY-MM-DD]   run after the close: scorecard + training data
    backfill                       scorecard for Jul 1 - Dec 4 from walk-forward predictions

Public output contains symbols and scores only: Benzinga headlines (via Alpaca)
are not ours to redistribute.
"""
import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT = DATA / "inplay"
sys.path.insert(0, str(HERE))
from build_events import PRICE_FEATURES, make_events  # noqa: E402
from fetch import Client, fetch_window  # noqa: E402

NY = ZoneInfo("America/New_York")
TOP = 20


def calendar(client, end):
    cal = client.get("https://paper-api.alpaca.markets/v2/calendar",
                     {"start": (end - timedelta(days=90)).isoformat(), "end": end.isoformat()})
    return [date.fromisoformat(d["date"]) for d in cal]


def daily_bars(client, symbols, start, end):
    rows = []
    for i in range(0, len(symbols), 100):
        params = {"symbols": ",".join(symbols[i:i + 100]), "timeframe": "1Day", "start": start, "end": end,
                  "adjustment": "all", "feed": "sip", "limit": 10000}
        token = None
        while True:
            if token:
                params["page_token"] = token
            data = client.get("https://data.alpaca.markets/v2/stocks/bars", params)
            for sym, bs in (data.get("bars") or {}).items():
                rows += [(sym, b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bs]
            token = data.get("next_page_token")
            if not token:
                break
    return pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"])


def embed(texts):
    """Same encoder as the research (all-MiniLM-L6-v2), run in the news-alpha venv."""
    import subprocess
    import tempfile
    py = Path.home() / ".venvs/news-alpha/bin/python"
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "t.json", Path(tmp) / "e.npy"
        src.write_text(json.dumps(list(texts)))
        code = ("import json,sys,numpy as np;from sentence_transformers import SentenceTransformer as S;"
                "m=S('sentence-transformers/all-MiniLM-L6-v2',device='cpu');m.max_seq_length=160;"
                f"t=json.load(open(r'{src}'));np.save(r'{dst}',m.encode(t,batch_size=64,normalize_embeddings=True).astype('float32'))")
        subprocess.run([str(py), "-c", code], check=True, capture_output=True)
        return np.load(dst)


def training_set(before):
    """All labeled events before `before`: research archive + daily scored archives."""
    ev = [pd.read_parquet(DATA / "events.parquet")]
    emb = [np.load(DATA / "emb.npy")]
    for f in sorted((OUT / "labeled").glob("*.parquet")) if (OUT / "labeled").exists() else []:
        ev.append(pd.read_parquet(f))
        emb.append(np.load(f.with_suffix(".npy")))
    df = pd.concat(ev, ignore_index=True)
    E = np.vstack(emb)
    keep = (df.session < before).values & df.y.notna().values
    df, E = df[keep].reset_index(drop=True), E[keep]
    dup = df.duplicated(["symbol", "session"], keep="last").values
    return df[~dup].reset_index(drop=True), E[~dup]


def fit(df, E):
    y = (df.oc.abs() / df.vol20).values
    lo, hi = np.nanquantile(y, [0.01, 0.99])
    sc = StandardScaler().fit(df[PRICE_FEATURES].fillna(0))
    X = np.hstack([np.clip(sc.transform(df[PRICE_FEATURES].fillna(0)), -5, 5), E])
    return sc, Ridge(alpha=30.0).fit(X, np.clip(y, lo, hi))


def predict(day):
    client = Client()
    days = calendar(client, day)
    if days[-1] != day:
        raise SystemExit(f"{day} is not a trading session")
    prev = days[-2]
    now = datetime.now(NY)
    if day == now.date() and now.time() < datetime.strptime("09:25", "%H:%M").time():
        raise SystemExit("Run after 09:25 ET so the overnight news window is complete")
    news_today = pd.DataFrame(fetch_window(client, prev, day))
    (DATA / "news_parts").mkdir(parents=True, exist_ok=True)
    news_today.to_parquet(DATA / "news_parts" / f"{day}.parquet", index=False)
    # News history for the attention feature (last ~30 sessions).
    hist = [pd.read_parquet(f) for f in sorted((DATA / "news_parts").glob("*.parquet"))[-31:]]
    news = pd.concat(hist, ignore_index=True).drop_duplicates(["session", "id"])
    syms = sorted({s for x in news_today.symbols for s in x.split(",") if s.isalpha() and len(s) <= 5} | {"SPY"})
    bars = daily_bars(client, syms, (day - timedelta(days=60)).isoformat(), prev.isoformat())
    placeholder = pd.DataFrame({"symbol": syms, "date": day.isoformat()})
    bars = pd.concat([bars, placeholder], ignore_index=True)
    ev = make_events(news, bars, require_label=False)
    ev = ev[ev.session == day.isoformat()].reset_index(drop=True)
    E = embed(ev.text)
    tr, Etr = training_set(day.isoformat())
    sc, model = fit(tr, Etr)
    X = np.hstack([np.clip(sc.transform(ev[PRICE_FEATURES].fillna(0)), -5, 5), E])
    ev["score"] = model.predict(X)
    ev["rank"] = ev.score.rank(ascending=False).astype(int)
    ev["percentile"] = (1 - (ev["rank"] - 1) / len(ev)).round(4)
    OUT.mkdir(parents=True, exist_ok=True)
    ev.to_parquet(OUT / f"{day}_full.parquet", index=False)
    np.save(OUT / f"{day}_emb.npy", E)
    top = ev.nsmallest(TOP, "rank")
    public = {"session": day.isoformat(), "generated_at": now.isoformat(timespec="seconds"),
              "model": "ridge(price features + all-MiniLM-L6-v2 news embedding) -> |open-to-close| / vol20",
              "trained_on_sessions": int(tr.session.nunique()), "universe_size": int(len(ev)),
              "top": [{"rank": int(r.rank), "symbol": r.symbol, "score": round(float(r.score), 3),
                       "prior_20d_vol_pct": round(float(r.vol20) * 100, 2), "news_items": int(r.n_items)}
                      for r in top.itertuples()]}
    (OUT / f"{day}.json").write_text(json.dumps(public, indent=1))
    print(json.dumps(public, indent=1))


def score_rows(session, ev, realized):
    """ev: session's scored events with 'score' and 'vol20'; realized: |oc| per symbol."""
    d = ev.merge(realized, on="symbol", how="inner")
    d["abn"] = d.abs_oc / d.vol20
    top = d.nlargest(TOP, "score")
    return {"session": session, "universe": int(len(d)),
            "top_abs_move_pct": round(top.abs_oc.mean() * 100, 3), "all_abs_move_pct": round(d.abs_oc.mean() * 100, 3),
            "top_abnormal": round(top.abn.mean(), 3), "all_abnormal": round(d.abn.mean(), 3),
            "ic": round(d[["score", "abn"]].corr("spearman").iloc[0, 1], 4),
            "hit_rate_top_vs_median": round((top.abn > d.abn.median()).mean(), 3)}


def append_scorecard(row):
    path = OUT / "scorecard.csv"
    sc = pd.read_csv(path) if path.exists() else pd.DataFrame()
    sc = pd.concat([sc[sc.session != row["session"]] if len(sc) else sc, pd.DataFrame([row])], ignore_index=True)
    sc.sort_values("session").to_csv(path, index=False)
    return sc


def score(day):
    client = Client()
    ev = pd.read_parquet(OUT / f"{day}_full.parquet")
    bars = daily_bars(client, sorted(set(ev.symbol) | {"SPY"}), day.isoformat(), day.isoformat())
    if bars.empty:
        raise SystemExit("No bars for that session yet")
    bars["oc"] = bars.close / bars.open - 1
    realized = bars.assign(abs_oc=bars.oc.abs())[["symbol", "abs_oc"]]
    row = score_rows(day.isoformat(), ev, realized)
    sc = append_scorecard(row)
    # Label the day's events and add them to the training archive.
    spy_oc = float(bars.loc[bars.symbol == "SPY", "oc"].iloc[0])
    lab = ev.drop(columns=["oc", "y"], errors="ignore").merge(bars[["symbol", "oc"]], on="symbol", how="inner")
    lab["y"] = lab.oc - spy_oc
    E = np.load(OUT / f"{day}_emb.npy")[ev.symbol.isin(lab.symbol).values]
    (OUT / "labeled").mkdir(exist_ok=True)
    lab.to_parquet(OUT / "labeled" / f"{day}.parquet", index=False)
    np.save(OUT / "labeled" / f"{day}.npy", E)
    print(row)
    print("cumulative:", summary(sc))


def summary(sc):
    return {"sessions": int(len(sc)), "mean_ic": round(sc.ic.mean(), 4),
            "ic_t_stat": round(sc.ic.mean() / sc.ic.std() * np.sqrt(len(sc)), 2),
            "top20_abs_move_pct": round(sc.top_abs_move_pct.mean(), 3),
            "all_abs_move_pct": round(sc.all_abs_move_pct.mean(), 3),
            "top20_abnormal": round(sc.top_abnormal.mean(), 3), "all_abnormal": round(sc.all_abnormal.mean(), 3),
            "days_top20_beat_universe": round((sc.top_abnormal > sc.all_abnormal).mean(), 3)}


def backfill():
    s = pd.read_parquet(DATA / "orb_scores.parquet")  # walk-forward price+text predictions, Jul 1 - Dec 4
    ev = pd.read_parquet(DATA / "events.parquet", columns=["symbol", "session", "oc", "vol20"])
    d = s[["symbol", "session", "s_both"]].merge(ev, on=["symbol", "session"]).rename(columns={"s_both": "score"})
    OUT.mkdir(parents=True, exist_ok=True)
    for sess, g in d.groupby("session"):
        row = score_rows(sess, g[["symbol", "score", "vol20"]], g.assign(abs_oc=g.oc.abs())[["symbol", "abs_oc"]])
        row["source"] = "walk-forward backfill"
        sc = append_scorecard(row)
    print("backfill:", summary(sc))
    (OUT / "scorecard_summary.json").write_text(json.dumps(summary(sc), indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["predict", "score", "backfill"])
    ap.add_argument("--date", default=datetime.now(NY).date().isoformat())
    a = ap.parse_args()
    if a.cmd == "backfill":
        backfill()
    else:
        {"predict": predict, "score": score}[a.cmd](date.fromisoformat(a.date))
