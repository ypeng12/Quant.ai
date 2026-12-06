import json
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watchlist_news import panel_news_at


def test_first_receipt_revision_and_capture_completion_gate(tmp_path):
    start = datetime(2026, 11, 30, 15, tzinfo=UTC)

    def receipt(received, revision, direction):
        stamp = start + timedelta(minutes=received)
        directory = tmp_path / stamp.strftime("%Y%m%dT%H%M%S")
        directory.mkdir()
        record = {
            "id": "issuer-story",
            "version": str(revision),
            "created_at": start.isoformat(),
            "updated_at": (start + timedelta(minutes=revision)).isoformat(),
            "actual_received_at": stamp.isoformat(),
            "classified_at": (stamp + timedelta(seconds=1)).isoformat(),
            "assessments": {
                "NVDA": {"eligible": bool(direction), "direction": direction}
            },
        }
        raw = json.dumps([record]).encode()
        (directory / "projection.json").write_bytes(raw)
        (directory / "complete.json").write_text(
            json.dumps(
                {
                    "query": {"end": stamp.isoformat()},
                    "projection_sha256": sha256(raw).hexdigest(),
                    "completed_at": (stamp + timedelta(seconds=2)).isoformat(),
                }
            )
        )

    receipt(1, 0, 1)
    receipt(10, 8, 0)
    receipt(12, 0, 1)
    assert (
        panel_news_at(tmp_path, start + timedelta(minutes=1))[1]["complete_captures"]
        == 0
    )
    versions, _ = panel_news_at(tmp_path, start + timedelta(minutes=5))
    assert [v["direction"] for v in versions["NVDA"]] == [1]
    versions, _ = panel_news_at(tmp_path, start + timedelta(minutes=13))
    assert [v["direction"] for v in versions["NVDA"]] == [0]
