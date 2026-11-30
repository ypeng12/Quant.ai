import pytest

from backend.app.research.opportunity_rotation import PANEL, run_opportunity_day


def tape(sign=1):
    all_stocks = {s: {} for s in PANEL}
    spy = {}
    for i in range(78):
        spy[i] = (200, 200.01, 199.99, 200, 1_000_000)
        for k, symbol in enumerate(PANEL):
            if symbol == "NVDA":
                op = 100 + sign * 0.3 * min(10, i)
                close = 100 + sign * 0.3 * min(10, i + 1)
            else:
                op = close = 100
            volume = 1_000_000 if symbol == "NVDA" else 400_000 - k * 4000
            all_stocks[symbol][i] = (
                op,
                max(op, close) + 0.01,
                min(op, close) - 0.01,
                close,
                volume,
            )
    return all_stocks, spy


@pytest.mark.parametrize("sign", [1, -1])
def test_frozen_selection_next_open_exit_cap_and_cash(sign):
    stocks, spy = tape(sign)
    before = run_opportunity_day(stocks, spy, as_of_slot=5)
    assert not before["events"]
    assert before["pending"][0]["symbol"] == "NVDA"
    assert before["pending"][0]["side"] == sign
    first = run_opportunity_day(stocks, spy, as_of_slot=6)
    assert len(first["events"]) == 1 and first["events"][0]["slot"] == 6
    fill = first["events"][0]
    assert abs(fill["signed_shares"] * fill["price"]) <= 0.80 * (50000 - fill["cost"])
    if sign == 1:
        stocks["NVDA"][7] = (102, 103, 90, 95, 100_000)
    else:
        stocks["NVDA"][7] = (98, 110, 97, 106, 100_000)
    stop = run_opportunity_day(stocks, spy, as_of_slot=7)
    assert stop["pending"][0]["reason"] == "trailing_break" and len(stop["events"]) == 1
    result = run_opportunity_day(stocks, spy)
    assert not result["positions"] and not result["pending"]
    assert len(result["events"]) == 2 and result["events"][-1]["slot"] == 8
    assert result["net_pnl"] == pytest.approx(
        sum(-e["price"] * e["signed_shares"] - e["cost"] for e in result["events"])
    )


def test_complete_panel_only_required_at_the_current_scan():
    stocks, spy = tape()
    del stocks["JPM"][45]
    result = run_opportunity_day(stocks, spy)
    assert result["events"][0]["symbol"] == "NVDA"
    assert (
        result["events"][-1]["slot"] == 24
        and result["events"][-1]["reason"] == "time_exit"
    )
    assert result["decisions"][1]["reason"] == "incomplete_panel"
    del stocks["JPM"][3]
    assert not run_opportunity_day(stocks, spy)["events"]


def test_three_name_control_retains_same_market_liquidity_ranking():
    stocks, spy = tape()
    stocks["AAPL"], stocks["NVDA"] = stocks["NVDA"], stocks["AAPL"]
    wide = run_opportunity_day(stocks, spy)
    narrow = run_opportunity_day(stocks, spy, mode="original3")
    assert wide["events"][0]["symbol"] == "AAPL" and not narrow["events"]
    assert wide["decisions"][0]["liquid"] == narrow["decisions"][0]["liquid"]
