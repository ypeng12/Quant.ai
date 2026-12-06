"""Regressions for the preregistered panic gate, time of execution, and fee/cash direction."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import research_panic_reclaim as replay


def tape():
    return {i: (100.0, 100.2, 99.8, 100.0, 1000) for i in range(78)}


def test_panic_must_precede_signal_both_assets_tie_and_next_open():
    spy = tape()
    stocks = {s: tape() for s in replay.SYMBOLS}
    for t, close in [(spy, 101.0), (stocks["NVDA"], 102.0), (stocks["TSLA"], 102.0)]:
        t[5] = (100.0, close + 0.1, 97.0, close, 2000)
    assert replay.signal(stocks, spy)["state"] == "no_signal"
    for t in (spy, stocks["NVDA"], stocks["TSLA"]):
        t[3] = (100.0, 100.2, 97.5, 100.0, 1000)
    result = replay.signal(stocks, spy)
    assert (result["state"], result["slot"], result["symbol"]) == ("signal", 5, "NVDA")
    stock = stocks["NVDA"]
    stock[6] = (103.0, 103.4, 103.0, 103.1, 1000)
    stock[7] = (100.0, 100.4, 96.0, 97.0, 1000)
    stock[8] = (95.0, 95.4, 94.0, 95.0, 1000)
    trade = replay.trade(stock, result, 15)
    assert (trade["entry_slot"], trade["entry"], trade["exit_slot"], trade["exit"]) == (
        6,
        103,
        8,
        95,
    )
    assert trade["net"] == pytest.approx(trade["shares"] * (95 - 103) - trade["fees"])
    assert trade["shares"] * 103 * 1.0015 <= 35000
    stock[6] = (96.0, 96.5, 95.0, 96.0, 1000)
    assert replay.trade(stock, result, 5)["reason"] == "entry_gap_below_stop"


def test_price_gap_is_unknown_and_trailing_stop_waits_for_confirmed_pivot():
    stock = tape()
    del stock[3]
    assert (
        replay.signal({s: stock for s in replay.SYMBOLS}, tape())["state"]
        == "incomplete_prices"
    )
    stock = tape()
    stock[7] = (102.0, 105.0, 101.0, 103.0, 1000)
    stock[8] = (102.0, 104.0, 100.5, 103.0, 1000)
    stock[9] = (103.0, 106.0, 102.0, 104.0, 1000)
    stock[10] = (104.0, 104.0, 99.5, 100.0, 1000)
    stock[11] = (98.0, 99.0, 97.0, 98.0, 1000)
    result = replay.trade(stock, {"slot": 5, "stop": 95.0, "decision_close": 100.0}, 5)
    assert (result["reason"], result["exit_slot"], result["final_stop"]) == (
        "confirmed_stop",
        11,
        100.5,
    )


def test_missing_polls_never_marked_as_no_negative_news():
    row = replay.strict_news(
        "2026-11-20", {"state": "signal", "slot": 5, "symbol": "NVDA"}, None, {}
    )
    assert row["state"] == "unknown_coverage"


def test_partial_session_marks_existing_position_and_respects_early_close():
    stock = tape()
    choice = {"slot": 5, "stop": 95, "decision_close": 100}
    pending = replay.trade(stock, choice, 5, session_exit_slot=41, as_of_slot=5)
    assert pending["reason"] == "awaiting_next_open" and not pending["filled"]
    stock[8] = (100.0, 101.0, 99.8, 100.5, 1000)
    partial = replay.trade(stock, choice, 5, session_exit_slot=41, as_of_slot=8)
    assert partial["reason"] == "open_mark" and "exit" not in partial
    assert partial["net"] == pytest.approx(
        partial["shares"] * (100.5 - 100) - partial["shares"] * 100 * 0.0005
    )
    full = replay.trade(stock, choice, 5, session_exit_slot=41, as_of_slot=41)
    assert full["exit_slot"] == 41 and full["reason"] == "scheduled_close"
