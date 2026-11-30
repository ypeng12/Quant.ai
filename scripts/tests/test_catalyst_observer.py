from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "backend")]
from observed_catalysts import observed_versions  # noqa: E402
from app.research.catalyst_clock import session_catalysts  # noqa: E402


def test_captured_receipt_and_first_classifier_completion_are_retained(tmp_path):
    article = dict(
        id=9,
        headline="Nvidia reports quarterly results",
        summary="",
        symbols=["NVDA"],
        created_at="2026-11-20T13:30:00Z",
        updated_at="2026-11-20T13:30:00Z",
    )
    received = "2026-11-20T14:00:00Z"
    version = "a" * 64
    run = "sample"
    raw = json.dumps(dict(news=[article])).encode()
    raw_sha = sha256(raw).hexdigest()
    directory = tmp_path / "runs" / run
    directory.mkdir(parents=True)
    (tmp_path / "versions").mkdir()
    (directory / "page-0001.json").write_bytes(raw)
    receipt = dict(
        actual_received_at=received,
        response_sha256=raw_sha,
        run=run,
        page=1,
        http_status=200,
    )
    (directory / "page-0001-receipt.json").write_text(json.dumps(receipt))
    source = tmp_path / "versions" / (version + ".json")
    source.write_text(
        json.dumps(dict(article=article, version_sha256=version, **receipt))
    )
    classified = datetime(2026, 11, 20, 14, 43, tzinfo=timezone.utc)
    pipeline, rows = observed_versions(tmp_path, now=lambda: classified)
    assert rows[0]["classified_at"] == classified.isoformat()
    assert rows[0]["actual_received_at"] == received
    assert session_catalysts(rows, date(2026, 11, 20), 1) == []
    assert observed_versions(
        tmp_path, now=lambda: pytest.fail("reran classification")
    ) == (pipeline, rows)
    source.write_text(source.read_text() + " ")
    with pytest.raises(ValueError, match="no longer matches"):
        observed_versions(tmp_path)


def test_one_shot_refresh_paginates_and_keeps_receipt_when_run_again(tmp_path):
    from datetime import timedelta
    from unittest.mock import MagicMock
    from observed_catalysts import refresh_catalysts

    stamp = datetime(2026, 11, 20, 14, 45, tzinfo=timezone.utc)

    def tick():
        nonlocal stamp
        stamp += timedelta(seconds=1)
        return stamp

    def page(ident, cursor):
        article = dict(
            id=ident,
            headline="Nvidia reports quarterly earnings",
            symbols=["NVDA"],
            summary="",
            created_at="2026-11-20T14:20:00Z",
            updated_at="2026-11-20T14:20:00Z",
        )
        response = MagicMock()
        response.status_code = 200
        response.content = json.dumps(
            dict(news=[article], next_page_token=cursor)
        ).encode()
        response.__enter__.return_value = response
        return response

    session = MagicMock()
    session.get.side_effect = [
        page(1, "second"),
        page(2, None),
        page(1, "second"),
        page(2, None),
    ]
    kwargs = dict(credential_loader=lambda: ("fixture", "fixture"), clock=tick)
    r1 = refresh_catalysts(tmp_path, session, **kwargs)
    pipeline, before = observed_versions(tmp_path)
    r2 = refresh_catalysts(tmp_path, session, **kwargs)
    assert r1["run"] != r2["run"] and (r1["pages"], r2["observed_versions"]) == (2, 2)
    assert r1["pipeline_sha256"] == pipeline == r2["pipeline_sha256"]
    receipt = json.loads(
        (tmp_path / "runs" / r1["run"] / "catalysts_complete.json").read_bytes()
    )
    assert receipt["pagination_complete"] and len(receipt["version_sha256"]) == 2
    assert all(v["classified_at"] >= v["actual_received_at"] for v in before)
    assert observed_versions(tmp_path) == (pipeline, before)
    assert session_catalysts(before, date(2026, 11, 20), 1) == []
