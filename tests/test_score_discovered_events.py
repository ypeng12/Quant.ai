import gzip
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import score_discovered_events as shadow

ONE = timedelta(minutes=1)


def instant(day, clock):
    return datetime.fromisoformat(f"2026-11-{day}T{clock}+00:00")


@pytest.fixture
def archive(tmp_path):
    sessions = {}
    for day in ("24", "25", "27", "30"):
        end = instant(day, "22:00" if day == "27" else "21:00")
        if day != "27":
            end += timedelta(hours=4)
        sessions[f"2026-11-{day}"] = [
            instant(day, "09:00").isoformat(),
            end.isoformat(),
        ]
    for day in ("01", "02", "03", "04", "07"):
        sessions["2026-12-" + day] = [
            "2026-12-" + day + "T09:00:00+00:00",
            (
                datetime.fromisoformat("2026-12-" + day + "T21:00:00+00:00")
                + timedelta(hours=4)
            ).isoformat(),
        ]
    (tmp_path / "xnys_calendar.json").write_text(
        json.dumps(
            dict(sessions=sessions, **{"from": "2026-01-01", "through": "2027-01-01"})
        )
    )
    return tmp_path


def snapshot(archive, completed, end, *, symbol="AAPL", archive_copy=False):
    ident = "test:" + symbol
    event = {
        "symbol": symbol,
        "direction": -1,
        "id": ident,
        "identity": ident,
        "timely_for_intraday": True,
        "first_classified": (end - 6 * ONE).isoformat(),
        "review": {"state": "confirmed", "end": end.isoformat()},
    }
    top = {
        "symbol": symbol,
        "event_id": ident,
        "event_type": "guidance_lowered",
        "direction": -1,
        "price_window_end": end.isoformat(),
    }
    report = {
        "summary": {"completed_at": completed.isoformat(), "shortlist": [top]},
        "stocks": [{"symbol": symbol, "eligible": True, "events": [event]}],
    }
    body = json.dumps(report).encode()
    file = archive / "latest.json"
    file.write_bytes(body)
    os.utime(file, (completed.timestamp(), completed.timestamp()))
    if archive_copy:
        folder = archive / completed.date().isoformat()
        folder.mkdir(exist_ok=True)
        (folder / (completed.strftime("%H%M%S%f") + ".json.gz")).write_bytes(
            gzip.compress(body)
        )
    return report


def run(archive, now, reader=None):
    def unexpected(*a):
        raise AssertionError(f"Unexpected historical fetch: {a}")

    return shadow.record_and_score(
        archive, clock=lambda: now, fetch_minute=reader or unexpected
    )


def get(archive):
    return json.loads((archive / "shadow/latest.json").read_bytes())


def test_activation_missed_entry_and_repeated_snapshot_are_never_backfilled(archive):
    first = instant("25", "15:30:04")
    snapshot(archive, first, first - ONE)
    assert (
        run(archive, first + timedelta(seconds=1))["latest_reason"]
        == "opportunity_precedes_activation"
    )
    end, completed = instant("25", "15:35:00"), instant("25", "15:35:20")
    snapshot(archive, completed, end, archive_copy=True)
    assert (
        run(archive, instant("25", "15:36:02"))["latest_reason"]
        == "missed_original_entry"
    )
    snapshot(archive, instant("25", "15:37:05"), end)
    assert run(archive, instant("25", "15:37:06"))["registrations"] == 0
    assert run(archive, instant("26", "15:37:06"))["status"] == "outside_session"


def test_new_latest_snapshot_cannot_reprice_earlier_top_while_worker_offline(archive):
    run(archive, instant("25", "15:20:00"))
    end = instant("25", "15:30:00")
    snapshot(archive, instant("25", "15:31:10"), end, archive_copy=True)
    snapshot(archive, instant("25", "15:35:10"), end)
    assert (
        run(archive, instant("25", "15:35:12"))["latest_reason"]
        == "missed_original_entry"
    )


def test_holiday_early_close_sip_delay_idempotent_exits_and_matching_short(archive):
    run(archive, instant("25", "15:00:00"))
    moment = instant("25", "15:06:10")
    snapshot(archive, moment, instant("25", "15:06:00"))
    run(archive, moment + timedelta(seconds=1))
    observation = get(archive)["observations"][0]
    assert observation["entry"] == instant("25", "15:07:00").isoformat()
    assert (
        observation["exits"]["one_overnight"] == instant("27", "17:59:00").isoformat()
    )
    assert observation["exits"]["three_overnights"].startswith("2026-12-01T20:59")
    snapshot(archive, moment + ONE, moment, symbol="MSFT")
    assert run(archive, moment + ONE + timedelta(seconds=1))["registrations"] == 1
    assert run(archive, instant("25", "15:23:59"))["scored_outcomes"] == 0
    calls = []

    def reader(symbol, at, basis):
        calls.append((symbol, at, basis))
        return {
            "prices": {symbol: {"o": 100, "c": 90}, "SPY": {"o": 250, "c": 245}},
            "evidence": [],
        }

    run(archive, instant("25", "15:24"), reader)
    assert get(archive)["observations"][0]["outcomes"]["entry"]["state"] == "observed"
    run(archive, instant("25", "21:16"), reader)
    same = get(archive)["observations"][0]["outcomes"]["same_day"]
    assert same["returns"]["5"]["stock_net"] == pytest.approx(0.1 - 0.0005 * 1.9)
    assert same["returns"]["15"]["same_side_spy_net"] == pytest.approx(
        0.02 - 0.0015 * 1.98
    )
    assert same["returns"]["5"]["long_spy_net"] < 0
    old_count = len(calls)
    run(archive, instant("25", "21:17"), reader)
    assert len(calls) == old_count
    run(archive, instant("27", "18:16"), reader)
    assert (
        get(archive)["observations"][0]["outcomes"]["one_overnight"]["basis"] == "split"
    )
    run(archive, datetime.fromisoformat("2026-12-01T21:16:00+00:00"), reader)
    assert get(archive)["scored_outcomes"] == 3
    assert {x[0] for x in calls} == {"AAPL"}


def test_missing_spy_minute_never_uses_later_mark(archive):
    run(archive, instant("25", "15:00"))
    t = instant("25", "15:07:20")
    snapshot(archive, t, instant("25", "15:07:00"))
    run(archive, t + timedelta(seconds=1))

    def missing(s, when, basis):
        return {"prices": {s: {"o": 100, "c": 100}}, "evidence": []}

    run(archive, instant("25", "15:25"), missing)
    assert (
        get(archive)["observations"][0]["outcomes"]["entry"]["state"]
        == "missing_minute"
    )
    run(archive, instant("27", "16:00"), missing)
    marks = get(archive)["observations"][0]["outcomes"]
    assert all(m["state"] == "missing_minute_final" for m in marks.values())
    assert get(archive)["scored_outcomes"] == 0


def test_ranked_signal_committed_after_minute_boundary_is_declined(archive):
    run(archive, instant("25", "15:00"))
    t = instant("25", "15:07:58")
    snapshot(archive, t, instant("25", "15:07:00"))
    clock = iter([t, t, t, t + timedelta(seconds=2), t + timedelta(seconds=3)])
    result = shadow.record_and_score(archive, clock=lambda: next(clock))
    assert result["latest_reason"] == "missed_during_registration"
    assert result["registrations"] == 0
