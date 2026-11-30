from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from scripts.capture_issuer_rss import classify_stored, observed_facts, record


def feed(title):
    return (f"<rss><channel><item><title>{title}</title><link>https://example.com/item</link>"
            "<pubDate>Mon, 23 Nov 2026 13:55:00 GMT</pubDate></item></channel></rss>").encode()


def test_seed_repeats_and_corrections_preserve_real_receipt(tmp_path):
    first = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)
    second = first + timedelta(minutes=1)
    third = second + timedelta(minutes=1)
    assert record(tmp_path, feed("Original"), first)["initial_inventory"]
    assert record(tmp_path, feed("Original"), second)["new_versions"] == 0
    assert record(tmp_path, feed("Correction"), third)["new_versions"] == 1
    with pytest.raises(ValueError, match="Conflicting"):
        record(tmp_path, feed("Conflict"), third)
    with pytest.raises(ValueError, match="Empty"):
        record(tmp_path, b"<rss/>", third)
    with sqlite3.connect(tmp_path / "nvidia.sqlite3") as db:
        assert db.execute("SELECT headline, first_received, initial_inventory FROM articles "
                          "ORDER BY first_received").fetchall() == [
            ("Original", first.isoformat(), 1), ("Correction", third.isoformat(), 0),
        ]
        assert db.execute("SELECT COUNT(*) FROM polls").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 2


def test_revision_hides_old_fact_until_new_classification_and_seed_never_trades(tmp_path):
    now = datetime(2026, 11, 23, 14, 0, tzinfo=timezone.utc)
    title = "NVIDIA Board Reinstates Jensen Huang as President, CEO and Board Director"
    assert observed_facts(tmp_path, now)[1]["status"] == "unavailable"
    record(tmp_path, feed(title), now)
    classify_stored(tmp_path, clock=lambda: now)
    assert observed_facts(tmp_path, now)[0] == []
    received, done = now + timedelta(minutes=1), now + timedelta(minutes=2)
    record(tmp_path, feed(title + "."), received)
    assert observed_facts(tmp_path, received)[0] == []
    classify_stored(tmp_path, clock=lambda: done)
    assert observed_facts(tmp_path, received)[0] == []
    facts, _ = observed_facts(tmp_path, done)
    assert [f["event_type"] for f in facts] == ["ceo_reinstatement"]
    assert facts[0]["classified_at"] == done
    correction = done + timedelta(minutes=1)
    record(tmp_path, feed("A different headline"), correction)
    assert observed_facts(tmp_path, correction)[0] == []
    assert observed_facts(tmp_path, done + timedelta(hours=5))[0] == []
