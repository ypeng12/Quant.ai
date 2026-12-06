from math import isclose

import pytest

from scripts.research_allocation_dec1 import choose, day_book, intents, summarize


def event(symbol, slot, side, action, sleeve="base"):
    return dict(symbol=symbol, slot=slot, signal_slot=slot-1, action=action,
                signed_shares=side, price=100., sleeve=sleeve)


def flat(price):
    return (price, price, price, price, 1_000)


def test_two_opposing_names_share_one_gross_limit_and_pay_each_side():
    prices = {s: {i: flat(100) for i in range(5)} for s in ("A", "B")}
    scheduled = {
        2: [event(s, 2, d, "entry") | dict(allowed=True, side=d, close=100.)
            for s, d in [("A", 1), ("B", -1)]],
        4: [event("A", 4, -1, "exit"), event("B", 4, 1, "exit")],
    }
    row = day_book(scheduled, prices, 1000, 10, "fixed_100", last=4)
    # Seven long and two short shares survive the post-fee whole-share checks.
    assert row["turnover"] == 1800
    assert row["long_entries"] == row["short_entries"] == 1
    assert row["fees"] == pytest.approx(1.8)
    assert row["net"] == pytest.approx(-1.8)
    assert .9 < row["max_gross_at_entry"] < 1
    assert row["fills"] == 4


def test_price_gap_does_not_expand_the_planned_share_count():
    bars = {i: flat(100) for i in range(4)}
    bars[2] = flat(50)
    scheduled = {2: [event("A", 2, 1, "entry") | dict(allowed=True, side=1, close=100.)],
                 3: [event("A", 3, -1, "exit")]}
    row = day_book(scheduled, {"A": bars}, 1000., 0, "fixed_100", last=3)
    assert row["net"] == 7 * 50


def test_press_requires_funded_base_and_range_target_uses_closed_bars():
    bars = {i: flat(100) for i in range(6)}
    bars[1] = (100., 105., 100., 103., 1000)
    spy = {i: flat(100) for i in range(6)}
    orders = [event("A", 2, 1, "entry"), event("A", 4, -1, "exit")]
    schedule = intents(orders, {"A": bars}, spy)
    assert schedule[2][0]["allowed"]
    assert schedule[2][0]["range_target"] == pytest.approx(.02 * 103 / (5 + 0.003*103))
    bars[3] = (100, 150, 80, 140, 1000)
    assert intents(orders, {"A": bars}, spy)[2] == schedule[2]
    schedule[2][0]["sleeve"] = "press"
    assert not day_book(schedule, {"A": bars}, 1000., 5, "range_adaptive", last=4)["fills"]
    with pytest.raises(ValueError):
        intents([orders[0] | {"signal_slot": 2}], {"A": bars}, spy)


def test_drawdown_across_days_precedes_internal_recovery():
    prices = {"A": {i: flat(100) for i in range(5)}}
    scheduled = {2: [event("A", 2, 1, "entry") | dict(allowed=True, side=1, close=100.)],
                 4: [event("A", 4, -1, "exit")]}
    prices["A"][3] = flat(140)
    prices["A"][4] = flat(120)
    first = day_book(scheduled, prices, 1000., 0, "fixed_100", last=4)
    prices["A"][3] = flat(70)
    prices["A"][4] = flat(130)
    second = day_book(scheduled, prices, first["end"], 0, "fixed_100", last=4)
    summary = summarize([first, second])
    assert summary["max_mark_drawdown_fraction"] == pytest.approx(1 - second["min_mark"]/first["max_mark"])
    assert isclose(summary["ending_equity"], second["end"])


def test_selection_uses_positive_stress_and_prefers_lower_gross_if_tied():
    returns = {"fixed_50": 1, "fixed_80": 1, "fixed_100": 2, "range_adaptive": .1}
    training = {5: {a: dict(total_return_fraction=v, max_mark_drawdown_fraction=.25,
                            max_gross_at_close_mark=i) for i, (a, v) in enumerate(returns.items())},
                15: {a: {"total_net_usd": -1 if a == "fixed_100" else 1} for a in returns}}
    assert choose(training) == "fixed_50"
