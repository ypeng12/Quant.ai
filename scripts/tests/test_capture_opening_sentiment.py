"""Offline regressions for version identity and the real receipt clock."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capture_opening_sentiment as capture


class NewsSession:
    def __init__(self, pages):
        self.pages = iter(pages)

    def get(self, url, *, params, headers, timeout, allow_redirects):
        assert url == capture.BASE_URL + capture.NEWS_ROUTE and not allow_redirects
        assert params["include_content"] == "true"

        class Response:
            status_code = 200
            content = json.dumps(next(self.pages)).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        return Response()


class Model:
    metadata = {"revision": "fixture", "model_sha256": "fixture"}

    def predict(self, texts):
        (text,) = (
            texts  # A batched result can depend on the other headlines in the batch.
        )
        return [
            {
                "input_sha256": sha256(text.encode()).hexdigest(),
                "label": "neutral",
                "scores": {"positive": 0.2, "negative": 0.1, "neutral": 0.7},
                "input_tokens": 6,
                "truncated": False,
            }
        ]


def test_immutable_versions_receipts_and_singleton_scoring(tmp_path, monkeypatch):
    start = datetime(2026, 10, 1, 14, tzinfo=timezone.utc)
    ticks = iter(start + timedelta(seconds=i) for i in range(100))

    def clock():
        return next(ticks)

    monkeypatch.setattr(capture, "load_pinned_model", lambda snapshot: Model())

    def run(*pages):
        return capture.capture(
            tmp_path,
            None,
            session=NewsSession(pages),
            credential_loader=lambda: ("secret-key", "secret-value"),
            clock=clock,
        )

    def page(stories, token=None):
        return {"news": stories, "next_page_token": token}

    article = dict(
        id=2,
        headline="Nvidia announces a new chip",
        summary="",
        source="example",
        content="First version.",
        symbols=["NVDA"],
        created_at="2026-10-01T13:00:00Z",
        updated_at="2026-10-01T13:01:00Z",
    )
    first = run(page([article], "continue"), page([article]))
    assert first["pages"] == 2 and first["newly_reviewed"] == {"scored": 1}
    (key,) = first["version_sha256"]
    target = tmp_path / "scores" / first["pipeline_sha256"] / (key + ".json")
    initial = target.read_bytes()
    review = json.loads(initial)
    assert review["actual_received_at"] < review["scored_at"] <= review["reviewed_at"]
    raw = (tmp_path / "runs" / first["run"] / "page-0001.json").read_bytes()
    assert sha256(raw).hexdigest() == review["response_sha256"]
    assert article in json.loads(raw)["news"]
    assert not run(page([article]))["newly_reviewed"] and initial == target.read_bytes()
    revised = run(
        page(
            [
                {
                    **article,
                    "content": "Different version at the same provider timestamp.",
                }
            ]
        )
    )
    assert revised["version_sha256"] != [key] and revised["newly_reviewed"] == {
        "scored": 1
    }

    future = run(page([{**article, "updated_at": "2030-01-01T01:02:03Z"}]))
    excluded = json.loads(
        (target.parent / (future["version_sha256"][0] + ".json")).read_bytes()
    )
    assert (
        excluded["reason"] == "invalid_vendor_clock" and excluded["scored_at"] is None
    )
    with pytest.raises(ValueError, match="cursor"):
        run(page([article], "same"), page([article], "same"))
    assert len(list((tmp_path / "runs").glob("*/failed.json"))) == 1
    for artifact in tmp_path.rglob("*.json"):
        assert b"secret-value" not in artifact.read_bytes()
