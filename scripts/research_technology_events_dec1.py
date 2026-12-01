"""Compare technology and commercialization headlines in the two issuer-owned archives.

Run with the existing horizon study's adjusted SIP daily bars. The public-time
reconstruction uses the next session after each archive date. It does not make
a historical claim about ingestion or orders.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import fmean, median
from urllib.parse import urljoin, urlsplit

import exchange_calendars as xcals
import requests
from bs4 import BeautifulSoup
from research_horizon_dec1 import digest, write

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "reports/strategy_flex_20261201"
PRIVATE = ROOT / ".local_backups/strategy-flex-20261201/technology_reaction"
PROTOCOL = PUBLIC / "technology_reaction_protocol.json"
ADJUSTED = PRIVATE.parent / "horizon/all.json.gz"
EARNINGS = re.compile(
    r"\b(?:earnings|financial results|reports?.{0,40}(?:quarter|fiscal year).{0,10}results)\b",
    re.I,
)
FEE_BP = (5, 15)


def index_rows(raw, symbol, base):
    """Use visible archive timestamps and verify AMD's stated time zone."""
    doc = BeautifulSoup(raw, "html.parser")
    cards = doc.select(".index-item-text" if symbol == "NVDA" else ".media-body")
    rows = []
    for card in cards:
        title = card.select_one(
            ".index-item-text-title a" if symbol == "NVDA" else ".media-heading a"
        )
        date = card.select_one(
            ".index-item-text-info-date" if symbol == "NVDA" else ".date time"
        )
        if title is None and date is None:
            continue
        if title is None or date is None:
            raise ValueError(f"Incomplete issuer archive entry: {symbol}")
        label = date.get_text(strip=True)
        if symbol == "NVDA":
            day = datetime.strptime(label, "%B %d, %Y").date().isoformat()
        else:
            if not label.endswith((" EST", " EDT")):
                raise ValueError(f"Unknown issuer date offset: {label}")
            day = datetime.strptime(label[:-4], "%b %d, %Y %I:%M %p").date().isoformat()
        link = urljoin(base, title["href"]).split("#")[0]
        rows.append(
            dict(
                symbol=symbol,
                date=day,
                date_label=label,
                title=" ".join(title.stripped_strings),
                url=link,
            )
        )
    if not rows:
        raise ValueError(f"Empty issuer archive page: {symbol}")
    return rows


def get_page(folder, base, number):
    """Pin originals on first download. Never refresh them during reproduction."""
    bodyfile = folder / f"{number:04d}.html.gz"
    receiptfile = folder / f"{number:04d}.json"
    if bodyfile.is_file() and receiptfile.is_file():
        raw = gzip.decompress(bodyfile.read_bytes())
        meta = json.loads(receiptfile.read_bytes())
        if sha256(raw).hexdigest() != meta["sha256"]:
            raise ValueError("Cached issuer page and receipt disagree")
        return raw, meta
    for trial in range(3):
        response = requests.get(
            base, params={"page": number, "archive_date": "20261201"}, timeout=(5, 20)
        )
        if response.status_code not in (429, 502, 503, 504):
            break
        if trial < 2:
            time.sleep(1 + trial)
    response.raise_for_status()
    if urlsplit(response.url).netloc != urlsplit(base).netloc:
        raise ValueError("Issuer archive redirected to another host")
    raw = response.content
    receipt = dict(
        url=response.url,
        sha256=sha256(raw).hexdigest(),
        received_at_utc=datetime.now(timezone.utc).isoformat(),
    )
    bodyfile.write_bytes(gzip.compress(raw, compresslevel=5, mtime=0))
    write(receiptfile, receipt)
    return raw, receipt


def read_archive(folder, symbol, base, first, last):
    root = folder / "dated_index" / symbol
    root.mkdir(parents=True, exist_ok=True)
    links, page_digests = {}, []
    ambiguous, host_drops = set(), set()
    domains = {"AMD": "amd.com", "NVDA": "nvidia.com"}
    last_seen = None
    chronological_reversals = older_guard_pages = duplicates = 0
    for number in range(1, 301):
        raw, receipt = get_page(root, base, number)
        if receipt["sha256"] in page_digests:
            raise ValueError("Repeated archive page")
        page_digests.append(receipt["sha256"])
        rows = index_rows(raw, symbol, base)
        for row in rows:
            if last_seen and row["date"] > last_seen:
                chronological_reversals += 1
            last_seen = row["date"]
            url, domain = row["url"], domains[symbol]
            host = urlsplit(url).hostname or ""
            if host != domain and not host.endswith("." + domain):
                if first <= row["date"] <= last:
                    host_drops.add(url)
                continue
            previous = links.get(url)
            if previous:
                duplicates += 1
                if (previous["date"], previous["title"]) != (row["date"], row["title"]):
                    ambiguous.add(url)
            else:
                links[url] = dict(**row, index_page=number)
        older_guard_pages = (
            older_guard_pages + 1 if max(row["date"] for row in rows) < first else 0
        )
        if older_guard_pages == 2:
            break
    else:
        raise ValueError("Archive did not reach the start date")
    keep = [
        r
        for url, r in links.items()
        if url not in ambiguous and first <= r["date"] <= last
    ]
    if not keep:
        raise ValueError("No issuer archive rows in the research period")
    return keep, dict(
        pages=number,
        oldest_guard_day=min(r["date"] for r in rows),
        unique_stable_official_urls_in_period=len(keep),
        duplicate_index_mentions_all_pages=duplicates,
        archive_date_reversals_all_pages=chronological_reversals,
        consecutive_pre_start_pages=older_guard_pages,
        conflicting_same_url_date_or_title_all_pages=len(ambiguous),
        excluded_external_urls_in_period=len(host_drops),
        official_destination_hosts=dict(
            Counter(urlsplit(r["url"]).netloc for r in keep)
        ),
        page_sha256_digest=sha256(json.dumps(page_digests).encode()).hexdigest(),
    )


def classify(title, patterns):
    if patterns["exclude"].search(title) or not patterns["technology"].search(title):
        return None
    if patterns["commercial"].search(title) and not patterns["future"].search(title):
        return "commercial"
    return "general"


def align(records, days, tapes, patterns, cutoff):
    groups = defaultdict(list)
    earnings_entries = set()
    counts = Counter()
    for row in records:
        group = classify(row["title"], patterns)
        counts[group or "other"] += 1
        i = bisect_right(days, row["date"])
        if i == len(days):
            counts["no_future_scheduled_open"] += bool(group)
            continue
        key = (row["symbol"], i)
        if EARNINGS.search(row["title"]):
            earnings_entries.add(key)
        if group:
            groups[key].append(dict(**row, group=group))
    events = []
    drops = Counter()
    for (symbol, i), articles in sorted(groups.items()):
        types = {r["group"] for r in articles}
        if (symbol, i) in earnings_entries:
            drops["issuer_earnings_same_entry"] += 1
            continue
        if len(types) != 1:
            drops["mixed_technology_cluster"] += 1
            continue
        if i + 2 >= len(days) or days[i + 2] > cutoff:
            drops["third_exit_after_cutoff"] += 1
            continue
        if any(
            any(day not in tapes[ticker] for day in (days[i], days[i + 2]))
            for ticker in (symbol, "SPY")
        ):
            drops["missing_paired_bar"] += 1
            continue
        values = {}
        for horizon in (1, 3):
            exit_day = days[i + horizon - 1]
            stock = tapes[symbol][exit_day][1] / tapes[symbol][days[i]][0] - 1
            market = tapes["SPY"][exit_day][1] / tapes["SPY"][days[i]][0] - 1
            values[str(horizon)] = dict(stock=stock, spy=market, exit=exit_day)
        events.append(
            dict(
                symbol=symbol,
                cohort=next(iter(types)),
                entry=days[i],
                articles=articles,
                outcomes=values,
            )
        )
    return events, dict(counts), dict(drops)


def stats(events, horizon, bps):
    if not events:
        return dict(n=0)
    fee = bps / 10000
    returns, excess = [], []
    for event in events:
        observation = event["outcomes"][str(horizon)]
        net = (1 + observation["stock"]) * (1 - fee) / (1 + fee) - 1
        returns.append(net)
        excess.append(net - observation["spy"])
    return dict(
        n=len(events),
        mean_net_return=fmean(returns),
        median_net_return=median(returns),
        mean_net_less_spy=fmean(excess),
        median_net_less_spy=median(excess),
        positive_sessions=sum(v > 0 for v in returns),
        outperform_spy=sum(v > 0 for v in excess),
        worst_net_return=min(returns),
        best_net_return=max(returns),
    )


def run(folder, bars, output):
    rules = json.loads(PROTOCOL.read_bytes())
    patterns = {k: re.compile(rule, re.I) for k, rule in rules["title_regex"].items()}
    first, last = rules["period"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {
            s: pool.submit(read_archive, folder, s, u, first, last)
            for s, u in rules["issuers"].items()
        }
        archives = {s: future.result() for s, future in tasks.items()}
    all_rows = [r for rows, _ in archives.values() for r in rows]
    calendar = xcals.get_calendar("XNYS")
    days = [d.date().isoformat() for d in calendar.sessions_in_range(first, last)]
    book = json.loads(gzip.decompress(bars.read_bytes()))
    if book["adjustment"] != "all" or book["end"] < last:
        raise ValueError("Incomplete adjusted daily price archive")
    events, count, drops = align(all_rows, days, book["bars"], patterns, last)
    ledger = folder / "event_ledger.json.gz"
    write(ledger, events)
    report = dict(
        status="retrospective_official_publication_date_proxy",
        protocol_sha256=digest(PROTOCOL),
        archive={s: meta for s, (_, meta) in archives.items()},
        source_urls=rules["issuers"],
        prices_sha256=digest(bars),
        private_event_ledger_sha256=digest(ledger),
        counts=count,
        dropped_entry_clusters=drops,
        events=len(events),
        strict_historical_classification_before_entry=0,
        sector_return_available_in_adjusted_archive="SOXX" in book["bars"],
        results={},
        limitations=rules["validation"]
        + " Archive pagination can reorder; receipt-backed pages use a dated request variant through two consecutive pre-period pages. Exhaustiveness across all issuer communications is unverified. Conflicting release dates/titles for a repeated URL and non-issuer URL destinations were excluded. Event means do not control for industry returns or account for capacity. Other simultaneous issuer or market news may explain returns.",
    )
    for phase, start, end in [
        ("all", first, last),
        ("2024_25", first, "2025-12-31"),
        ("2026", "2026-01-01", last),
    ]:
        subset = [e for e in events if start <= e["entry"] <= end]
        report["results"][phase] = {}
        for issuer in ("pooled", "AMD", "NVDA"):
            panel = [e for e in subset if issuer == "pooled" or e["symbol"] == issuer]
            report["results"][phase][issuer] = {
                group: {
                    str(h): {
                        str(b): stats([e for e in panel if e["cohort"] == group], h, b)
                        for b in FEE_BP
                    }
                    for h in (1, 3)
                }
                for group in ("commercial", "general")
            }
    report["destination_hosts_by_class"] = {
        label: dict(
            Counter(
                urlsplit(r["url"]).hostname
                for r in all_rows
                if classify(r["title"], patterns) == label
            )
        )
        for label in ("commercial", "general")
    }
    report["commercial_entry_audit"] = [
        dict(
            symbol=e["symbol"],
            entry=e["entry"],
            official_urls=[r["url"] for r in e["articles"]],
        )
        for e in events
        if e["cohort"] == "commercial"
    ]
    report["manual_readback"] = {
        "scope": "Qualitative audit after the initial replay; frozen cohort and primary results retained. A commercial-language match does not demonstrate a paid sale.",
        "prospective_wording": "A June 2025 Hexagon release described a plan to build and deploy a humanoid. The literal title rule admitted the coordinated infinitive. It is not verified completed deployment.",
        "official_url": "https://blogs.nvidia.com/blog/hexagon-robotics-ai-software-aeon-humanoid/",
    }
    write(output, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=PRIVATE)
    parser.add_argument("--bars", type=Path, default=ADJUSTED)
    parser.add_argument(
        "--output", type=Path, default=PUBLIC / "technology_reaction_summary.json"
    )
    args = parser.parse_args()
    report = run(args.archive, args.bars, args.output)
    print(
        json.dumps(
            dict(
                archive=report["archive"],
                events=report["events"],
                counts=report["counts"],
                dropped=report["dropped_entry_clusters"],
            )
        )
    )
