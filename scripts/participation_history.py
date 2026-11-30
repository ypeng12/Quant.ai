"""Same-clock turnover in the fourteen full NYSE sessions before a decision."""

import gzip
import hashlib
import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import median

import exchange_calendars as xcals

import research_opening_activity as opening
from app.research.relative_strength_sizing import window_dollar_volume


@lru_cache(maxsize=512)
def prior_full_sessions(day):
    session = date.fromisoformat(str(day))
    calendar = xcals.get_calendar("XNYS")
    candidates = calendar.sessions_in_range(session - timedelta(days=45), session)
    full = [
        d.date().isoformat() for d in candidates
        if d.date() < session and calendar.session_close(d) - calendar.session_open(d)
        == timedelta(hours=6, minutes=30)
    ]
    if len(full) < 14:
        raise ValueError("Need fourteen preceding full NYSE sessions")
    return tuple(full[-14:])


def _turnover_windows(bars):
    return {
        (symbol, slot): window_dollar_volume(bars.get(symbol, {}), slot)
        for symbol in opening.COMMON for slot in range(1, 78)
    }


@lru_cache(maxsize=64)
def _archive_windows(path, day, mtime_ns, size):
    # Metadata is part of the cache key so replaced local sessions are re-read.
    raw = path.read_bytes()
    record = json.loads(gzip.decompress(raw))
    if (record.get("day"), record.get("feed"), record.get("adjustment")) != (day, "sip", "raw"):
        raise ValueError(f"Expected raw SIP session bars for {day}")
    bars = {s: opening.slots(record["bars"].get(s, []), day) for s in opening.COMMON}
    return _turnover_windows(bars), hashlib.sha256(raw).hexdigest()


def historical_activity_medians(day, history_days, session_dirs, *, fetch_missing=None):
    """A missing same-clock window suppresses that issuer's discretionary sizing only."""
    days = [str(d) for d in history_days]
    if tuple(days) != prior_full_sessions(str(day)):
        raise ValueError("Comparison requires the exact fourteen preceding full sessions")
    windows, sources, missing = [], {}, []
    for prior in days:
        paths = [Path(directory) / f"{prior}.json.gz" for directory in session_dirs]
        path = next((p for p in paths if p.is_file()), None)
        if path is not None:
            stat = path.stat()
            values, digest = _archive_windows(path, prior, stat.st_mtime_ns, stat.st_size)
            sources[prior] = {"file": str(path), "sha256": digest}
        elif fetch_missing is not None:
            values = _turnover_windows(fetch_missing(prior))
            sources[prior] = {"source": "Alpaca raw SIP request"}
        else:
            missing.append(prior)
            continue
        windows.append(values)
    medians = {}
    if len(windows) == 14:
        for key in windows[0]:
            sample = [w[key] for w in windows]
            if all(value is not None for value in sample):
                center = median(sample)
                if center > 0:
                    medians[key] = center
    return medians, {"prior_sessions": days, "sources": sources,
                     "missing_sessions": missing, "available_symbol_windows": len(medians)}
