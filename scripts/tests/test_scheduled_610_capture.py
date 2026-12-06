"""Regressions for time-zone scheduling, independent source failures and archive migration."""

from datetime import date, datetime, timedelta, timezone
import fcntl
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manage_610_capture as manager
import scheduled_610_capture as worker

UTC = timezone.utc


@pytest.fixture(scope='module')
def xnys():
    return worker.calendar_for(date(2026, 11, 30))


def test_window_and_half_day(xnys):
    for day, start, end in [(date(2026, 11, 30), 9, 1), (date(2026, 11, 27), 9, 22),
                            (date(2026, 8, 3), 8, 0)]:
        start_utc, end_utc = worker.session_bounds(day, xnys)
        assert (start_utc.hour, end_utc.hour) == (start, end)
        assert end_utc - start_utc == timedelta(hours=13 if day.day == 27 else 16)
    for closed in (date(2026, 11, 26), date(2026, 11, 28)):
        assert worker.session_bounds(closed, xnys) is None


def test_source_retry_skips_successes_and_reports_missing_minutes(tmp_path, xnys):
    start = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
    (tmp_path / 'installation.json').write_text(json.dumps({'installed_at': start.isoformat()}))
    called = []

    def ok(_):
        called.append('ok')
        return {'items': 1}

    def broken(_):
        called.append('broken')
        raise ValueError('private error body')

    collectors = {'issuer_rss': broken, 'alpaca': ok}
    assert worker.tick(tmp_path, start, calendar=xnys, collectors=collectors) == 1
    assert called == ['broken', 'ok']
    assert 'private error body' not in (tmp_path / 'last_attempt.json').read_text()
    h = worker.health(tmp_path, now=start + timedelta(minutes=3), calendar=xnys)
    assert h['latest_failure']['sources']['issuer_rss']['error_type'] == 'ValueError'
    assert h['provider_ticks']['alpaca']['complete'] == 1 and h['stale_in_active_window']
    collectors['issuer_rss'] = ok
    assert worker.tick(tmp_path, start, calendar=xnys, collectors=collectors) == 0
    assert worker.tick(tmp_path, start, calendar=xnys, collectors=collectors) == 0
    assert called == ['broken', 'ok', 'ok']
    h = worker.health(tmp_path, now=start + timedelta(minutes=4), calendar=xnys)
    assert h['missing_completed_minutes'] == 2
    assert h['missing_intervals_utc'] == [[(start + timedelta(minutes=1)).isoformat(),
                                          (start + timedelta(minutes=3)).isoformat()]]


def test_closed_and_busy_slots_do_not_collect(tmp_path, xnys):
    def unexpected(_):
        raise AssertionError('source was called')
    for iso in ('2026-11-27T22:00:00+00:00', '2026-11-26T16:00:00+00:00'):
        assert worker.tick(tmp_path, datetime.fromisoformat(iso), calendar=xnys, collectors={'only': unexpected}) == 0
    with (tmp_path / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert worker.tick(tmp_path, datetime(2026, 11, 30, 18, tzinfo=UTC), calendar=xnys,
                           collectors={'only': unexpected}) == 0
    assert not (tmp_path / 'last_attempt.json').exists()


def test_migration_verifies_and_preserves_original_and_retries(tmp_path):
    source = tmp_path / 'original'
    target = tmp_path / 'support/archive'
    target.parent.mkdir()
    for part in ('runs', 'weights'):
        (source / part).mkdir(parents=True)
        (source / part / 'fixture').write_bytes(b'61\x000')
    manager.migrate_archive(source, target)
    rec = json.loads((target.parent / 'archive_migration.json').read_bytes())
    assert source.resolve() == target and rec['files_verified'] == 3
    assert manager.byte_manifest(Path(rec['recovery_copy'])) == manager.byte_manifest(target)
    (source / 'runs/after').write_text('fresh')
    assert (target / 'runs/after').is_file()
    manager.migrate_archive(source, target)
    assert not (Path(rec['recovery_copy']) / 'runs/after').exists()


def test_invalid_clock_does_not_reject_whole_successful_poll():
    assert worker.latency('2026-11-30T20:00:00Z', '2026-11-30T19:59:59Z') == 1
    for earlier in [None, 'invalid', '2026-11-30T20:00:01Z']:
        assert worker.latency('2026-11-30T20:00:00Z', earlier) is None


def test_installed_window_avoids_a_cold_calendar_load_between_polls(tmp_path, xnys, monkeypatch):
    day = date(2026, 11, 30)
    monkeypatch.setattr(worker, 'calendar_for', lambda _: xnys)
    assert worker.calendar_window(tmp_path, day) == worker.session_bounds(day, xnys)

    def unexpected(_):
        raise AssertionError('unnecessary calendar rebuild')

    monkeypatch.setattr(worker, 'calendar_for', unexpected)
    assert worker.calendar_window(tmp_path, date(2026, 11, 26)) is None
    half_day = date(2026, 11, 27)
    assert worker.calendar_window(tmp_path, half_day) == worker.session_bounds(half_day, xnys)
