from datetime import date, datetime
import gzip
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frozen_close_ledger as close


def test_early_close_waits_for_delay_then_seals_once_and_labels_backfill(tmp_path):
    def record(day, archive):
        calls.append(day)
        return {"date": str(day)}

    calls = []
    day = date(2026, 11, 27)
    installed = "2026-11-25T16:00:00-05:00"
    (tmp_path / "installation.json").write_text(json.dumps(dict(
        installed_at=installed, selected_at=installed, selected_arm="base",
        selection_sha256="selection", protocol_sha256="protocol", release="release", archive="archive")))
    close.tick(tmp_path, datetime.fromisoformat("2026-11-27T13:15:59-05:00"), replay=day, capture=record)
    assert calls == []
    after = datetime.fromisoformat("2026-11-27T13:16:00-05:00")
    close.tick(tmp_path, after, replay=day, capture=record)
    copy = tmp_path / "replays/2026-11-27.json.gz"
    original = copy.read_bytes()
    assert json.loads(gzip.decompress(original))["kind"] == "historical_replay"
    close.tick(tmp_path, after, replay=day, capture=record)
    assert copy.read_bytes() == original and calls == [day]
    close.tick(tmp_path, after, capture=record)
    sealed = json.loads(gzip.decompress((tmp_path / "sealed/2026-11-27.json.gz").read_bytes()))
    assert sealed["kind"] == "prospective_frozen_postclose_replay"
    assert calls == [day, day]
    actual_status = json.loads((tmp_path / "status-2026-11-27.json").read_bytes())
    archived_status = json.loads((tmp_path / "replays/status-2026-11-27.json").read_bytes())
    assert actual_status["kind"] == "prospective_frozen_postclose_replay"
    assert archived_status["kind"] == "historical_replay"
    assert actual_status["sha256"] != archived_status["sha256"]
    assert close.observation_kind(day, after, after, datetime.fromisoformat(installed)) == "historical_replay"
    assert close.observation_kind(day, after, datetime.fromisoformat(installed), after) == "historical_replay"
    close.tick(tmp_path, after, replay=date(2026, 11, 26), capture=record)
    assert calls == [day, day]


def test_incomplete_session_retries_without_zero_or_duplicate(tmp_path):
    day = date(2026, 11, 30)
    selected = "2026-11-30T15:16:00-05:00"
    (tmp_path / "installation.json").write_text(json.dumps(dict(
        installed_at=selected, selected_at=selected, selected_arm="base",
        selection_sha256="s", protocol_sha256="p", release="r", archive="archive")))
    def missing(day, archive):
        raise ValueError("Missing bar")
    after = datetime.fromisoformat("2026-11-30T16:16:00-05:00")
    with pytest.raises(ValueError, match="Missing bar"):
        close.tick(tmp_path, after, capture=missing)
    assert list((tmp_path / "sealed").iterdir()) == []
    close.tick(tmp_path, after, capture=missing)
    assert json.loads((tmp_path / "status-2026-11-30.json").read_bytes())["state"] == "retry"
    close.tick(tmp_path, after + close.timedelta(minutes=6), capture=lambda d, a: {"date": str(d)})
    data = json.loads(gzip.decompress((tmp_path / "sealed/2026-11-30.json.gz").read_bytes()))
    assert data["kind"] == "freeze_during_session"
    assert close.observation_kind(day, after + close.timedelta(days=1), after, after) == "late_catchup_replay"


def test_historical_failure_never_blocks_official_seal(tmp_path):
    when = datetime.fromisoformat("2026-11-30T16:16:00-05:00")
    registration = "2026-11-30T08:59:00-05:00"
    (tmp_path / "installation.json").write_text(json.dumps(dict(
        installed_at=registration, selected_at=registration, selected_arm="base",
        selection_sha256="s", protocol_sha256="p", release="r", archive="archive")))
    def fail(day, archive):
        raise ValueError("Historical provider error")
    with pytest.raises(ValueError, match="Historical provider error"):
        close.tick(tmp_path, when, replay=when.date(), capture=fail)
    close.tick(tmp_path, when, capture=lambda day, archive: {"date": str(day)})
    sealed_status = (tmp_path / "status-2026-11-30.json").read_bytes()
    assert json.loads(sealed_status)["kind"] == "prospective_frozen_postclose_replay"
    close.tick(tmp_path, when, replay=when.date(), capture=lambda day, archive: {"date": str(day)})
    assert (tmp_path / "status-2026-11-30.json").read_bytes() == sealed_status


def test_actual_minute_receipts_distinguish_missing_failed_and_unverified_sources(tmp_path):
    date_str = "2026-11-30"
    day = date.fromisoformat(date_str)
    finish = datetime.fromisoformat(date_str + "T04:03:00-05:00")
    absent = close.news_coverage(tmp_path, day, finish)
    assert absent["providers"]["alpaca"]["state"] == "unknown"
    directory = tmp_path / date_str
    directory.mkdir()
    def event(minute, valid=True):
        return dict(state="complete", started_at=f"{date_str}T09:{minute}:00+00:00",
                    finished_at=f"{date_str}T09:{minute}:04+00:00",
                    receipt=dict(pagination_complete=valid, tone_pipeline=close.TONE, event_pipeline=close.EVENT))
    for minute, valid in (("00", True), ("01", False)):
        (directory / ("09" + minute + ".json")).write_text(json.dumps(dict(
            session=date_str, providers=dict(alpaca=event(minute, valid), issuer_rss=dict(state="failed")))))
    coverage = close.news_coverage(tmp_path, day, finish)
    alpaca, issuer = (coverage["providers"][k] for k in ("alpaca", "issuer_rss"))
    assert coverage["required_minutes"] == 3 and coverage["operations_sha256"]
    assert [alpaca[k + "_minutes"] for k in ("complete", "unverifiable", "missing")] == [1, 1, 1]
    assert issuer["failed_minutes"] == 2 and issuer["missing_minutes"] == 1
    assert issuer["gaps_utc"][0]["end"] == f"{date_str}T09:02:00+00:00"
