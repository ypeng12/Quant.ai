from math import isclose
import pytest

from backend.app.research.opportunity_events import run_expanded_event_day
from backend.app.research.opening_press import COMMON


def candle(op, cl):
    return op, max(op, cl), min(op, cl), cl, 100


def market():
    spy = {i: candle(100, 100) for i in range(78)}
    bars = {s: dict(spy) for s in (*COMMON, "AAPL", "META")}
    return bars, spy


def event(s="AAPL", begin=0, **kw):
    return dict(
        dict(
            id=s,
            symbol=s,
            available_slot=begin,
            expires_slot=77,
            direction=0,
            event_type="release",
        ),
        **kw,
    )


def test_shared_capital_prioritizes_core_exit_and_cannot_use_future_quotes():
    bars, spy = market()
    ratios = {s: 1.4 if s == "NVDA" else 0.1 for s in COMMON}
    for s, prices in {
        "AAPL": [
            (100, 100.7),
            (100.7, 101.2),
            (101.4, 102),
            (102, 102.8),
            (103, 103.1),
            (103, 99.8),
            (99, 100),
        ],
        "NVDA": [
            (100, 100.4),
            (100.4, 100.8),
            (100.8, 101),
            (101, 101.2),
            (101.3, 101.8),
            (101.8, 101.8),
            (101.8, 102),
        ],
    }.items():
        for i, (op, cl) in enumerate(prices):
            bars[s][i] = candle(op, cl)

    def calc(i, cut=False):
        subset = (
            {s: {k: v for k, v in tape.items() if k <= i} for s, tape in bars.items()}
            if cut
            else bars
        )
        return run_expanded_event_day(
            subset,
            ratios,
            {k: v for k, v in spy.items() if k <= i} if cut else spy,
            [],
            [event()],
            as_of_slot=i,
            equity=50000,
            cost_bps=5,
        )

    for k in (0, 1, 2, 3, 4, 5, 6, 77):
        assert calc(k) == calc(k, True)
    assert calc(1)["expansion_orders"][0]["action"] == "entry" and not calc(1)["events"]
    at4 = calc(4)
    new = [f for f in at4["events"] if f["slot"] == 4]
    assert [f["sleeve"] for f in new] == ["base", "issuer_add"]
    assert 0 < new[1]["signed_shares"] < 60
    assert at4["max_gross_after_entry"] <= 0.95
    final = calc(77)
    assert final["positions"] == {} and not final["expansion_orders"]
    assert isclose(
        sum(-f["price"] * f["signed_shares"] - f["cost"] for f in final["events"]),
        final["net_pnl"],
        abs_tol=1e-7,
    )


@pytest.mark.parametrize("side", [-1, 1])
def test_eligible_facts_can_trade_both_sides_and_trail_after_six_bars(side):
    bars, spy = market()
    for i in range(15):
        delta = i + 1 if i < 10 else 2
        start = max(i, 0) if i <= 10 else 2
        bars["AAPL"][i] = candle(100 + side * start, 100 + side * delta)
    opts = dict(equity=10000, cost_bps=5)
    result = run_expanded_event_day(
        bars, {s: 0 for s in COMMON}, spy, [], [event()], **opts
    )
    assert result["events"][0]["signed_shares"] * side > 0
    assert {f["slot"] for f in result["events"] if f["action"] == "exit"} == {11}
    for invalid in (
        event(direction=-side),
        event(cancel_slot=2),
        event(expires_slot=1),
    ):
        assert not run_expanded_event_day(
            bars, {s: 0 for s in COMMON}, spy, [], [invalid], **opts
        )["events"]
