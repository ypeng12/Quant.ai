from datetime import datetime, timedelta, timezone

import pytest

from scripts.participation_news import (
    NewsTimeline,
    Version,
    _clause_key,
    build_observed_participation_news,
)


T = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)


def story(ident, at, *, text=None, sign=1, lag=0, symbol="NVDA", updated=None):
    stamp = updated or at
    return Version(
        str(ident),
        f"{ident}:{stamp.isoformat()}",
        stamp,
        stamp,
        at,
        symbol,
        _clause_key(text or "Issuer release " + str(ident)) if symbol else None,
        at + timedelta(minutes=lag) if sign is not None else None,
        0.8 * sign if sign is not None else None,
        sign or 0,
    )


def previous(count=10):
    return [story(i, T - timedelta(hours=24, minutes=count - i)) for i in range(count)]


def test_novelty_is_frozen_on_receipt_never_from_future_or_simultaneous_siblings():
    early, future = (
        story("launch", T, text="Company  Ａ acquires  X"),
        story("rewrite", T + timedelta(minutes=4), text="company a ACQUIRES x"),
    )
    simultaneous = story("twin", T, text="COMPANY A acquires x")
    base = NewsTimeline(previous() + [early], "vendor_proxy").card(T, "NVDA")
    tape = NewsTimeline(previous() + [early, future, simultaneous], "vendor_proxy")
    assert base["state"] == tape.card(T, "NVDA")["state"] == "fresh"
    assert base["prior_compared"] == 10
    copy = tape.card(future.received, "NVDA")
    assert (copy["state"], copy["sign"], copy["raw_sign"]) == ("repeated", 0, 1)
    assert copy["matched_prior_id"] in {"twin", "launch"}
    assert _clause_key("Actual 2.0") != _clause_key("Actual −2.0")


def test_only_ten_previous_distinct_same_issuer_and_auditable_no_coverage():
    now = story(11, T, text="Issuer release 0")
    assert (
        NewsTimeline(previous(11) + [now], "vendor_proxy").card(T, "NVDA")["state"]
        == "fresh"
    )
    assert (
        NewsTimeline(
            previous(9) + [story("other", T - timedelta(hours=2), symbol="TSLA"), now],
            "vendor_proxy",
        ).card(T, "NVDA")["state"]
        == "repeated"
    )
    assert (
        NewsTimeline(previous(9) + [story("new", T)], "vendor_proxy").card(T, "NVDA")[
            "state"
        ]
        == "insufficient_history"
    )
    assert NewsTimeline([], "observed").card(T, "NVDA")["state"] == "unknown_coverage"


def test_true_review_replacement_and_latest_neutral_no_stale_fallback():
    past = previous()
    current = story("a", T, sign=-1, lag=4)
    revision = story("a", T + timedelta(minutes=6), sign=None, symbol=None)
    neutral = story("b", T + timedelta(minutes=8), sign=0)
    tape = NewsTimeline(past + [current, revision, neutral], "observed")
    assert tape.card(T, "NVDA")["state"] == "no_eligible"
    assert tape.card(T + timedelta(minutes=4), "NVDA")["sign"] == -1
    assert tape.card(T + timedelta(minutes=6), "NVDA")["state"] == "no_eligible"
    assert tape.card(T + timedelta(minutes=8), "NVDA")["state"] == "neutral"
    assert (
        tape.card(T + timedelta(hours=4, minutes=9), "NVDA")["state"]
        == "unknown_coverage"
    )


def test_simultaneous_opposed_headlines_abstain_and_stale_version_never_replaces_new():
    tape = NewsTimeline(
        previous()
        + [
            story("a", T, sign=1),
            story("b", T, sign=-1),
            story(
                "a", T + timedelta(minutes=1), sign=-1, updated=T - timedelta(minutes=3)
            ),
        ],
        "observed",
    )
    assert tape.card(T + timedelta(minutes=1), "NVDA")["state"] == "conflict"
    assert tape.card(T, "NVDA")["conflicting_ids"] == ["a", "b"]


def test_missing_forward_directory_gives_only_completed_cards(tmp_path):
    cards, receipt = build_observed_participation_news(
        tmp_path / "missing", "2026-11-20", as_of_slot=1
    )
    assert len(cards) == 6 and {k[1] for k in cards} == {0, 1}
    assert {c["state"] for c in cards.values()} == {"unknown_coverage"}
    assert receipt["state"] == "missing_forward_archive"
    assert build_observed_participation_news(None, "2026-11-20", as_of_slot=-1)[0] == {}
    with pytest.raises(ValueError):
        build_observed_participation_news(None, "2026-11-20", as_of_slot=78)


def test_new_forward_pipeline_can_score_without_fixed_historical_files(tmp_path):
    from hashlib import sha256
    import json
    from scripts.participation_news import capture, observed

    raw_dir = tmp_path / "versions"
    raw_dir.mkdir()
    manifest = capture.encoded({"model": {"model_sha256": observed.PINNED_MODEL_SHA}})
    pipeline = sha256(manifest).hexdigest()
    score_dir = tmp_path / "scores" / pipeline
    score_dir.mkdir(parents=True)
    (score_dir / "pipeline.json").write_bytes(manifest)
    for i in range(11):
        arrival = (
            datetime(2026, 12, 1, 13, i, tzinfo=timezone.utc)
            if i < 10
            else datetime(2026, 12, 1, 14, 39, tzinfo=timezone.utc)
        )
        ready = arrival + timedelta(minutes=2)
        iso = arrival.isoformat()
        raw = dict(
            id=str(i),
            symbols=["NVDA"],
            created_at=iso,
            updated_at=iso,
            source="fixture",
            author=None,
            url=None,
            headline=f"Nvidia announces a new chip series {i}",
            summary="",
            content="",
        )
        key = sha256(capture.encoded(raw)).hexdigest()
        packet = dict(article=raw, version_sha256=key, actual_received_at=iso)
        (raw_dir / (key + ".json")).write_bytes(capture.encoded(packet))
        _, meta, error = capture.prepare(dict(raw, actual_received_at=iso))
        assert error is None
        score = dict(
            meta,
            symbols=raw["symbols"],
            version_sha256=key,
            pipeline_sha256=pipeline,
            model_sha256=observed.PINNED_MODEL_SHA,
            actual_received_at=iso,
            scored_at=ready.isoformat(),
            reviewed_at=ready.isoformat(),
            status="scored",
            score=0.8 if i == 10 else 0,
            positive=0.85 if i == 10 else 0.1,
            negative=0.05 if i == 10 else 0.1,
            neutral=0.1 if i == 10 else 0.8,
        )
        (score_dir / (key + ".json")).write_bytes(capture.encoded(score))
    cards, receipt = build_observed_participation_news(
        score_dir, "2026-12-01", as_of_slot=2
    )
    assert receipt["versions"] == 11
    assert (
        cards["NVDA", 1]["source_id"] == "9" and cards["NVDA", 1]["state"] == "neutral"
    )
    assert (cards["NVDA", 2]["source_id"], cards["NVDA", 2]["sign"]) == ("10", 1)
    packet["article"]["headline"] = "Nvidia announces a material correction"
    (raw_dir / (key + ".json")).write_text(json.dumps(packet))
    with pytest.raises(ValueError, match="source version"):
        build_observed_participation_news(score_dir, "2026-12-01", as_of_slot=2)
