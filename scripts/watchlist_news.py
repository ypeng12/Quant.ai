"""Immutable forward receipts for the 24-issuer research watchlist."""

import gzip
import json
from datetime import UTC, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from capture_opening_sentiment import write_new
from capture_opportunity_news import SYMBOLS, as_dt, get, packed, utc
from opportunity_news_projection import classify_opportunity_catalyst

ARCHIVE = (
    Path(__file__).resolve().parents[1] / ".local_backups/issuer-watchlist-forward"
)
AGE = timedelta(hours=4)


@lru_cache(maxsize=1)
def classifier_hashes():
    research = (
        Path(__file__).resolve().parents[1]
        / "research/financial_sentiment_using_prices"
    )
    return {
        p.name: sha256(p.read_bytes()).hexdigest()
        for p in [
            Path(__file__),
            *(
                research / name
                for name in (
                    "opportunity_catalyst.py",
                    "intraday_catalyst.py",
                    "event_extraction.py",
                )
            ),
        ]
    }


def capture_panel_news(directory, client, end):
    """Save a complete capture before exposing its text-free projection to readers."""
    run = Path(directory) / f"{end:%Y%m%dT%H%M%S}-{uuid4().hex}"
    run.mkdir(parents=True, mode=0o700)
    query = {
        "symbols": ",".join(SYMBOLS),
        "start": (end - AGE).isoformat(),
        "end": end.isoformat(),
        "limit": 50,
        "sort": "asc",
        "include_content": "false",
    }
    cursor, seen, pages, versions = None, set(), [], []
    while True:
        params = {**query, **({"page_token": cursor} if cursor else {})}
        raw, received = get(client, params)
        payload = json.loads(raw)
        rows = payload["news"]
        if not isinstance(rows, list):
            raise TypeError("Invalid news response")
        filename = f"page-{len(pages) + 1:04d}.json.gz"
        write_new(run / filename, gzip.compress(raw, mtime=0))
        digest = sha256(raw).hexdigest()
        pages.append({"file": filename, "sha256": digest, "received_at": received})
        for article in rows:
            created, updated = (
                as_dt(article["created_at"]),
                as_dt(article["updated_at"]),
            )
            if not created <= updated <= as_dt(received):
                raise ValueError("News publication or revision exceeds actual receipt")
            symbols = sorted(set(article["symbols"]).intersection(SYMBOLS))
            if not symbols or not article.get("id") or not article.get("headline"):
                raise ValueError("Invalid issuer mapping, article ID or headline")
            assessments = {
                symbol: classify_opportunity_catalyst(article, symbol)
                for symbol in symbols
            }
            fingerprint = {
                k: article.get(k)
                for k in (
                    "id",
                    "created_at",
                    "updated_at",
                    "source",
                    "headline",
                    "summary",
                    "symbols",
                )
            }
            versions.append(
                {
                    "id": str(article["id"]),
                    "version": sha256(packed(fingerprint)).hexdigest(),
                    "source": article.get("source"),
                    "created_at": article["created_at"],
                    "updated_at": article["updated_at"],
                    "actual_received_at": received,
                    "classified_at": utc(),
                    "assessments": assessments,
                }
            )
        cursor = payload["next_page_token"]
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid pagination cursor")
        seen.add(cursor)
    projection = packed(versions)
    write_new(run / "projection.json", projection)
    manifest = {
        "query": query,
        "pages": pages,
        "projection_sha256": sha256(projection).hexdigest(),
        "completed_at": utc(),
        "tagged_versions": len(versions),
        "classifier_sha256": classifier_hashes(),
    }
    write_new(run / "complete.json", packed(manifest))
    return {
        "run": run.name,
        "completed_at": manifest["completed_at"],
        "pages": len(pages),
        "tagged_versions": len(versions),
    }


def panel_news_at(directory, cutoff):
    """Use the latest received revision, then require its classification by cutoff."""
    first_versions, complete = {}, []
    prefixes = {
        d.strftime("%Y%m%d")
        for d in (
            cutoff.astimezone(UTC),
            (cutoff - AGE).astimezone(UTC),
        )
    }
    manifests = [
        p
        for prefix in prefixes
        for p in Path(directory).glob(prefix + "T*/complete.json")
    ]
    for path in sorted(manifests):
        receipt = json.loads(path.read_bytes())
        # A partially received capture does not establish complete panel coverage.
        finished = as_dt(receipt["completed_at"])
        if not cutoff - AGE <= finished <= cutoff:
            continue
        raw = (path.parent / "projection.json").read_bytes()
        if sha256(raw).hexdigest() != receipt["projection_sha256"]:
            raise ValueError("Watchlist projection does not match its receipt")
        complete.append(receipt["query"]["end"])
        for v in json.loads(raw):
            received = as_dt(v["actual_received_at"])
            created = as_dt(v["created_at"])
            if received > cutoff or not cutoff - AGE <= created <= cutoff:
                continue
            key = v["id"], v["version"]
            previous = first_versions.get(key)
            if previous is None or received < as_dt(previous["actual_received_at"]):
                first_versions[key] = v
    active = {}
    for v in sorted(
        first_versions.values(),
        key=lambda v: (
            as_dt(v["updated_at"]),
            as_dt(v["actual_received_at"]),
            v["version"],
        ),
    ):
        active[v["id"]] = v
    by_symbol = {s: [] for s in SYMBOLS}
    for v in active.values():
        if as_dt(v["classified_at"]) > cutoff:
            continue
        for symbol, result in v["assessments"].items():
            by_symbol[symbol].append(
                dict(
                    id=v["id"],
                    version=v["version"],
                    classified_at=as_dt(v["classified_at"]),
                    updated_at=v["updated_at"],
                    source=v.get("source", "alpaca_news"),
                    received_at=v["actual_received_at"],
                    **result,
                )
            )
    return by_symbol, {
        "complete_captures": len(complete),
        "latest_query_end": max(complete, default=None),
        "unique_recent_articles": len(active),
    }
