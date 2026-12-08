#!/usr/bin/env python3
"""5-minute bars (SIP, adjusted) 2018- for the focused stocks + SMH/SPY -> DATA/bars5m.parquet."""
import sys
from pathlib import Path
import pandas as pd
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "news_alpha_20261206"))
from fetch import Client  # noqa: E402
from studies import DATA, STOCKS  # noqa: E402

def main():
    c = Client(per_minute=90)
    rows = []
    for sym in STOCKS + ["SMH", "SPY"]:
        q = {"symbols": sym, "timeframe": "5Min", "start": "2018-01-01", "end": "2026-12-05",
             "adjustment": "all", "feed": "sip", "limit": 10000}
        token = None
        while True:
            if token:
                q["page_token"] = token
            d = c.get("https://data.alpaca.markets/v2/stocks/bars", q)
            for s, bs in (d.get("bars") or {}).items():
                rows += [(s, b["t"], b["o"], b["c"], b["v"]) for b in bs]
            token = d.get("next_page_token")
            if not token:
                break
        print(sym, len(rows), flush=True)
    df = pd.DataFrame(rows, columns=["symbol", "t", "open", "close", "volume"])
    df["t"] = pd.to_datetime(df.t, utc=True).dt.tz_convert("America/New_York")
    df = df[(df.t.dt.time >= pd.Timestamp("09:30").time()) & (df.t.dt.time < pd.Timestamp("16:00").time())]
    df.to_parquet(DATA / "bars5m.parquet", index=False)

if __name__ == "__main__":
    main()
