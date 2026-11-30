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


def test_observer_refreshes_both_from_one_paginated_capture(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from functools import partial
    import observe_opening_activity as observer
    from observed_opening_sentiment import PINNED_MODEL_SHA, load_observations, observed_decision

    assert observer.DEFAULT_NEWS_ARCHIVE == capture.DEFAULT_ARCHIVE
    published = "2026-10-01T13:00:00Z"
    article = dict(id=2, headline="Nvidia announces a new chip", summary="",
                   symbols=["NVDA"], created_at=published, updated_at=published, source="example")
    pages = [{"news": [article], "next_page_token": "next"}, {"news": [], "next_page_token": None}]
    session = NewsSession(pages)
    monkeypatch.setattr(observer.requests, "Session", lambda: nullcontext(session))
    model = Model()
    model.metadata = {"revision": "fixture", "model_sha256": PINNED_MODEL_SHA}
    monkeypatch.setattr(capture, "load_pinned_model", lambda snapshot: model)
    start = datetime(2026, 10, 1, 14, tzinfo=timezone.utc)
    ticks = iter(start + timedelta(seconds=i) for i in range(30))
    monkeypatch.setattr(capture, "capture", partial(capture.capture,
                        clock=lambda: next(ticks), credential_loader=lambda: ("fixture", "fixture")))
    monkeypatch.setattr(sys, "argv", ["observer", "--date", "2026-10-01", "--as-of", "09:59",
                        "--refresh-sentiment", "--refresh-catalysts", "--catalyst-archive",
                        str(tmp_path), "--output", str(tmp_path / "result.json")])

    def observe(day, cutoff, history, equity, bps, report, press, exit_mode,
                scores, archive, compare, participation):
        rows = load_observations(scores)
        assert rows and observed_decision(rows, "NVDA", cutoff)["source_id"] is None
        assert observed_decision(rows, "NVDA", start + timedelta(minutes=1))["source_id"] == "2"
        assert scores == archive / "scores" / report["sentiment_refresh"]["pipeline_sha256"]
        report.update(state="observed", financial_sentiment={"state": "as_of"},
                      catalyst_intraday={"state": "as_of"})

    monkeypatch.setattr(observer, "observe", observe)
    assert observer.main() == 0
    result = json.loads((tmp_path / "result.json").read_text())
    first, second = result["sentiment_refresh"], result["news_refresh"]
    assert first["run"] == second["run"] and first["pages"] == second["pages"] == 2
    assert first["newly_reviewed"] == {"scored": 1}
    assert (tmp_path / "runs" / first["run"] / "catalysts_complete.json").is_file()
    assert len(list((tmp_path / "runs").iterdir())) == 1


def test_failed_sentiment_refresh_keeps_price_observation_and_fails_cli(tmp_path, monkeypatch):
    import observe_opening_activity as observer

    def missing_model(*args, **kwargs):
        raise ImportError("offline runtime missing")

    def prices(day, cutoff, history, equity, bps, report, press, mode, scores, *rest):
        assert scores is None
        report.update(state="observed", opening_press={"net_pnl": 24},
                      catalyst_intraday={"state": "as_of"})

    monkeypatch.setattr(capture, "capture", missing_model)
    monkeypatch.setattr(observer, "observe", prices)
    monkeypatch.setattr(sys, "argv", ["observer", "--date", "2026-10-01", "--as-of", "12:00",
                        "--refresh-sentiment", "--refresh-catalysts", "--catalyst-archive",
                        str(tmp_path), "--output", str(tmp_path / "result.json")])
    assert observer.main() == 1
    report = json.loads((tmp_path / "result.json").read_text())
    assert report["opening_press"]["net_pnl"] == 24
    assert report["sentiment_refresh"]["state"] == report["financial_sentiment"]["state"] == "unavailable"
    assert "offline runtime missing" in report["financial_sentiment"]["reason"]
    assert report["news_refresh"]["state"] == "unavailable"


def test_failed_catalyst_classification_keeps_successful_finbert_pipeline(tmp_path, monkeypatch):
    import observe_opening_activity as observer
    import observed_catalysts

    def scores(archive, snapshot, *, session):
        assert snapshot == archive / "weights" / capture.MODEL_REVISION
        return dict(run="fixture", pages=1, observed_versions=0, version_sha256=[],
                    pipeline_sha256="pipeline", newly_reviewed={}, pagination_complete=True)

    def invalid_receipt(*args):
        raise ValueError("archived news receipt mismatch")

    monkeypatch.setattr(capture, "capture", scores)
    monkeypatch.setattr(observed_catalysts, "classify_captured_run", invalid_receipt)
    report = {}
    pipeline = observer.refresh_news_inputs(report, tmp_path, sentiment=True, catalysts=True)
    assert pipeline == tmp_path / "scores" / "pipeline"
    assert report["sentiment_refresh"]["state"] == "complete"
    assert report["news_refresh"] == {"state": "unavailable", "reason": "archived news receipt mismatch"}


def test_existing_score_selection_conflicts_with_new_capture(monkeypatch):
    import observe_opening_activity as observer

    monkeypatch.setattr(sys, "argv", ["observer", "--date", "2026-10-01", "--as-of", "12:00",
                                      "--refresh-sentiment", "--sentiment-scores", "existing"])
    with pytest.raises(SystemExit) as exc:
        observer.main()
    assert exc.value.code == 2
