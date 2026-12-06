import numpy as np
import pandas as pd
import pytest

from scripts.research_retest_addon_dec1 import STEP, SYMBOLS, replay


def prepared(side, *, partial=False):
    start = pd.Timestamp("2026-11-27T17:25:00Z")
    grid = [(start + i * STEP, "2026-11-27", i == 6 and not partial) for i in range(7)]
    data = {s: np.full((7, 8), np.nan) for s in SYMBOLS}
    for array in data.values():
        array[:, :2] = 100.
    # Crossing and retest on slots 0/1, second retest on 2. First eligible fill is slot 2.
    offset = 2 if side > 0 else 5
    for k in (0, 1, 2):
        data["NVDA"][k, offset:offset+3] = [k, 0., side * 6.]
    data["NVDA"][2, 0] = 101.
    data["NVDA"][6, :2] = 103.
    return (grid, data, {s: 100. for s in SYMBOLS}), start


@pytest.mark.parametrize("side", [1, -1])
def test_next_open_cost_symmetry_and_early_close(side):
    market, at = prepared(side)
    fills = [(at, "NVDA", 20 * side, 100.)]
    for bps in (5, 15):
        _, marks, entries, fees = replay(market, fills, {}, bps)
        cost = 5 * (101 + 103) * bps / 10_000
        assert len(entries) == 1 and entries[0]["shares"] == side * 5
        assert pd.Timestamp(entries[0]["at"]) == at + 2 * STEP
        assert fees == pytest.approx(cost)
        assert marks[-1] == pytest.approx(5 * side * (103 - 101) - cost)


def test_flat_and_reentry_invalidates_old_crossing():
    market, at = prepared(1)
    fills = [(at, "NVDA", 20, 100), (at + STEP, "NVDA", -20, 100),
             (at + STEP + pd.Timedelta(seconds=1), "NVDA", 20, 100)]
    assert replay(market, fills, {}, 5)[2] == []


def test_stays_flat_if_confirming_bar_is_last_seen():
    market, at = prepared(1)
    grid, data, prior = market
    truncated = (grid[:2], {s:v[:2] for s,v in data.items()}, prior)
    assert replay(truncated, [(at, "NVDA", 20, 100)], {}, 5)[2] == []


def test_parent_exit_triggers_next_open_overlay_exit():
    market, at = prepared(1, partial=True)
    market[1]["NVDA"][4,0] = 102.
    fills = [(at, "NVDA", 20, 100.), (at + 3 * STEP, "NVDA", -20, 100.)]
    _, marks, entries, fees = replay(market, fills, {}, 5)
    assert len(entries) == 1 and fees == pytest.approx(5*(101+102)*.0005)
    assert marks[-1] == pytest.approx(5 * (102-101) - fees)


def test_partial_mark_reserves_unexecuted_exit_fee():
    market, at = prepared(1, partial=True)
    _, marks, entries, fees = replay(market, [(at, "NVDA", 20, 100)], {}, 5)
    assert len(entries) == 1 and fees == pytest.approx(5*(101+103)*.0005)
    assert marks[-1] == pytest.approx(5*(103-101)-fees)
