#!/usr/bin/env python3
"""Daily candles around every simulated trade of the News Reversal Strategy, for the Trade Replay page.
Reads the trades from news_reversal_strategy.html (run make_dashboard.py first), so both pages show the same trades.
Output: backend/data/charts/strategy_trades.json"""
import json
import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CH = ROOT / "backend/data/charts"
html = (CH / "news_reversal_strategy.html").read_text()
data, _ = json.JSONDecoder().raw_decode(html[re.search(r"const D=(?=\{)", html).end():])
bars = pd.read_parquet(Path.home() / "QuantLocal/long_daily/daily.parquet", columns=["date", "symbol", "open", "high", "low", "close"])
bars["date"] = pd.to_datetime(bars.date).dt.strftime("%Y-%m-%d")
trades = data["best"]["trades"]
by = {s: g.sort_values("date").reset_index(drop=True) for s, g in bars[bars.symbol.isin({t["symbol"] for t in trades})].groupby("symbol")}
led = pd.read_parquet(Path.home() / "QuantLocal/s610_search/replay_ledger.parquet")
led = led[led.rule == "S10R"].set_index(["symbol", "entry_date"])        # what the rule saw before the open
out = []
for t in trades:
    g = by[t["symbol"]]
    i, j = g.index[g.date == t["entry_date"]][0], g.index[g.date == t["exit_date"]][0]
    w = g.iloc[max(0, i - 40):j + 6]
    r = led.loc[(t["symbol"], t["entry_date"])]
    why = {"run3": round(float(r.run3_rel) * 100, 1), "rank": round(float(r.hype_rank) * 100), "below_high": round(-float(r.dist_hi60) * 100, 1)}
    out.append({**t, "why": why, "bars": [[r.date, *(round(float(v), 2) for v in (r.open, r.high, r.low, r.close))] for r in w.itertuples()]})
p = CH / "strategy_trades.json"
p.write_text(json.dumps({"from": data["dates"][0], "to": data["dates"][-1], "trades": out}, separators=(",", ":")))
print(p, f"{p.stat().st_size / 1e3:.0f} kB", len(out))
