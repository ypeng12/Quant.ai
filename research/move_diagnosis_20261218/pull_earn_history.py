#!/usr/bin/env python3
"""Earnings-release dates (8-K item 2.02) and SIC industry for every liquid US name, 2025 onward, from SEC EDGAR."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock_dossier"))
import collect  # noqa: E402

OUT = Path.home() / "QuantLocal" / "earn_history"
d = pd.read_parquet(Path.home() / "QuantLocal/long_daily/daily.parquet", columns=["symbol", "date", "close", "volume"])
d = d[d.date >= "2025-01-01"]
dv = (d.close * d.volume).groupby([d.symbol, d.date.astype(str).str[:4]]).median().groupby(level=0).max()
names = sorted(dv[dv > 1e8].index)
t = collect.sec("https://www.sec.gov/files/company_tickers.json")
m = {v["ticker"]: int(v["cik_str"]) for v in t.values()}
names = [s for s in names if s in m]
print("names", len(names), flush=True)
done = {p.stem for p in (OUT / "parts").glob("*.parquet")} if (OUT / "parts").exists() else set()
(OUT / "parts").mkdir(parents=True, exist_ok=True)
meta = []
for k, s in enumerate(names):
    if s in done:
        continue
    try:
        cik = m[s]
        js = collect.sec(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        frames = [pd.DataFrame(js["filings"]["recent"])]
        for f in js["filings"].get("files", []):
            frames.append(pd.DataFrame(collect.sec(f"https://data.sec.gov/submissions/{f['name']}")))
        f = pd.concat(frames, ignore_index=True)
        f = f[(f.form == "8-K") & f["items"].astype(str).str.contains("2.02") & (f.filingDate >= "2024-10-01")]
        f = f[["filingDate", "acceptanceDateTime"]].assign(symbol=s, sic=js.get("sic"), sic_desc=js.get("sicDescription"))
        f.to_parquet(OUT / "parts" / f"{s}.parquet", index=False)
    except Exception as e:  # keep going
        print("fail", s, e, flush=True)
    if k % 100 == 0:
        print(k, s, flush=True)
pd.concat([pd.read_parquet(p) for p in (OUT / "parts").glob("*.parquet")]).to_parquet(OUT / "earn_8k202.parquet", index=False)
print("done")
