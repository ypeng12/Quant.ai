import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import paper_close_review as review


def test_review_tracks_actual_official_dates_and_revisions(tmp_path, monkeypatch):
    class Clock(datetime):
        current = review.instant("2026-12-01T20:55:00Z")

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    pair = ("test-key", "test-secret")
    (tmp_path / "installation.json").write_text(json.dumps({
        "key_fingerprint": hashlib.sha256(pair[0].encode()).hexdigest(), "first_session": "2026-11-30"}))
    src = tmp_path / "shadow.json"
    src.write_text(json.dumps({"policy": "test", "checked_at": "2026-12-01T20:59:00Z",
                              "activated_at": "2026-12-01T15:40:00Z", "observations": []}))
    monkeypatch.setattr(review, "datetime", Clock)
    monkeypatch.setattr(review, "SUPPORT", tmp_path)
    monkeypatch.setattr(review, "SOURCES", {"news": src})
    monkeypatch.setattr(review, "credential_pair", lambda: pair)
    close = {"2026-11-27": review.instant("2026-11-27T18:00:00Z"),
             "2026-11-30": review.instant("2026-11-30T21:00:00Z"),
             "2026-12-01": review.instant("2026-12-01T21:00:00Z")}
    monkeypatch.setattr(review, "sessions", lambda *_: close)
    values = {"2026-11-27": Decimal("900.00"), "2026-11-30": Decimal("1000.00"),
              "2026-12-01": Decimal("1028.15")}
    requests = []
    def read_history(pair, begin, today):
        requests.append(begin)
        return {d: v for d, v in values.items() if begin.isoformat() <= d <= today.isoformat()}, []
    monkeypatch.setattr(review, "read_history", read_history)

    review.tick()
    status = lambda: json.loads((tmp_path / "status.json").read_bytes())["latest"]
    assert status()["session"] == "2026-11-30"
    assert status()["news_shadow"]["news"]["state"] == "before_shadow_activation"

    Clock.current = review.instant("2026-12-01T21:15:00Z")
    del values["2026-12-01"]  # Missing official close during delayed publication.
    review.tick()
    assert status()["session"] == "2026-12-01"
    assert status()["equity_change_usd"] is None
    assert status()["news_shadow"]["news"]["state"] == "awaiting_collector"

    snapshot = json.loads(src.read_bytes())
    snapshot["checked_at"] = "2026-12-01T21:06:00Z"
    src.write_text(json.dumps(snapshot))
    values["2026-12-01"] = Decimal("1028.15")
    review.tick()
    assert status()["equity_change_usd"] == "28.15"
    assert status()["news_shadow"]["news"]["state"] == "no_registration_in_ledger"
    values["2026-12-01"] -= Decimal("2.05")
    review.tick(scheduled=True)
    review.tick(scheduled=True)
    with sqlite3.connect(tmp_path / "review.sqlite3") as db:
        rows = db.execute("SELECT version,payload FROM revisions WHERE day='2026-12-01' ORDER BY version").fetchall()
    assert [json.loads(p)["equity_change_usd"] for _, p in rows] == [None, "28.15", "26.10"]
    assert (tmp_path / "scheduled_tick.json").is_file()

    mark = {"state": "missing_minute"}
    snapshot["observations"] = [{"session": "2026-12-01", "registered_at": "2026-12-01T18:00:05Z",
                                 "entry": "2026-12-01T18:01:00Z", "symbol": "TEST", "direction": 1,
                                 "outcomes": {"same_day": mark}}]
    src.write_text(json.dumps(snapshot))
    review.tick()
    with sqlite3.connect(tmp_path / "review.sqlite3") as db:
        day = "2026-12-01"
        last = "SELECT pending FROM revisions WHERE day=? ORDER BY version DESC LIMIT 1"
        assert db.execute(last, (day,)).fetchone() == (1,)
        # Simulate the old worker's final flag and a much later recorded close.
        db.execute("UPDATE revisions SET pending=0 WHERE day=?", (day,))
        late = "2027-01-04"
        close[late] = review.instant(late + "T21:00:00Z")
        values[late] = Decimal("950.00")
        historic = {"equity_change_usd": "1.00", "official_equity_usd": "950.00",
                    "prior_equity_usd": "949.00", "news_shadow": {}}
        db.execute("INSERT INTO revisions VALUES(?,1,?,0,?,'{}')", (late, late, json.dumps(historic)))
    Clock.current = review.instant(late + "T22:00:00Z")
    snapshot["checked_at"] = Clock.current.isoformat()
    mark["state"] = "missing_minute_final"
    src.write_text(json.dumps(snapshot))
    review.tick()
    assert requests[-1].isoformat() < day
    with sqlite3.connect(tmp_path / "review.sqlite3") as db:
        assert db.execute(last, (day,)).fetchone() == (0,)
        row = db.execute("SELECT payload FROM revisions WHERE day=? ORDER BY version DESC LIMIT 1", (day,)).fetchone()
        marks = json.loads(row[0])["news_shadow"]["news"]["observations"][0]["outcomes"]
        assert marks["same_day"]["state"] == "missing_minute_final"

def test_registration_must_precede_mark_inside_session():
    close = review.instant("2026-12-01T21:00:00Z")
    result = {"state": "scored", "returns": {"5": {"excess": 0.001}}}
    row = {"session": "2026-12-01", "registered_at": "2026-12-01T18:00:05Z",
           "entry": "2026-12-01T18:01:00Z", "direction": 1, "symbol": "NVDA",
           "outcomes": {"same_day": result}}
    src = {"checked_at": "2026-12-01T21:10:00Z", "activated_at": "2026-12-01T15:40:00Z",
           "observations": [row]}
    out = review.shadow_day(src, row["session"], close)
    assert out["observations"][0]["outcomes"]["same_day"] == result
    row["registered_at"] = row["entry"]
    with pytest.raises(ValueError, match="prospective"):
        review.shadow_day(src, row["session"], close)
