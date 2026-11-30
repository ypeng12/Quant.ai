from datetime import date
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "backend"))
from participation_history import historical_activity_medians, prior_full_sessions


def test_same_clock_baseline_uses_only_the_expected_fourteen_sessions(tmp_path):
    day = date(2026, 11, 20)
    prior = prior_full_sessions(day)
    calls = []

    def fetch(previous):
        calls.append(previous)
        volume = 1 + prior.index(previous)
        # NVDA lacks only the first candle on one date. Its overlapping windows are unknown.
        return {
            symbol: {slot: (2, 2, 2, 2, volume) for slot in range(5)
                     if (symbol, previous, slot) != ("NVDA", prior[0], 0)}
            for symbol in ("NVDA", "SNDK", "TSLA")
        }

    mids, info = historical_activity_medians(day, prior, [tmp_path], fetch_missing=fetch)
    assert calls == list(prior) and not info["missing_sessions"]
    assert mids["TSLA", 1] == 2 * 2 * 7.5
    assert mids["TSLA", 2] == mids["NVDA", 3] == 3 * 2 * 7.5
    assert ("NVDA", 2) not in mids and ("NVDA", 0) not in mids
    with pytest.raises(ValueError, match="preceding"):
        historical_activity_medians(day, [*prior[1:], day.isoformat()], [tmp_path])
    mids, info = historical_activity_medians(day, prior, [tmp_path])
    assert not mids and info["missing_sessions"] == list(prior)
