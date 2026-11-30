"""Create a reproducible 24-issuer projection of immutable publisher news captures."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
import re

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research/financial_sentiment_using_prices"
sys.path.insert(0, str(RESEARCH))
from intraday_catalyst import classify_catalyst  # noqa: E402
from opportunity_catalyst import NAMES, classify_opportunity_catalyst  # noqa: E402


def read_lines(path):
    with gzip.open(path, "rt") as source:
        return [json.loads(line) for line in source]


QUARTER = re.compile(
    r"\b(?:Q([1-4])|(first|second|third|fourth)[- ]quarter)\s+"
    r"(?:(?:of|fiscal|FY)\s*)*(20\d\d)\b|\b(?:FY)?(20\d\d)\s+Q([1-4])\b",
    re.I,
)


def report_group(title, symbol, event_type):
    if event_type not in {"financial_disclosure", "earnings_comparison"}:
        return None
    # A forecast for Q3 and a subsequent Q3 earnings report are different events.
    if re.search(r"\b(?:guidance|forecast|outlook|delivery|deliveries)\b", title, re.I):
        return None
    if not re.search(r"\b(?:results|earnings|revenue|profit|EPS)\b", title, re.I):
        return None
    match = QUARTER.search(title)
    if not match:
        return None
    year = match[3] or match[4]
    q = (
        match[1]
        or match[5]
        or str(("first", "second", "third", "fourth").index(match[2].lower()) + 1)
    )
    return f"{symbol}:{year}Q{q}:reported_financials"


def project(out, *, classifier=classify_opportunity_catalyst):
    from capture_opportunity_news import SYMBOLS, as_dt, save_json, save_rows

    if sorted(NAMES) != SYMBOLS:
        raise ValueError("Classifier and price universe differ")
    target = out / "issuer_review"
    target.mkdir(exist_ok=True, mode=0o700)
    destination = target / "classified.jsonl.gz"
    receipt_path = target / "classification_receipt.json"
    inputs = out / "articles.jsonl.gz"
    capture = json.loads((out / "capture_receipt.json").read_bytes())
    if capture["output_sha256"] != sha256(inputs.read_bytes()).hexdigest():
        raise ValueError("Captured news archive changed")
    saves = [
        Path(__file__),
        RESEARCH / "opportunity_catalyst.py",
        RESEARCH / "intraday_catalyst.py",
        RESEARCH / "event_extraction.py",
    ]
    code_hashes = {
        str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in saves
    }
    if receipt_path.exists():
        previous = json.loads(receipt_path.read_bytes())
        if (
            previous["input_sha256"] == capture["output_sha256"]
            and previous["code_sha256"] == code_hashes
            and previous["output_sha256"]
            == sha256(destination.read_bytes()).hexdigest()
        ):
            return previous
        raise ValueError(
            "Completed projection uses different inputs or code; preserve it and choose a new archive"
        )
    if destination.exists():
        raise ValueError(
            "Unreceipted projection exists; preserve it before reclassification"
        )
    rows = sorted(
        read_lines(inputs), key=lambda r: (r["updated_at"], r["created_at"], r["id"])
    )
    seen_groups = set()
    eligible = Counter()
    eligible_types = Counter()
    signed = Counter()
    by_ticker = Counter()
    revisions = defaultdict(set)
    results = []
    baseline_path = (
        ROOT
        / ".local_backups/quant-catalyst-intraday-20261120/event_coverage/classified.jsonl.gz"
    )
    old = {(r["id"], r["symbol"]): r for r in read_lines(baseline_path)}
    verified = set()
    for article in rows:
        if article["source"] != "fiscal.ai":
            continue
        ident = article["id"]
        created, updated, received = map(
            as_dt,
            (
                article["created_at"],
                article["updated_at"],
                article["actual_received_at"],
            ),
        )
        if not created <= updated <= received:
            raise ValueError("Noncausal story clocks")
        title_sha = sha256(
            " ".join(article["headline"].casefold().split()).encode()
        ).hexdigest()
        for stock in article["symbols"]:
            by_ticker[stock] += 1
            result = classifier(article, stock)
            if stock in ("SNDK", "TSLA", "NVDA"):
                if result != classify_catalyst(article, stock):
                    raise ValueError("Original classifier behavior changed")
                reference = old.get((ident, stock))
                if (
                    reference is not None
                    and reference["updated_at"] == article["updated_at"]
                ):
                    if any(reference.get(k) != v for k, v in result.items()):
                        raise ValueError("Previously archived classifications differ")
                    verified.add((ident, stock))
            if result["eligible"]:
                eligible[stock] += 1
                eligible_types[result["event_type"]] += 1
                if result["direction"]:
                    signed[stock] += 1
            revisions[ident, stock].add(article["version_sha256"])
            group = (
                report_group(article["headline"], stock, result["event_type"])
                if result["eligible"]
                else None
            )
            first = None if group is None else group not in seen_groups
            if group is not None:
                seen_groups.add(group)
            results.append(
                dict(
                    report_group_hint=group,
                    first_report_for_group=first,
                    id=ident,
                    symbol=stock,
                    source_symbol=stock,
                    source=article["source"],
                    source_page=article["page"],
                    created_at=article["created_at"],
                    updated_at=article["updated_at"],
                    actual_received_at=article["actual_received_at"],
                    classified_at=datetime.now(timezone.utc).isoformat(),
                    version_sha256=article["version_sha256"],
                    headline_hash=title_sha,
                    **result,
                )
            )
    if not set(old).issubset(verified):
        raise ValueError(
            f"{len(set(old) - verified)} archived three-stock classifications not reproduced"
        )
    save_rows(destination, results)
    receipt = dict(
        symbols=SYMBOLS,
        classified_stock_versions=len(results),
        unique_articles=len(rows),
        direct_issuer_coverage=sum(bool(by_ticker[s]) for s in SYMBOLS),
        eligible=sum(eligible.values()),
        economically_signed=sum(signed.values()),
        eligible_by_type=dict(eligible_types),
        by_issuer={
            s: dict(stories=by_ticker[s], eligible=eligible[s], signed=signed[s])
            for s in SYMBOLS
        },
        revised_issuer_articles=sum(len(v) > 1 for v in revisions.values()),
        existing_three_stock_receipt=sha256(baseline_path.read_bytes()).hexdigest(),
        archived_three_stock_results_reproduced=len(verified),
        input_sha256=capture["output_sha256"],
        output_sha256=sha256(destination.read_bytes()).hexdigest(),
        code_sha256=code_hashes,
        tagged_report_groups=len(seen_groups),
        later_group_candidates=sum(
            r["first_report_for_group"] is False for r in results
        ),
        publication_basis="Retrospective fiscal.ai headline/summary reported actions; vendor publication time is not observed receipt time.",
        issuer_policy="Direct delivery tags only; Google subsidiary and ambiguous ticker-only subjects abstain for added issuers.",
        finished=datetime.now(timezone.utc).isoformat(),
    )
    save_json(receipt_path, receipt)
    print(
        json.dumps(
            {
                k: receipt[k]
                for k in (
                    "classified_stock_versions",
                    "direct_issuer_coverage",
                    "eligible",
                    "economically_signed",
                    "archived_three_stock_results_reproduced",
                    "output_sha256",
                )
            },
            indent=2,
        )
    )
    return receipt
