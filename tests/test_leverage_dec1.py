from math import inf, nan

import pytest

from scripts.research_allocation_dec1 import day_book
from scripts.research_leverage_dec1 import sensitivity


@pytest.mark.parametrize("fraction, expected_shares", [(1.25, 9), (1.50, 11), (2.00, 14)])
@pytest.mark.parametrize("side", [-1, 1])
def test_leveraged_whole_shares_and_fees(fraction, expected_shares, side):
    def order(action, slot):
        return dict(symbol="A", sleeve="base", action=action, slot=slot,
                    allowed=True, side=side, close=100)
    scheduled = {2:[order("entry",2)], 3:[order("exit",3)]}
    bars = {"A": {i:(p,p,p,p,1e6) for i,p in enumerate((100,100,100,120))}}
    row = day_book(scheduled,bars,1000,10,fraction,last=3)
    fee = expected_shares * (100 + 120) * 0.001
    assert row["net"] == pytest.approx(expected_shares*20*side-fee)
    assert row["max_gross_at_entry"] <= fraction
    assert row["fees"] == pytest.approx(fee)
    if side>0:
        result = sensitivity([dict(date="2026-11-19",**row)])
        assert result["target_diagnostics"]["equity_to_gain_10000_at_best_observed_day_return"] == pytest.approx(
            10_000/row["return_fraction"])


@pytest.mark.parametrize("invalid", [0., -1., inf, nan, True])
def test_custom_fraction_must_be_a_positive_finite_number(invalid):
    with pytest.raises(ValueError):
        day_book({}, {}, 1000, 5, invalid, last=1)
