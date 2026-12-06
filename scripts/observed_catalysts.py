"""Classify actual local news versions once and expose their true completion times."""

from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from inspect import getsource
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from capture_opening_sentiment import (
    _local_credentials,
    encoded,
    fetch_pages,
    utc_now,
    write_new,
)
from app.research.catalyst_clock import evaluate_observed_session

RESEARCH = (
    Path(__file__).resolve().parents[1] / "research/financial_sentiment_using_prices"
)
sys.path.insert(0, str(RESEARCH))
from intraday_catalyst import classify_catalyst  # noqa: E402


def observed_versions(archive, *, now=lambda: datetime.now(timezone.utc)):
    archive = Path(archive)
    source = archive / "versions"
    if not source.is_dir() or not (archive / "runs").is_dir():
        raise ValueError("Expected a captured news archive with versions and runs")
    spec = {
        "schema": 1,
        "code_sha256": {
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in (
                RESEARCH / "intraday_catalyst.py",
                RESEARCH / "event_extraction.py",
            )
        },
    }
    spec["code_sha256"]["observed_versions"] = sha256(
        getsource(observed_versions).encode()
    ).hexdigest()
    pipeline = sha256(encoded(spec)).hexdigest()
    cache = archive / "catalyst_classifications" / pipeline
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    versions = []
    pages = {}
    with (cache / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (cache / "pipeline.json").exists():
            write_new(cache / "pipeline.json", encoded(spec))
        for path in sorted(source.glob("*.json")):
            blob = path.read_bytes()
            raw_sha = sha256(blob).hexdigest()
            output = cache / path.name
            if output.exists():
                record = json.loads(output.read_bytes())
                if (
                    record["raw_sha256"],
                    record["version_sha256"],
                    record["pipeline_sha256"],
                ) != (raw_sha, path.stem, pipeline):
                    raise ValueError(
                        "Archived source no longer matches its classification"
                    )
                versions.append(record)
                continue
            version = json.loads(blob)
            if (
                not re.fullmatch(r"[a-f0-9]{64}", path.stem)
                or path.stem != version["version_sha256"]
            ):
                raise ValueError("Unrecognized source version")
            run, page = version["run"], version["page"]
            if (
                Path(run).name != run
                or run in {".", ".."}
                or type(page) is not int
                or page < 1
            ):
                raise ValueError("Invalid capture reference")
            if (run, page) not in pages:
                directory = archive / "runs" / run
                page_name = f"page-{page:04d}"
                raw_page = (directory / (page_name + ".json")).read_bytes()
                receipt = json.loads(
                    (directory / (page_name + "-receipt.json")).read_bytes()
                )
                if (
                    receipt["response_sha256"],
                    receipt["http_status"],
                    receipt["run"],
                    receipt["page"],
                ) != (sha256(raw_page).hexdigest(), 200, run, page):
                    raise ValueError("News page does not match its capture receipt")
                pages[run, page] = receipt, json.loads(raw_page)["news"]
            receipt, articles = pages[run, page]
            raw = version["article"]
            if (
                raw not in articles
                or version["actual_received_at"] != receipt["actual_received_at"]
                or version["response_sha256"] != receipt["response_sha256"]
            ):
                raise ValueError(
                    "Article or first receipt differs from the captured response"
                )
            statuses = {
                s: classify_catalyst(raw, s)
                for s in sorted(set(raw["symbols"]) & {"NVDA", "SNDK", "TSLA"})
            }
            record = dict(
                id=str(raw["id"]),
                headline_hash=sha256(
                    " ".join(raw["headline"].casefold().split()).encode()
                ).hexdigest(),
                version_sha256=path.stem,
                pipeline_sha256=pipeline,
                raw_sha256=raw_sha,
                created_at=raw["created_at"],
                updated_at=raw["updated_at"],
                actual_received_at=receipt["actual_received_at"],
                assessments=statuses,
                classified_at=now().isoformat(),
            )
            write_new(output, encoded(record))
            versions.append(record)
    return pipeline, versions


def classify_captured_run(archive, run, pages, versions, *, clock=utc_now):
    """Classify an already captured news batch and persist its separate receipt."""
    pipeline, _ = observed_versions(archive, now=clock)
    request = json.loads((run / "request.json").read_bytes())
    receipt = dict(
        state="complete",
        run=run.name,
        through=request["query"]["end"],
        pages=pages,
        observed_versions=len(versions),
        pipeline_sha256=pipeline,
        pagination_complete=True,
        completed_at=clock().isoformat(),
    )
    write_new(
        run / "catalysts_complete.json",
        encoded({**receipt, "version_sha256": sorted(versions)}),
    )
    return receipt


def refresh_catalysts(
    archive, session, *, credential_loader=_local_credentials, clock=utc_now
):
    """Fetch the current four-hour window and finish classification before market replay."""
    archive = Path(archive)
    (archive / "runs").mkdir(mode=0o700, parents=True, exist_ok=True)
    (archive / "versions").mkdir(mode=0o700, exist_ok=True)
    with (archive / ".capture.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        end = clock()
        run = archive / "runs" / (end.strftime("%Y%m%dT%H%M%S%fZ-") + uuid4().hex[:8])
        run.mkdir(mode=0o700)
        try:
            key, secret = credential_loader()
            pages, versions = fetch_pages(
                archive,
                run,
                session,
                {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
                end,
                clock,
            )
            return classify_captured_run(archive, run, pages, versions, clock=clock)
        except Exception as exc:
            write_new(
                run / "catalysts_failed.json",
                encoded(
                    dict(error_type=type(exc).__name__, failed_at=clock().isoformat())
                ),
            )
            raise


def observed_catalyst_day(
    archive,
    day,
    bars,
    ratios,
    spy,
    terminal,
    equity,
    bps,
    *,
    compare_concentration=False,
    session_exit_slot=77,
):
    pipeline, versions = observed_versions(archive)
    result = evaluate_observed_session(
        bars,
        ratios,
        spy,
        versions,
        day,
        equity=equity,
        cost_bps=bps,
        as_of_slot=terminal,
        compare_concentration=compare_concentration,
        session_exit_slot=session_exit_slot,
    )
    return {
        **result,
        "pipeline_sha256": pipeline,
        "news_clock": "Actual first HTTP receipt and first completed catalyst classification",
        "coverage": "Captured windows only; gaps do not establish absence of news.",
    }
