"""Capture one four-hour Alpaca news window and score newly observed versions locally.

The private archive retains the exact successful response and first receipt of each
article version. A score becomes available only after the actual inference run.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research/financial_sentiment_using_prices"
sys.path.insert(0, str(RESEARCH))

from collect_research import BASE_URL, NEWS_ROUTE, _local_credentials, _parse_timestamp  # noqa: E402
from intraday_event_status import event_status  # noqa: E402
from intraday_headline_tone import UNIVERSE, load_pinned_model, prepare, score_prepared  # noqa: E402
from sentiment_model import MODEL_REVISION  # noqa: E402

DEFAULT_ARCHIVE = ROOT / ".local_backups/opening-sentiment-forward"


def utc_now():
    return datetime.now(timezone.utc)


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode()


def write_new(path, data):
    """Only publish a complete immutable file, also across process interruption."""
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".pending-", delete=False
    ) as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def fetch_pages(directory, run, session, headers, end, clock):
    query = dict(
        start=(end - timedelta(hours=4)).isoformat(),
        end=end.isoformat(),
        symbols=",".join(UNIVERSE),
        sort="asc",
        limit=50,
        include_content="true",
        exclude_contentless="false",
    )
    write_new(
        run / "request.json", encoded(dict(endpoint=BASE_URL + NEWS_ROUTE, query=query))
    )
    seen_tokens, version_ids = set(), set()
    page = 0
    while True:
        page += 1
        started = clock().isoformat()
        with session.get(
            BASE_URL + NEWS_ROUTE,
            params=query,
            headers=headers,
            timeout=30,
            allow_redirects=False,
        ) as response:
            raw = response.content
            received = clock().isoformat()
            if response.status_code != 200:
                raise RuntimeError(
                    f"News GET returned HTTP {response.status_code} on page {page}"
                )
        name = f"page-{page:04d}"
        sha = sha256(raw).hexdigest()
        write_new(run / (name + ".json"), raw)
        ref = dict(
            run=run.name, page=page, response_sha256=sha, actual_received_at=received
        )
        write_new(
            run / (name + "-receipt.json"),
            encoded(
                dict(
                    **ref,
                    query=query,
                    request_started_at=started,
                    http_status=200,
                    response_bytes=len(raw),
                )
            ),
        )
        payload = json.loads(raw)
        if (
            not isinstance(payload.get("news"), list)
            or "next_page_token" not in payload
        ):
            raise ValueError("News response lacks articles or a pagination terminal")
        for article in payload["news"]:
            if not isinstance(article.get("symbols"), list) or not set(
                article["symbols"]
            ) & set(UNIVERSE):
                raise ValueError("Unexpected article symbol mapping in Alpaca response")
            if not str(article.get("id") or "") or not isinstance(
                article.get("headline"), str
            ):
                raise ValueError("Invalid article identity or headline")
            # Source fields relevant to the stock event, including full text and revision.
            # Asset images and ordering of provider tags do not change the text version.
            identity = {
                k: article.get(k)
                for k in (
                    "id",
                    "created_at",
                    "updated_at",
                    "source",
                    "author",
                    "url",
                    "headline",
                    "summary",
                    "content",
                )
            }
            identity["id"] = str(identity["id"])
            identity["symbols"] = sorted(set(article["symbols"]))
            key = sha256(encoded(identity)).hexdigest()
            path = directory / "versions" / (key + ".json")
            if not path.exists():
                write_new(
                    path, encoded(dict(version_sha256=key, article=article, **ref))
                )
            version_ids.add(key)
        token = payload["next_page_token"]
        if token is None:
            return page, version_ids
        if not isinstance(token, str) or not token or token in seen_tokens:
            raise ValueError("Invalid or repeated Alpaca pagination cursor")
        seen_tokens.add(token)
        query["page_token"] = token


def assess_versions(directory, model, clock):
    hashes = {
        f.name: sha256(f.read_bytes()).hexdigest()
        for f in [
            Path(__file__),
            *(
                RESEARCH / (module + ".py")
                for module in (
                    "event_extraction",
                    "intraday_event_status",
                    "intraday_headline_tone",
                    "sentiment_model",
                )
            ),
        ]
    }
    # Dynamic ONNX quantization can give a different result when other texts
    # share a batch. A fresh observation is always inferred on its own.
    spec = dict(
        model=model.metadata,
        code_sha256=hashes,
        inference_batch_size=1,
        schema_version=1,
    )
    pipeline = sha256(encoded(spec)).hexdigest()
    scores = directory / "scores" / pipeline
    scores.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest = scores / "pipeline.json"
    if not manifest.exists():
        write_new(manifest, encoded(spec))
    counts = Counter()
    # A failed inference run can be retried after the original story ages out of the query.
    for path in sorted((directory / "versions").glob("*.json")):
        output = scores / path.name
        if output.exists():
            continue
        version = json.loads(path.read_bytes())
        raw = version["article"]
        headline = " ".join(raw["headline"].split())
        row = {
            **raw,
            "id": str(raw["id"]),
            "headline": headline[:768],
            "headline_truncated": len(headline) > 768,
            "actual_received_at": version["actual_received_at"],
        }
        tags = sorted(set(raw["symbols"]) & set(UNIVERSE))
        states = {s: event_status(row, s) for s in tags}
        review = {
            k: row.get(k)
            for k in ("id", "created_at", "updated_at", "actual_received_at", "source")
        }
        review.update(
            version_sha256=version["version_sha256"],
            symbols=tags,
            pipeline_sha256=pipeline,
            model_sha256=model.metadata["model_sha256"],
            model_revision=model.metadata["revision"],
            event_status_by_symbol=states,
            source_run=version["run"],
            source_page=version["page"],
            response_sha256=version["response_sha256"],
        )
        try:
            created, updated, received = map(
                _parse_timestamp,
                (row["created_at"], row["updated_at"], row["actual_received_at"]),
            )
            valid_time = created <= updated <= received
        except (KeyError, RuntimeError, ValueError):
            valid_time = False
        clause, meta, reason = (
            prepare(row) if valid_time else (None, None, "invalid_vendor_clock")
        )
        if reason:
            review.update(status="excluded", reason=reason, scored_at=None)
            if len(tags) == 1:
                review.update(symbol=tags[0], event_status=states[tags[0]])
        else:
            (prediction,) = score_prepared(model, [(clause, meta)])
            review.update(
                **prediction,
                status="scored",
                event_status=states[prediction["symbol"]],
                scored_at=clock().isoformat(),
            )
        review["reviewed_at"] = clock().isoformat()
        write_new(output, encoded(review))
        counts[review["status"]] += 1
    return pipeline, dict(counts)


def capture(
    directory, snapshot, *, session, credential_loader=_local_credentials, clock=utc_now
):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in ("runs", "versions"):
        (directory / folder).mkdir(mode=0o700, exist_ok=True)
    with (directory / ".capture.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        end = clock()
        run = directory / "runs" / (end.strftime("%Y%m%dT%H%M%S%fZ-") + uuid4().hex[:8])
        run.mkdir(mode=0o700)
        key, secret = credential_loader()
        try:
            pages, keys = fetch_pages(
                directory,
                run,
                session,
                {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
                end,
                clock,
            )
            pipeline, counts = assess_versions(
                directory, load_pinned_model(snapshot), clock
            )
            result = dict(
                run=run.name,
                pages=pages,
                observed_versions=len(keys),
                version_sha256=sorted(keys),
                newly_reviewed=counts,
                pipeline_sha256=pipeline,
                pagination_complete=True,
                completed_at=clock().isoformat(),
            )
            write_new(run / "complete.json", encoded(result))
            return result
        except Exception as exc:
            write_new(
                run / "failed.json",
                encoded(
                    dict(error_type=type(exc).__name__, failed_at=clock().isoformat())
                ),
            )
            raise


if __name__ == "__main__":
    import requests

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument(
        "--snapshot", type=Path, help="Offline pinned FinBERT snapshot directory"
    )
    args = parser.parse_args()
    snapshot = args.snapshot or args.archive / "weights" / MODEL_REVISION
    with requests.Session() as session:
        receipt = capture(args.archive, snapshot, session=session)
    print(
        json.dumps(
            {k: v for k, v in receipt.items() if k != "version_sha256"}, indent=2
        )
    )
