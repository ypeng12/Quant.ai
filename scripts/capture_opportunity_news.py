"""Capture paginated issuer news for the fixed 24-stock research panel and emit a text-free event projection."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from threading import Lock
import time
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "backend"),
    str(ROOT / "research/financial_sentiment_using_prices"),
]
from app.research.universe import LIQUID_US_IEX_30  # noqa: E402
from collect_research import BASE_URL, NEWS_ROUTE, _local_credentials  # noqa: E402

SYMBOLS = sorted(set(LIQUID_US_IEX_30) - set("SPY QQQ IWM XLK SOXX XLF".split()))
NY = ZoneInfo("America/New_York")
START = datetime(2026, 4, 29, tzinfo=NY)
UNTIL = datetime(2026, 11, 21, tzinfo=NY)
DEFAULT = ROOT / ".local_backups/quant-opportunity-20261120/news"
PAUSE = Lock()
next_request = 0.0


def utc():
    return datetime.now(timezone.utc).isoformat()


def packed(value):
    return json.dumps(
        value,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def save(path, raw):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)


def save_json(path, record):
    save(
        path,
        json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False).encode()
        + b"\n",
    )


def save_rows(path, rows):
    save(path, gzip.compress(b"".join(packed(row) + b"\n" for row in rows), mtime=0))


def load_rows(path):
    with gzip.open(path, "rt") as stream:
        return [json.loads(line) for line in stream]


def as_dt(timestamp):
    result = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Offset missing from source time")
    return result


def get(session, params):
    global next_request
    for attempt in range(6):
        with PAUSE:
            now = time.monotonic()
            scheduled = max(now, next_request)
            next_request = scheduled + 0.34
        time.sleep(max(0, scheduled - now))
        try:
            response = session.get(
                BASE_URL + NEWS_ROUTE, params=params, timeout=35, allow_redirects=False
            )
        except (requests.Timeout, requests.ConnectionError):
            if attempt == 5:
                raise
            time.sleep(2**attempt)
            continue
        received = utc()
        if response.status_code in (429, 500, 502, 503, 504) and attempt < 5:
            time.sleep(max(2**attempt, float(response.headers.get("Retry-After", 0))))
            continue
        response.raise_for_status()
        return response.content, received


def capture_partition(args):
    out, start, end, key, secret = args
    part = out / "months" / start.strftime("%Y-%m")
    part.mkdir(parents=True, exist_ok=True)
    query = dict(
        symbols=",".join(SYMBOLS),
        start=start.isoformat(),
        end=end.isoformat(),
        limit=50,
        sort="asc",
        include_content="false",
        exclude_contentless="false",
    )
    manifest_path = part / "complete.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_bytes())
        if manifest["query"] != query:
            raise ValueError(
                "Existing partition query does not match the requested window"
            )
        return manifest
    seen = set()
    page = 0
    pages = []
    with requests.Session() as session:
        session.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        params = query.copy()
        while True:
            page += 1
            filename = part / f"page-{page:04d}.json.gz"
            receipt_path = part / f"receipt-{page:04d}.json"
            if receipt_path.exists() and filename.exists():
                receipt = json.loads(receipt_path.read_bytes())
                raw = gzip.decompress(filename.read_bytes())
                if (
                    receipt["query"] != params
                    or receipt["response_sha256"] != sha256(raw).hexdigest()
                ):
                    raise ValueError(
                        "Archived page no longer matches its request or receipt"
                    )
            else:
                raw, received = get(session, params)
                receipt = dict(
                    query=params.copy(),
                    response_sha256=sha256(raw).hexdigest(),
                    received_at=received,
                )
                save(filename, gzip.compress(raw, mtime=0))
                save_json(receipt_path, receipt)
            payload = json.loads(raw)
            if (
                not isinstance(payload.get("news"), list)
                or "next_page_token" not in payload
            ):
                raise ValueError("Unexpected news page")
            pages.append(
                dict(
                    file=filename.name,
                    sha256=receipt["response_sha256"],
                    received_at=receipt["received_at"],
                    rows=len(payload["news"]),
                )
            )
            token = payload["next_page_token"]
            if token is None:
                break
            if not token or token in seen:
                raise ValueError("Invalid or repeated page cursor")
            seen.add(token)
            params["page_token"] = token
    manifest = dict(query=query, pagination_complete=True, pages=pages)
    save_json(manifest_path, manifest)
    print(
        start.strftime("%Y-%m"), len(pages), sum(p["rows"] for p in pages), flush=True
    )
    return manifest


def captured_rows(out):
    scope = json.loads((out / "scope.json").read_bytes())
    start, end = as_dt(scope["start"]), as_dt(scope["end"])
    versions = {}
    pages = total = 0
    monthly = {}
    for part in sorted((out / "months").iterdir()):
        manifest = json.loads((part / "complete.json").read_bytes())
        count = 0
        for ref in manifest["pages"]:
            raw = gzip.decompress((part / ref["file"]).read_bytes())
            if sha256(raw).hexdigest() != ref["sha256"]:
                raise ValueError("Raw page hash mismatch")
            pages += 1
            for article in json.loads(raw)["news"]:
                total += 1
                created = as_dt(article["created_at"])
                if not start <= created <= end:
                    continue
                symbols = sorted(set(article["symbols"]) & set(SYMBOLS))
                if not symbols:
                    continue
                identity = {
                    k: article.get(k)
                    for k in (
                        "id",
                        "headline",
                        "summary",
                        "created_at",
                        "updated_at",
                        "source",
                        "symbols",
                    )
                }
                identity["symbols"] = sorted(set(identity["symbols"]))
                version = sha256(packed(identity)).hexdigest()
                headline = " ".join((article.get("headline") or "").split())
                summary = " ".join((article.get("summary") or "").split())
                row = dict(
                    id=str(article["id"]),
                    symbols=symbols,
                    source=article["source"],
                    headline=headline[:768],
                    summary=summary[:500],
                    headline_truncated=len(headline) > 768,
                    summary_truncated=len(summary) > 500,
                    created_at=article["created_at"],
                    updated_at=article["updated_at"],
                    actual_received_at=ref["received_at"],
                    version_sha256=version,
                    page=f"{part.name}/{ref['file']}",
                )
                if (
                    version not in versions
                    or row["actual_received_at"]
                    < versions[version]["actual_received_at"]
                ):
                    versions[version] = row
                count += 1
        monthly[part.name] = count
    return sorted(
        versions.values(),
        key=lambda r: (r["created_at"], r["id"], r["updated_at"], r["version_sha256"]),
    ), dict(pages=pages, source_rows=total, matches_by_month=monthly)


def capture(out):
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    scope_path = out / "scope.json"
    if not scope_path.exists():
        end = min(datetime.now(timezone.utc), UNTIL)
        save_json(
            scope_path,
            dict(
                symbols=SYMBOLS,
                start=START.isoformat(),
                end=end.isoformat(),
                registered=utc(),
                news_source="Alpaca news: fiscal.ai only for scored events",
                historical_availability="Unverified publisher time; exact HTTP receipt captured now.",
            ),
        )
    scope = json.loads(scope_path.read_bytes())
    if scope["symbols"] != SYMBOLS or as_dt(scope["start"]) != START:
        raise ValueError("Frozen scope mismatch")
    end = as_dt(scope["end"])
    key, secret = _local_credentials()
    intervals = []
    start = START
    while start < end:
        stop = min(start.replace(month=start.month + 1, day=1), end)
        intervals.append((out, start, stop, key, secret))
        start = stop
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(capture_partition, intervals))
    rows, stats = captured_rows(out)
    path = out / "articles.jsonl.gz"
    save_rows(path, rows)
    save_json(
        out / "capture_receipt.json",
        dict(
            **scope,
            **stats,
            article_versions=len(rows),
            article_ids=len({r["id"] for r in rows}),
            source_counts=dict(Counter(r["source"] for r in rows)),
            output_sha256=sha256(path.read_bytes()).hexdigest(),
            completed=utc(),
        ),
    )
    print("Captured", len(rows), "versions", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    parser.add_argument("--classify-only", action="store_true")
    args = parser.parse_args()
    if not args.classify_only:
        capture(args.output)
    if args.classify_only:
        from opportunity_news_projection import project

        project(args.output)
