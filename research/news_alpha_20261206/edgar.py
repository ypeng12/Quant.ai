#!/usr/bin/env python3
"""Open point-in-time SEC filing event dataset with market reactions (2026).

Source: SEC EDGAR submissions API (public domain). Each filing carries EDGAR's
acceptance timestamp (to the second), so the dataset is safe for backtests:
the reaction window starts at the first price that could have reacted.

Timing (US/Eastern, acceptance time t on calendar day D):
  pre_market  t < 09:30 on a session      -> reaction = that session (gap + day)
  intraday    09:30 <= t < 16:00          -> reaction measured from that close to next close (conservative)
  after_close t >= 16:00 or non-session   -> reaction = next session (gap + day)

Columns: ticker, cik, company, form, items, event_types, accepted_at_utc,
accepted_at_et, timing, reaction_session, base_close, gap_ret, day_ret, ret_1d,
ret_5d and SPY-relative versions (abn_*), url.

    python3 edgar.py fetch   # submissions for the liquid universe
    python3 edgar.py build   # events + reactions -> data/edgar/
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT = DATA / "edgar"
UA = {"User-Agent": "QuantAI-Research open-dataset research@quantai.dev", "Accept-Encoding": "gzip, deflate"}
FORMS = {"8-K", "8-K/A", "10-Q", "10-K", "10-K/A", "10-Q/A", "6-K"}
START = "2026-01-01"
ITEMS = {
    "1.01": "material_agreement", "1.02": "agreement_terminated", "1.03": "bankruptcy",
    "1.05": "cybersecurity_incident", "2.01": "acquisition_completed", "2.02": "earnings_results",
    "2.03": "new_debt", "2.04": "debt_acceleration", "2.05": "restructuring_costs", "2.06": "impairment",
    "3.01": "delisting_notice", "3.02": "unregistered_equity_sale", "3.03": "shareholder_rights_change",
    "4.01": "auditor_change", "4.02": "financials_non_reliance", "5.01": "control_change",
    "5.02": "officer_director_change", "5.03": "bylaw_change", "5.07": "shareholder_vote",
    "7.01": "reg_fd_disclosure", "8.01": "other_event", "9.01": "exhibits",
}


def get(url):
    for attempt in range(6):
        r = requests.get(url, headers=UA, timeout=30)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 404:
            return None
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(url)


def universe():
    b = pd.read_parquet(DATA / "bars.parquet")
    b["dv"] = b.close * b.volume
    liquid = b[b.date >= START].groupby("symbol").agg(adv=("dv", "mean"), px=("close", "median"))
    return set(liquid[(liquid.adv >= 20e6) & (liquid.px >= 5)].index)


def fetch():
    OUT.mkdir(parents=True, exist_ok=True)
    tick = get("https://www.sec.gov/files/company_tickers.json")
    m = pd.DataFrame(tick.values())
    m = m[m.ticker.isin(universe())].drop_duplicates("cik_str")
    print("companies", len(m), flush=True)
    rows = []
    for i, r in enumerate(m.itertuples(), 1):
        cik = int(r.cik_str)
        data = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        time.sleep(0.12)  # stay under SEC's 10 requests/second
        if not data:
            continue
        f = data["filings"]["recent"]
        for j in range(len(f["form"])):
            if f["form"][j] in FORMS and f["filingDate"][j] >= START:
                acc = f["accessionNumber"][j]
                rows.append({"ticker": r.ticker, "cik": cik, "company": r.title, "form": f["form"][j],
                             "items": f["items"][j], "accepted_at_utc": f["acceptanceDateTime"][j],
                             "accession": acc,
                             "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{f['primaryDocument'][j]}"})
        if i % 250 == 0:
            print(f"{i}/{len(m)} companies, {len(rows)} filings", flush=True)
    pd.DataFrame(rows).to_parquet(OUT / "filings_raw.parquet", index=False)
    print("filings", len(rows))


def build():
    f = pd.read_parquet(OUT / "filings_raw.parquet")
    ts = pd.to_datetime(f.accepted_at_utc, utc=True)
    f["accepted_at_et"] = ts.dt.tz_convert("America/New_York")
    f["event_types"] = f["items"].fillna("").map(
        lambda s: ",".join(ITEMS.get(x.strip(), "item_" + x.strip()) for x in s.split(",") if x.strip() and x.strip() != "9.01"))
    f.loc[f.form.str.startswith("10-Q"), "event_types"] = "quarterly_report"
    f.loc[f.form.str.startswith("10-K"), "event_types"] = "annual_report"
    f.loc[f.form == "6-K", "event_types"] = "foreign_issuer_report"

    b = pd.concat([pd.read_parquet(OUT / "bars_early.parquet"), pd.read_parquet(DATA / "bars.parquet")])
    b = b.drop_duplicates(["symbol", "date"], keep="last").sort_values(["symbol", "date"])
    sessions = pd.DatetimeIndex(sorted(pd.to_datetime(b.date.unique())))
    et = f.accepted_at_et
    day = pd.to_datetime(et.dt.strftime("%Y-%m-%d"))
    mins = et.dt.hour * 60 + et.dt.minute
    is_session = day.isin(sessions)
    f["timing"] = np.where(is_session & (mins < 570), "pre_market",
                           np.where(is_session & (mins < 960), "intraday", "after_close"))
    # Reaction session: the first session whose open comes after acceptance.
    nxt = sessions.searchsorted(day, side="right")
    same = sessions.searchsorted(day, side="left")
    idx = np.where(f.timing == "pre_market", same, nxt)
    ok = idx < len(sessions)
    f = f[ok].copy()
    f["reaction_session"] = sessions[idx[ok]].strftime("%Y-%m-%d")

    b["prev_close"] = b.groupby("symbol").close.shift(1)
    b["close_1"] = b.groupby("symbol").close.shift(-1)
    b["close_5"] = b.groupby("symbol").close.shift(-5)
    px = b.rename(columns={"symbol": "ticker", "date": "reaction_session"})[
        ["ticker", "reaction_session", "open", "close", "prev_close", "close_1", "close_5"]]
    f = f.merge(px, on=["ticker", "reaction_session"], how="left")
    intr = f.timing == "intraday"
    # Intraday filings: the reaction session is the next one; base = the filing day's close (= its prev_close).
    f["base_close"] = f.prev_close
    f["gap_ret"] = np.where(intr, np.nan, f.open / f.prev_close - 1)
    f["day_ret"] = f.close / f.prev_close - 1
    f["ret_1d"] = f.close_1 / f.prev_close - 1
    f["ret_5d"] = f.close_5 / f.prev_close - 1
    spy = px[px.ticker == "SPY"].set_index("reaction_session")
    for c, num, den in (("gap_ret", "open", "prev_close"), ("day_ret", "close", "prev_close"),
                        ("ret_1d", "close_1", "prev_close"), ("ret_5d", "close_5", "prev_close")):
        s = (spy[num] / spy[den] - 1).rename("spy")
        f["abn_" + c] = f[c] - f.reaction_session.map(s)
    cols = ["ticker", "cik", "company", "form", "items", "event_types", "accepted_at_utc", "accepted_at_et",
            "timing", "reaction_session", "base_close", "gap_ret", "day_ret", "ret_1d", "ret_5d",
            "abn_gap_ret", "abn_day_ret", "abn_ret_1d", "abn_ret_5d", "accession", "url"]
    out = f[cols].sort_values("accepted_at_utc").reset_index(drop=True)
    out["accepted_at_et"] = out.accepted_at_et.dt.strftime("%Y-%m-%dT%H:%M:%S%z")
    out.to_parquet(OUT / "sec_filing_events_2026.parquet", index=False)
    out.to_csv(OUT / "sec_filing_events_2026.csv", index=False)
    # Summary: average absolute abnormal reaction by event type (8-K items exploded).
    e = out.assign(event=out.event_types.str.split(",")).explode("event")
    e = e[e.event.fillna("") != ""]
    summ = e.groupby("event").agg(n=("ticker", "size"),
                                  mean_abs_abn_day_pct=("abn_day_ret", lambda x: x.abs().mean() * 100),
                                  median_abs_abn_day_pct=("abn_day_ret", lambda x: x.abs().median() * 100),
                                  mean_abn_5d_pct=("abn_ret_5d", lambda x: x.mean() * 100))
    summ = summ[summ.n >= 20].sort_values("mean_abs_abn_day_pct", ascending=False).round(2)
    summ.to_csv(OUT / "event_type_reactions.csv")
    print("events", len(out), "tickers", out.ticker.nunique(), out.accepted_at_utc.min(), out.accepted_at_utc.max())
    print(out.timing.value_counts().to_dict())
    print(summ.to_string())


if __name__ == "__main__":
    {"fetch": fetch, "build": build}[sys.argv[1]]()
