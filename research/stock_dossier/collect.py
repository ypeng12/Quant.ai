#!/usr/bin/env python3
"""Collect every free, point-in-time source for a focused set of large AI-linked stocks.

    prices      daily bars 2016- (split/dividend adjusted, SIP) for stocks + SPY/QQQ/SMH
    vix         CBOE VIX history (fear gauge)
    filings     EDGAR filing index incl. earnings 8-K (item 2.02) acceptance times
    fundamentals EDGAR XBRL quarterly revenue, gross profit, net income, EPS
    insiders    Form 4 open-market purchases/sales (code P/S), 2022-
    options     daily option volume/IV inputs (Alpaca, 2024-), see options.py

Data go to ~/QuantLocal/stock_dossier (outside iCloud-synced folders).
"""
import io
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("STOCK_DOSSIER_DATA", Path.home() / "QuantLocal" / "stock_dossier"))
sys.path.insert(0, str(HERE.parent / "news_alpha_20261206"))
from fetch import Client  # noqa: E402  Alpaca client with rate limiting

STOCKS = ["SNDK", "NVDA", "TSLA", "MU", "AMD", "AVGO", "TSM", "WDC"]
ETFS = ["SPY", "QQQ", "SMH"]
UA = {"User-Agent": "QuantAI-Research open-dataset research@quantai.dev", "Accept-Encoding": "gzip, deflate"}


def sec(url, as_json=True):
    for attempt in range(6):
        r = requests.get(url, headers=UA, timeout=30)
        time.sleep(0.12)
        if r.status_code == 200:
            return r.json() if as_json else r.text
        if r.status_code == 404:
            return None
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(url)


def prices():
    c = Client()
    rows = []
    params = {"symbols": ",".join(STOCKS + ETFS), "timeframe": "1Day", "start": "2016-01-01",
              "end": "2026-12-04", "adjustment": "all", "feed": "sip", "limit": 10000}
    token = None
    while True:
        if token:
            params["page_token"] = token
        d = c.get("https://data.alpaca.markets/v2/stocks/bars", params)
        for s, bs in (d.get("bars") or {}).items():
            rows += [(s, b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"], b.get("vw")) for b in bs]
        token = d.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume", "vwap"])
    df.to_parquet(DATA / "prices.parquet", index=False)
    print("prices", df.groupby("symbol").date.agg(["min", "max", "size"]).to_string())


def vix():
    r = requests.get("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", timeout=60,
                     allow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    v = pd.read_csv(io.StringIO(r.text))
    v.columns = [c.lower() for c in v.columns]
    v["date"] = pd.to_datetime(v["date"]).dt.strftime("%Y-%m-%d")
    v.to_parquet(DATA / "vix.parquet", index=False)
    print("vix", v.date.min(), v.date.max(), len(v))


def ciks():
    t = sec("https://www.sec.gov/files/company_tickers.json")
    m = {v["ticker"]: int(v["cik_str"]) for v in t.values()}
    return {s: m[s] for s in STOCKS if s in m}


def submissions(cik):
    """All filings (recent + older pages) as a DataFrame."""
    d = sec(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    frames = [pd.DataFrame(d["filings"]["recent"])]
    for f in d["filings"].get("files", []):
        frames.append(pd.DataFrame(sec(f"https://data.sec.gov/submissions/{f['name']}")))
    return pd.concat(frames, ignore_index=True)


def filings():
    out = []
    for s, cik in ciks().items():
        f = submissions(cik)
        f["symbol"], f["cik"] = s, cik
        out.append(f[["symbol", "cik", "form", "filingDate", "acceptanceDateTime", "items", "accessionNumber",
                      "primaryDocument"]])
        print(s, len(f), flush=True)
    df = pd.concat(out, ignore_index=True)
    df.to_parquet(DATA / "filings.parquet", index=False)


def fundamentals():
    concepts = {"Revenues": "revenue", "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
                "GrossProfit": "gross_profit", "NetIncomeLoss": "net_income", "EarningsPerShareDiluted": "eps_diluted",
                "OperatingIncomeLoss": "operating_income"}
    rows = []
    for s, cik in ciks().items():
        d = sec(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
        if not d:
            continue
        gaap = d.get("facts", {}).get("us-gaap", {})
        for concept, name in concepts.items():
            for unit, facts in gaap.get(concept, {}).get("units", {}).items():
                for f in facts:
                    if f.get("form") in ("10-Q", "10-K") and f.get("fp") and f.get("start"):
                        days = (pd.Timestamp(f["end"]) - pd.Timestamp(f["start"])).days
                        if 80 <= days <= 100:  # quarterly values only
                            rows.append({"symbol": s, "metric": name, "start": f["start"], "end": f["end"],
                                         "value": f["val"], "filed": f["filed"], "form": f["form"],
                                         "accn": f.get("accn")})
        print(s, "facts", sum(r["symbol"] == s for r in rows), flush=True)
    df = pd.DataFrame(rows).drop_duplicates(["symbol", "metric", "end", "accn"])
    df.to_parquet(DATA / "fundamentals.parquet", index=False)


def parse_form4(xml):
    root = ET.fromstring(xml)
    owner = root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or ""
    rel = root.find(".//reportingOwner/reportingOwnerRelationship")
    title = rel.findtext("officerTitle") if rel is not None else ""
    is_dir = rel is not None and (rel.findtext("isDirector") or "").strip() in ("1", "true")
    out = []
    for t in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        code = t.findtext(".//transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        sh = float(t.findtext(".//transactionAmounts/transactionShares/value") or 0)
        px = float(t.findtext(".//transactionAmounts/transactionPricePerShare/value") or 0)
        plan = "10b5-1" in (ET.tostring(root, encoding="unicode") or "")
        out.append({"owner": owner, "title": title or ("Director" if is_dir else ""), "code": code,
                    "date": t.findtext(".//transactionDate/value"), "shares": sh, "price": px,
                    "value": sh * px * (1 if code == "P" else -1), "planned_10b5_1": plan})
    return out


def insiders():
    f = pd.read_parquet(DATA / "filings.parquet")
    f = f[(f.form == "4") & (f.filingDate >= "2022-01-01")]
    rows = []
    for i, r in enumerate(f.itertuples(), 1):
        base = f"https://www.sec.gov/Archives/edgar/data/{r.cik}/{r.accessionNumber.replace('-', '')}"
        doc = r.primaryDocument.split("/")[-1]  # primary doc is often xslF345X05/<file>.xml (rendered)
        xml = sec(f"{base}/{doc}", as_json=False)
        if not xml or not xml.lstrip().startswith("<?xml"):
            continue
        try:
            for t in parse_form4(xml):
                rows.append({"symbol": r.symbol, "filed_at": r.acceptanceDateTime, **t})
        except ET.ParseError:
            continue
        if i % 200 == 0:
            print(f"{i}/{len(f)} form 4", flush=True)
    df = pd.DataFrame(rows)
    df.to_parquet(DATA / "insiders.parquet", index=False)
    print("insider transactions", len(df), df.groupby(["symbol", "code"]).value.sum().round(-5).to_dict())


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    for step in sys.argv[1:]:
        {"prices": prices, "vix": vix, "filings": filings, "fundamentals": fundamentals,
         "insiders": insiders}[step]()
