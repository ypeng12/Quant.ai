#!/usr/bin/env python3
"""Overnight headlines of the replayed trades' stocks, for the Trade Replay page.
Only what was public before 09:25 ET of each session, at most three headlines, newest first, with source and time.
Also the sessions on which the market reacted to an earnings release (SEC 8-K item 2.02).
Output: backend/data/charts/strategy_news.json
{"news": {symbol: {session: [[time ET, headline, source], ...]}}, "earnings": {symbol: [session, ...]}}"""
import html
import json
from pathlib import Path
import numpy as np
import pandas as pd

charts = Path(__file__).resolve().parents[2] / "backend/data/charts"
trades = json.loads((charts / "strategy_trades.json").read_text())["trades"]
want = {(t["symbol"], b[0]) for t in trades for b in t["bars"]}
n = pd.read_parquet(Path.home() / "QuantLocal/news_alpha_data/news_all.parquet", columns=["session", "created_at", "headline", "symbols", "source"])
n["symbol"] = n.symbols.str.split(",")
n = n[n.symbol.map(len) <= 2].explode("symbol")
n = n[pd.MultiIndex.from_frame(n[["symbol", "session"]]).isin(want)]
n = n.sort_values("created_at", ascending=False).drop_duplicates(["symbol", "session", "headline"])
et = pd.to_datetime(n.created_at, utc=True).dt.tz_convert("America/New_York")
n["at"] = et.dt.strftime("%Y-%m-%d %H:%M")
out = {}
for (s, d), g in n.groupby(["symbol", "session"]):
    out.setdefault(s, {})[d] = [[a, html.unescape(h).strip()[:180], src] for a, h, src in g.head(3)[["at", "headline", "source"]].values]
missing = [(t["symbol"], t["entry_date"]) for t in trades if t["entry_date"] not in out.get(t["symbol"], {})]
assert not missing, missing          # every trade needs news on its entry morning
f = pd.read_parquet(Path.home() / "QuantLocal/earn_history/earn_8k202.parquet")
at = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
day = at.dt.strftime("%Y-%m-%d").values
late = ((at.dt.hour * 60 + at.dt.minute) >= 570).values             # accepted at or after 09:30: the next session reacts
sessions = np.array(sorted({b[0] for t in trades for b in t["bars"]}))
k = np.where(late, np.searchsorted(sessions, day, side="right"), np.searchsorted(sessions, day))
earnings = {}
for s, i in zip(f.symbol, k):
    if i < len(sessions) and (s, sessions[i]) in want:
        earnings.setdefault(s, set()).add(str(sessions[i]))
out = {"news": out, "earnings": {s: sorted(v) for s, v in earnings.items()}}
p = charts / "strategy_news.json"
p.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
print(p, f"{p.stat().st_size / 1e3:.0f} kB", sum(len(v) for v in out["news"].values()), "stock mornings,", sum(map(len, earnings.values())), "earnings days")
