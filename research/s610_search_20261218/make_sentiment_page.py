#!/usr/bin/env python3
"""Build the public Financial Sentiment page: data, labels, model, what was tried, findings, and what news and sentiment
add to the strategy under the same capital rules.

Inputs: news_reversal_strategy.html (make_dashboard.py), financial_sentiment_summary.json (sentiment_summary.py),
ablation.parquet (ablation.py). Output: backend/data/charts/financial_sentiment.html (aggregates only)."""
import json
import re
from pathlib import Path

import pandas as pd

here = Path(__file__).resolve().parent
src = (here / "make_dashboard.py").read_text().split("data = {}")[0]
exec(compile(src, str(here / "make_dashboard.py"), "exec"))             # simulate(), days, C, O, Q
CH = ROOT / "backend/data/charts"
html = (CH / "news_reversal_strategy.html").read_text()
base, _ = json.JSONDecoder().raw_decode(html[re.search(r"const D=(?=\{)", html).end():])

# Mean daily rank correlation and t-statistic: Table 2 of the course paper (July 1 to December 4, 2026).
MODELS = [
    {"name": "Price-label model", "react": [0.0715, 8.61], "after": [-0.0014, -0.21]},
    {"name": "FinBERT", "react": [0.0560, 9.02], "after": [-0.0005, -0.09]},
    {"name": "Word list", "react": [0.0455, 8.44], "after": [-0.0019, -0.42]},
]
ab = pd.read_parquet(Q / "s610_search/ablation.parquet")
UNTUNED = ("2026-06", "2026-10", "2026-11", "2026-12")
steps = []
for case, label in (("no_610_no_news", "Price rules only"), ("no_hype_cut", "+ news this morning"), ("full", "+ accumulated sentiment")):
    s = simulate(ab[ab.case == case])
    g = 1.0
    for m in UNTUNED:
        g *= 1 + s["monthly"][m] / 100
    steps.append({"label": label, **{k: s["kpi"][k] for k in ("total_pct", "max_dd_pct", "trades", "win_pct", "avg_pct")},
                  "untuned_pct": round((g - 1) * 100), "equity": [round(x) for x in s["curve"]["equity"]]})
assert steps[-1]["total_pct"] == base["best"]["kpi"]["total_pct"]

T = pd.DataFrame(base["best"]["trades"])
by = T.groupby("symbol").pnl.sum().sort_values()
data = {"models": MODELS, "evidence": json.loads((CH / "financial_sentiment_summary.json").read_text()), "steps": steps, "dates": base["dates"],
        "trades": T[["symbol", "entry_date", "exit_date", "ret", "pnl"]].to_dict("records"),
        "by_symbol": [[k, round(float(v))] for k, v in pd.concat([by.head(6), by.tail(6)]).items()], "walk": base["walkforward"]}
style = re.search(r"<style>.*?</style>", (here / "dashboard_template.html").read_text(), re.S).group(0)
out = CH / "financial_sentiment.html"
out.write_text((here / "sentiment_template.html").read_text().replace("<!--STYLE-->", style).replace("/*__DATA__*/null", json.dumps(data, separators=(",", ":"))))
print(out, f"{out.stat().st_size / 1e3:.0f} kB")
print([{k: v for k, v in s.items() if k != "equity"} for s in steps])
