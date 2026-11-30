from math import isclose

import pytest

from backend.app.research.catalyst_intraday import run_catalyst_day
from backend.app.research.catalyst_reentry import run_catalyst_reentry_day
from backend.app.research.opening_press import COMMON


def bar(op, close):
    return op, max(op, close), min(op, close), close, 100


def setup(sign=1):
    market = {slot: bar(100, 100) for slot in range(78)}
    bars = {s: dict(market) for s in COMMON}
    ratios = dict(NVDA=0.1, SNDK=1.1, TSLA=1.2)
    event = dict(
        id="observed",
        event_type="financial_disclosure",
        direction=0,
        symbol="NVDA",
        available_slot=0,
        expires_slot=77,
    )
    path = [
        (100, 101),
        (101, 102),
        (102, 103),
        (103, 104),
        (104, 104.2),
        (104, 100.8),
        (100.5, 100.5),
    ]
    for i, (op, cl) in enumerate(path):
        bars["NVDA"][i] = bar(op, cl)
    for s in ("TSLA", "SNDK"):
        for i in range(78):
            # Both stocks trend in the same direction during the opening range.
            opening = 100
            closing = 100 + (1 if i == 2 else 0)
            if i >= (5 if s == "TSLA" else 6):
                opening, closing = (101.2 + i / 10, 103 + i / 10)
            bars[s][i] = bar(100 + sign * (opening - 100), 100 + sign * (closing - 100))
    return bars, ratios, market, [event]


@pytest.mark.parametrize("sign", [-1, 1])
def test_release_uses_next_open_and_missed_signal_is_permanently_skipped(sign):
    bars, ratios, spy, facts = setup(sign)

    def replay(cutoff):
        known = {
            s: {i: b for i, b in t.items() if i <= cutoff} for s, t in bars.items()
        }
        return run_catalyst_reentry_day(
            known,
            ratios,
            {i: b for i, b in spy.items() if i <= cutoff},
            facts,
            as_of_slot=cutoff,
            cost_bps=5,
        )

    before = replay(5)
    assert (
        "release_slot" not in before
        and before["pending"][0]["reason"] == "event_midpoint_failed"
    )
    closed = replay(6)
    assert closed["release_slot"] == 6 and not closed["positions"]
    assert (
        closed["pending"][0]["symbol"] == "SNDK"
        and closed["pending"][0]["signal_slot"] == 6
    )
    after = replay(7)
    assert (
        list(after["positions"]) == ["SNDK"] and after["positions"]["SNDK"] * sign > 0
    )
    full = replay(77)
    assert full["state"] == "complete" and not full["positions"] and not full["pending"]
    assert not any(e["symbol"] == "TSLA" for e in full["events"])
    assert any(
        e["sleeve"] == "press" and e["action"] == "entry" for e in full["events"]
    )
    assert [e for e in full["events"] if e["slot"] <= 7] == after["events"]
    assert [m for m in full["marks"] if m["slot"] <= 7] == after["marks"]
    assert len(set(m["slot"] for m in full["marks"])) == len(full["marks"])
    assert isclose(
        full["net_pnl"],
        sum(-e["signed_shares"] * e["price"] - e["cost"] for e in full["events"]),
        abs_tol=1e-7,
    )
    assert isclose(
        full["net_pnl"],
        full["catalyst_net_pnl"] + full["post_release_core_net"],
        abs_tol=1e-7,
    )


def test_unreleased_or_no_catalyst_returns_exact_v1_path():
    bars, ratios, spy, facts = setup()
    for events, slot in [([], 77), (facts, 4)]:
        first = run_catalyst_day(bars, ratios, spy, events, as_of_slot=slot)
        second = run_catalyst_reentry_day(bars, ratios, spy, events, as_of_slot=slot)
        assert second.pop("strategy_id") != first.pop("strategy_id")
        assert second == first


@pytest.mark.parametrize("start, releases", [(9, True), (10, False)])
def test_last_opening_signal_is_inclusive_and_later_cash_stays_idle(start, releases):
    bars, _, spy, facts = setup()
    ratios = {s: 0.5 for s in COMMON}
    facts[0]["available_slot"] = start
    for i in range(78):
        opening = 100 + max(0, i - start)
        close = opening + (1 if i >= start else 0)
        bars["NVDA"][i] = bar(opening, close)
    result = run_catalyst_reentry_day(bars, ratios, spy, facts)
    exit_slot = max(e["slot"] for e in result["events"])
    assert exit_slot == start + 14
    assert ("release_slot" in result) == releases
    assert not result["core_used"]


def test_settled_event_mark_is_kept_when_the_core_has_no_opening_ratios():
    bars, _, spy, facts = setup()
    result = run_catalyst_reentry_day(bars, {}, spy, facts, as_of_slot=6)
    assert result["state"] == "unavailable" and result["net_pnl"] is None
    assert result["marks"][-1]["slot"] == result["release_slot"] == 6
    assert result["marks"][-1]["equity"] == result["released_equity"]
