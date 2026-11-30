from datetime import timedelta

from scripts.research_opening_sentiment import (
    ToneHistory,
    allowed,
    calibration,
    instant,
    label_events,
)


def tone(ident, utc_time, *, neutral=False):
    return dict(
        id=ident,
        symbol="NVDA",
        created_at=utc_time,
        updated_at=utc_time,
        actual_received_at="2026-11-20T22:00:00Z",
        scored_at="2026-11-20T22:00:01Z",
        positive=0.2 if neutral else 0.85,
        negative=0.1,
        neutral=0.7 if neutral else 0.05,
        score=0.1 if neutral else 0.75,
        text_hash=ident,
    )


def test_vendor_versions_neutral_replacement_and_observed_clock():
    first = tone("a", "2026-11-20T14:30:00Z")
    second = tone("b", "2026-11-20T14:36:00Z", neutral=True)
    updated = {**first, "id": "c", "updated_at": "2026-11-20T20:00:00Z"}
    h = ToneHistory([first, second, updated], 5, "vendor")
    assert h.latest("NVDA", instant(first["created_at"]) + timedelta(minutes=4)) is None
    assert h.latest("NVDA", instant("2026-11-20T14:35:00Z"))["id"] == "a"
    assert h.latest("NVDA", instant("2026-11-20T14:41:00Z"))["sign"] == 0
    assert h.latest("NVDA", instant("2026-11-20T21:00:00Z")) is None
    assert (
        ToneHistory([first], 5, "received").latest(
            "NVDA", instant("2026-11-20T15:00:00Z")
        )
        is None
    )


def test_benchmark_horizon_duplicate_slot_and_overlapping_labels():
    day = "2026-11-20"
    rows = [
        tone("a", "2026-11-20T14:25:00Z"),
        tone("b", "2026-11-20T14:25:00Z"),
        tone("overlap", "2026-11-20T14:30:00Z"),
        tone("new", "2026-11-20T14:55:00Z"),
    ]
    bars = {i: (100 + i, 101 + i, 99 + i, 100 + i, 100) for i in range(78)}
    labels = label_events(
        ToneHistory(rows, 5, "vendor"),
        {day: ({"NVDA": bars}, {})},
        {day: {str(i): 100 + i / 2 for i in range(78)}},
    )
    assert [(r["id"], r["slot"]) for r in labels] == [("b", 0), ("new", 6)]
    assert abs(labels[0]["excess"] - 0.03) < 1e-12
    assert calibration(labels, day) == {}
    assert allowed("veto_opposed", 1, 0, None)
    assert not allowed("veto_opposed", -1, 1, None)
    assert allowed("calibrated_veto", -1, 1, None)
    assert not allowed("calibrated_veto", -1, 1, 0.0003)


def test_observed_revision_retires_score_and_pending_news_only_flags_review(tmp_path):
    import hashlib
    import json
    from scripts.observed_opening_sentiment import (
        PINNED_MODEL_SHA,
        load_observations,
        observed_decision,
    )

    manifest = json.dumps({"model": {"model_sha256": PINNED_MODEL_SHA}}).encode()
    pipeline = hashlib.sha256(manifest).hexdigest()
    archive = tmp_path / "scores" / pipeline
    archive.mkdir(parents=True)
    (archive / "pipeline.json").write_bytes(manifest)

    def put(article, version, minute, review_minute, status, event=None):
        version_key = hashlib.sha256(version.encode()).hexdigest()

        def clock(value):
            return f"2026-11-20T14:{value:02d}:00Z"

        row = dict(
            tone(article, clock(25)),
            model_sha256=PINNED_MODEL_SHA,
            pipeline_sha256=pipeline,
            version_sha256=version_key,
            symbols=["NVDA"],
            actual_received_at=clock(minute),
            updated_at=clock(minute),
            status=status,
            scored_at=clock(review_minute) if status == "scored" else None,
            reviewed_at=clock(review_minute),
            event_status_by_symbol={"NVDA": event},
        )
        (archive / (version_key + ".json")).write_text(json.dumps(row))

    put("news", "v1", 30, 31, "scored")
    put("news", "v2", 34, 36, "excluded", "regulatory_inquiry")
    put("talks", "v1another", 37, 38, "scored", "pending_transaction")
    raw_dir = tmp_path / "versions"
    raw_dir.mkdir()
    raw_version = hashlib.sha256(b"unscored revision").hexdigest()
    raw_record = dict(
        version_sha256=raw_version,
        actual_received_at="2026-11-20T14:40:00Z",
        article=dict(
            id="talks",
            symbols=["NVDA"],
            created_at="2026-11-20T14:25:00Z",
            updated_at="2026-11-20T14:39:00Z",
        ),
    )
    (raw_dir / (raw_version + ".json")).write_text(json.dumps(raw_record))
    versions = load_observations(archive)

    def at(value):
        return observed_decision(versions, "NVDA", instant("2026-11-20T" + value + "Z"))

    assert at("14:30:59")["source_id"] is None
    assert at("14:33:00")["effective_tone"] == 1
    assert at("14:34:00")["source_id"] is None
    assert at("14:35:59")["review_events"] == []
    assert at("14:36:00")["review_events"][0]["event_status"] == "regulatory_inquiry"
    assert at("14:38:00")["tone_sign"] == 1 and at("14:38:00")["effective_tone"] == 0
    assert at("14:40:00")["source_id"] is None
    assert at("18:25:01")["review_events"] == [] and at("18:25:01")["source_id"] is None
