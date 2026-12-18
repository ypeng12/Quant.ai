#!/usr/bin/env python3
"""Regular-session 1-minute bars of every candidate short day (same set as fetch_options) -> minutes_cand.parquet.
One request per session covers all that day's candidate symbols."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "news_alpha_20261206"))
from fetch import Client  # noqa: E402

Q = Path.home() / "QuantLocal/s610_search"
c = Client(per_minute=190)
P = pd.read_parquet(Q / "panel_short_slim.parquet", columns=["date", "symbol", "dv", "fresh", "run3"])
cand = P[(P.dv >= 3e8) & (P.fresh > 0) & (P.run3 >= .03)]
rows = []
for d, g in cand.groupby("date"):
    day = pd.Timestamp(d).tz_localize("America/New_York")
    q = {"symbols": ",".join(sorted(g.symbol.unique())), "timeframe": "1Min", "feed": "sip", "adjustment": "all", "limit": 10000,
         "start": (day + pd.Timedelta(hours=9, minutes=30)).isoformat(), "end": (day + pd.Timedelta(hours=16)).isoformat()}
    while True:
        r = c.get("https://data.alpaca.markets/v2/stocks/bars", q)
        for s, bs in (r.get("bars") or {}).items():
            rows += [(s, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b.get("vw", b["c"])) for b in bs]
        if not r.get("next_page_token"):
            break
        q["page_token"] = r["next_page_token"]
    print(str(d)[:10], g.symbol.nunique(), len(rows), flush=True)
M = pd.DataFrame(rows, columns=["symbol", "t", "o", "h", "l", "c", "v", "vw"])
M["t"] = pd.to_datetime(M.t, utc=True).dt.tz_convert("America/New_York")
M["date"] = M.t.dt.tz_localize(None).dt.normalize()
M["minute"] = (M.t.dt.hour * 60 + M.t.dt.minute - 570).astype(np.int16)
M.drop(columns="t").to_parquet(Q / "minutes_cand.parquet", index=False)
print("rows", len(M))
