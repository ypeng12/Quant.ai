"""Event study of issuer-filed year-over-year financials on the SEC acceptance clock."""

from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from datetime import timedelta
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import fmean, median
import sys
import time
from urllib.request import Request, build_opener
import zlib

import exchange_calendars as xcals
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from collect_issuer_evidence import CIKS, IFRS, METRICS, NoRedirect, aware, metric_from_filing
from research_intraday_pnl_guard import digest, read, write

PUBLIC = ROOT / "reports/strategy_flex_20261201"
PRIVATE = ROOT / ".local_backups/strategy-flex-20261201"
PROTOCOL = PUBLIC / "filing_reaction_protocol.json"
SEGMENTS = PRIVATE / "filings/submissions"
FORMS = {"10-Q", "10-K", "20-F"}
GROUPS = ("both_up", "mixed_or_flat", "both_down")


def response(db, url):
    row = db.execute(
        "SELECT received,sha,compressed FROM polls JOIN bodies USING(sha) "
        "WHERE url=? AND status=200 ORDER BY received,sha LIMIT 1", (url,)
    ).fetchone()
    if row is None:
        raise ValueError(f"No captured response for {url}")
    received, checksum, body = row
    raw = zlib.decompress(body)
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("Cached body checksum mismatch")
    return json.loads(raw), dict(sha256=checksum, captured=received)


def segment(name, cik):
    if not re.fullmatch(rf"CIK{cik}-submissions-\d+\.json", name):
        raise ValueError("Invalid SEC history filename")
    path = SEGMENTS / (name + ".gz")
    if not path.exists():
        url = "https://data.sec.gov/submissions/" + name
        req = Request(url, headers={
            "User-Agent": os.environ.get("SEC_USER_AGENT") or "Quant.ai market research (read-only)",
            "X-Research-Contact": "https://github.com/ypeng12/Quant.ai/issues"})
        with build_opener(NoRedirect()).open(req, timeout=25) as result:
            content = result.read(20_000_001)
        if len(content) > 20_000_000 or "acceptanceDateTime" not in json.loads(content):
            raise ValueError("Invalid SEC submissions history")
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(content, mtime=0))
        tmp.replace(path)
        time.sleep(.23)
    return read(path), digest(path)


def issuers(db, symbols):
    SEGMENTS.mkdir(parents=True, exist_ok=True, mode=0o700)
    for symbol in symbols:
        cik = f"{CIKS[symbol]:010d}"
        sub, sub_receipt = response(db, f"https://data.sec.gov/submissions/CIK{cik}.json")
        facts, facts_receipt = response(db, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
        if symbol not in sub["tickers"] or any(int(s["cik"]) != int(cik) for s in (sub, facts)):
            raise ValueError("Ticker or CIK does not match SEC metadata")
        tables = [sub["filings"]["recent"]]
        hashes = {}
        for file in sub["filings"]["files"]:
            if file["filingTo"] >= "2023-12-28" and file["filingFrom"] <= "2026-11-30":
                table, checksum = segment(file["name"], cik)
                tables.append(table)
                hashes[file["name"]] = checksum
        receipt = dict(submissions=sub_receipt, companyfacts=facts_receipt, history=hashes)
        yield symbol, int(cik), tables, facts["facts"], receipt


def first_filings(tables):
    by_period = {}
    for table in tables:
        for i, form in enumerate(table["form"]):
            if form not in FORMS:
                continue
            accepted = table["acceptanceDateTime"][i]
            if not accepted or not "2023-12-28" <= accepted[:10] <= "2026-11-30":
                continue
            accepted = aware(accepted)
            accession = table["accessionNumber"][i]
            end = table["reportDate"][i]
            document = table["primaryDocument"][i]
            if (not end or end > accepted.date().isoformat() or
                not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not re.fullmatch(r"[\w.-]+", document)):
                raise ValueError("Invalid original filing identity or period")
            record = dict(form=form, filed=table["filingDate"][i], accession=accession,
                          report_end=end, accepted=accepted.isoformat(), primary=document)
            if end not in by_period or (record["accepted"], accession) < (
                by_period[end]["accepted"], by_period[end]["accession"]
            ):
                by_period[end] = record
    return list(by_period.values())


def label(facts, filing):
    namespace = "ifrs-full" if filing["form"] == "20-F" and "ifrs-full" in facts else "us-gaap"
    taxonomy = facts.get(namespace, {})
    tags = IFRS if namespace == "ifrs-full" else METRICS
    measures = {}
    for key in ("revenue", "operating_income"):
        metric = metric_from_filing(taxonomy, tags[key], key, filing, namespace)
        if not metric or metric["yoy_change"] is None:
            return None, key + "_or_prior_missing"
        rows = taxonomy[metric["tag"]]["units"][metric["unit"]]
        for idx in (metric["source_row_index"], metric["prior_source_row_index"]):
            if rows[idx]["filed"] != filing["filed"] or rows[idx]["accn"] != filing["accession"]:
                return None, "filing_date_or_accession_mismatch"
        measures[key] = metric
    if any(measures["revenue"][k] != measures["operating_income"][k]
           for k in ("unit", "start", "end", "prior_start", "prior_end")):
        return None, "nonmatching_financial_period_or_currency"
    deltas = [metric["yoy_change"] for metric in measures.values()]
    group = "both_up" if min(deltas)>0 else "both_down" if max(deltas)<0 else "mixed_or_flat"
    return dict(group=group, measures=measures), None


def first_session(opens, accepted):
    return bisect_left(opens, aware(accepted) + timedelta(minutes=10))


def economic_return(gross_multiple, bps):
    rate = bps / 10_000
    return gross_multiple * (1-rate) / (1+rate) - 1


def event_outcome(symbol, index, days, raw, adjusted):
    if index < 20 or index+2 >= len(days):
        return None, "incomplete_price_horizon"
    entry, through = days[index], days[index+2]
    if entry < "2024-01-01":
        return None, "outside_period"
    if entry[:4] < "2026" <= through[:4]:
        return None, "crosses_development_cutoff"
    past = days[index-20:index]
    if any(d not in raw[symbol] for d in past):
        return None, "incomplete_prior_history"
    if raw[symbol][past[-1]][1] < 10 or fmean(raw[symbol][d][1]*raw[symbol][d][2] for d in past) < 1e8:
        return None, "prior_price_or_liquidity"
    span = days[index:index+3]
    if any(d not in adjusted[s] for d in span for s in (symbol, "SPY")):
        return None, "missing_stock_or_spy_bars"
    result = dict(entry=entry, third_close=through, segment="evaluation" if entry[:4]=="2026" else "development",
                  returns={})
    for h in (1,3):
        exit_day = days[index+h-1]
        stock = adjusted[symbol][exit_day][1] / adjusted[symbol][entry][0]
        spy = adjusted["SPY"][exit_day][1] / adjusted["SPY"][entry][0] - 1
        result["returns"][h] = {bps: dict(net=economic_return(stock,bps), spy=spy,
                                          excess=economic_return(stock,bps)-spy)
                                for bps in (5,15)}
    return result, None


def stats(rows, h, bps):
    groups = {}
    for name in GROUPS:
        chosen = [r for r in rows if r["group"]==name]
        returns = [r["returns"][h][bps] for r in chosen]
        groups[name] = dict(events=len(chosen), issuers=len({r["symbol"] for r in chosen}),
                            net_mean=fmean(x["net"] for x in returns) if returns else None,
                            spy_mean=fmean(x["spy"] for x in returns) if returns else None,
                            excess_mean=fmean(x["excess"] for x in returns) if returns else None,
                            excess_median=median(x["excess"] for x in returns) if returns else None,
                            beat_spy_rate=fmean(x["excess"]>0 for x in returns) if returns else None)
    by_issuer = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by_issuer[r["symbol"]][r["group"]=="both_up"].append(r["returns"][h][bps]["excess"])
    pairs = {s: fmean(g[True])-fmean(g[False]) for s,g in by_issuer.items() if True in g and False in g}
    intervals = None
    if len(pairs)>1:
        vec = np.asarray(list(pairs.values()))
        draws = np.random.default_rng(6101201).choice(vec, size=(5000,len(vec)), replace=True)
        intervals = np.quantile(draws.mean(axis=1), [.025,.975]).tolist()
    return dict(group=groups, within_issuer=dict(comparable_issuers=len(pairs),
                positive_issuers=sum(v>0 for v in pairs.values()),
                eligible_both_up_events=sum(len(by_issuer[s][True]) for s in pairs),
                eligible_other_events=sum(len(by_issuer[s][False]) for s in pairs),
                both_up_minus_other_equal_issuer_mean=fmean(pairs.values()) if pairs else None,
                issuer_bootstrap_ci95=intervals))


def run():
    panel = read(PUBLIC / "horizon_protocol.json")["universe"]
    source = PRIVATE/"sources/archive.sqlite3"
    raw_path = PRIVATE/"horizon/raw.json.gz"
    adj_path = PRIVATE/"horizon/all.json.gz"
    raw_book, adj_book = read(raw_path), read(adj_path)
    if raw_book["adjustment"]!="raw" or adj_book["adjustment"]!="all":
        raise ValueError("Invalid price adjustment")
    expected_hashes = read(PUBLIC / "horizon_summary.json")["market_data"]
    for code,path in (("raw",raw_path),("all",adj_path)):
        if digest(path) != expected_hashes[code]["sha256"]:
            raise ValueError("Price snapshot hash mismatch")
    raw, adj = raw_book["bars"], adj_book["bars"]
    calendar = xcals.get_calendar("XNYS")
    timestamps = calendar.sessions_in_range(raw_book["start"], raw_book["end"])
    days = [d.strftime("%Y-%m-%d") for d in timestamps]
    opens = [calendar.session_open(d).to_pydatetime() for d in timestamps]
    skips, coverage, events, provenance = Counter(), {}, [], {}
    with closing(sqlite3.connect(f"file:{source}?mode=ro",uri=True)) as db:
        for symbol, cik, tables, facts, receipt in issuers(db, panel):
            provenance[symbol] = receipt
            records = first_filings(tables)
            latest = {}
            rejected = Counter()
            for filing in sorted(records, key=lambda f: f["report_end"]):
                i = first_session(opens, filing["accepted"])
                if i in latest:
                    rejected["superseded_same_open_period"] += 1
                latest[i] = filing
            for i, filing in sorted(latest.items()):
                info, reason = label(facts, filing)
                if info:
                    outcome, reason = event_outcome(symbol, i, days, raw, adj)
                if reason:
                    rejected[reason] += 1
                    continue
                src = f'https://www.sec.gov/Archives/edgar/data/{cik}/{filing["accession"].replace("-","")}/{filing["primary"]}'
                events.append(dict(symbol=symbol, **filing, url=src, **info, **outcome))
            skips.update(rejected)
            coverage[symbol] = dict(original_periods=len(records), used=len(records)-sum(rejected.values()),
                                    excluded=dict(rejected))
    if not events or len({(e["symbol"],e["entry"]) for e in events}) != len(events):
        raise ValueError("Empty event study or duplicate issuer entry")
    if sum(x["original_periods"] for x in coverage.values()) != len(events)+sum(skips.values()):
        raise ValueError("Report disposition does not reconcile")
    events.sort(key=lambda r:(r["entry"],r["symbol"]))
    out = PRIVATE / "filings/events.json.gz"
    write(out,events)
    report = dict(status="retrospective_official_acceptance_time_only",
                  protocol_sha256=digest(PROTOCOL),
                  total_original_periods=sum(v["original_periods"] for v in coverage.values()),
                  events=len(events), issuers=len({r["symbol"] for r in events}),
                  earliest_entry=events[0]["entry"], last_entry=events[-1]["entry"],
                  sources=dict(sec="https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
                               sip="https://docs.alpaca.markets/us/reference/stockbars",
                               sources_by_issuer=provenance, raw_sha256=digest(raw_path), adjusted_sha256=digest(adj_path),
                               private_event_ledger_sha256=digest(out)),
                  coverage=coverage, excluded=dict(skips), results={},
                  limitations="Fixed present-day panel. Original accession and filing date constrain the SEC's normalized XBRL records downloaded on December 1; historical publication and processing latency are unobserved. A periodic report often follows the earnings release. No archived consensus surprise. SIP daily opens/closes are execution proxies. Equal-weighted event effects with possible same-date market correlation are not portfolio returns. Small numbers of comparable issuers limit precision.")
    for part in ("all","development","evaluation"):
        group = [r for r in events if part=="all" or r["segment"]==part]
        report["results"][part] = dict(events=len(group), issuers=len({r["symbol"] for r in group}),
                                      by_horizon={h:{bps:stats(group,h,bps) for bps in (5,15)} for h in (1,3)})
    write(PUBLIC / "filing_reaction_summary.json",report)
    print(f'{len(events)} events, {report["issuers"]} issuers.')


if __name__=="__main__":
    run()
