"""Research exits use the scheduled last bar's open, including shortened sessions."""

from datetime import date

import pytest

from backend.app.research.catalyst_intraday import run_catalyst_day
from backend.app.research.opening_press import run_opening_press_day
from backend.app.research.relative_strength_sizing import run_concentrated_day
from backend.app.research.session_clock import session_bounds
from scripts.research_opening_activity import opportunity


def tape(op, close):
    return op, max(op, close), min(op, close), close, 1000


def test_thanksgiving_week_exchange_schedule():
    for session, close, exit_slot in [(25, "16:00", 77), (27, "13:00", 41)]:
        opening, closing, slot = session_bounds(date(2026, 11, session))
        assert opening.strftime("%H:%M") == "09:30"
        assert (closing.strftime("%H:%M"), slot) == (close, exit_slot)
    with pytest.raises(ValueError, match="not an XNYS"):
        session_bounds(date(2026, 11, 26))


def test_fixed_press_and_relative_strength_exit_at_last_open_without_postmarket():
    stock = {i: tape(104, 104) for i in range(42)}
    stock.update(
        {
            0: tape(100, 101),
            1: tape(101, 101),
            2: tape(101, 101),
            3: tape(101, 103),
            41: tape(106, 98),
        }
    )
    spy = {i: tape(100, 100) for i in range(42)}
    ratios = {"NVDA": 1.5, "SNDK": 0.1, "TSLA": 0.2}
    fixed = opportunity("NVDA", 1.5, stock, terminal_slot=41, session_exit_slot=41)
    assert fixed.exit_slot == 41 and fixed.exit == 106
    assert (
        opportunity(
            "NVDA",
            1.5,
            stock,
            terminal_slot=40,
            session_exit_slot=41,
            mark_partial=True,
        ).pending_action
        == "exit"
    )

    def replay(data, cutoff):
        books = {"NVDA": data, "TSLA": spy, "SNDK": spy}
        args = {"as_of_slot": cutoff, "session_exit_slot": 41}
        return (
            run_opening_press_day(books, ratios, **args),
            run_concentrated_day(books, ratios, spy, **args),
        )

    prefix = {i: b for i, b in stock.items() if i < 41}
    assert replay(stock, 40) == replay(prefix, 40)
    for ledger in replay(prefix, 40):
        assert ledger["positions"] and ledger["pending"]
    for ledger in replay(stock, 41):
        assert ledger["state"] == "complete" and not ledger["positions"]
        fills = ledger["events"] if "events" in ledger else ledger["fills"]
        assert fills[-1]["slot"] == 41 and fills[-1]["price"] == 106
        assert fills[-1]["reason"] == "scheduled_1255"

    assert replay(stock, 41) == replay({**stock, 42: tape(1e5, 2e5)}, 41)
    with pytest.raises(ValueError, match="cutoff"):
        replay(stock, 42)
    missing = run_opening_press_day(
        {"NVDA": prefix}, ratios, as_of_slot=41, session_exit_slot=41
    )
    assert missing["state"] == "unavailable" and missing["net_pnl"] is None


def test_late_issuer_reaction_must_allow_entry_then_exit_within_early_close():
    spy = {i: tape(100, 100) for i in range(42)}
    stock = {
        **spy,
        38: tape(100, 101),
        39: tape(101, 102),
        40: tape(102, 103),
        41: tape(104, 105),
    }
    bars = {"NVDA": stock, "TSLA": spy, "SNDK": spy}
    ratios = dict.fromkeys(bars, 0.3)
    fact = {
        "id": "late",
        "symbol": "NVDA",
        "event_type": "guidance",
        "direction": 1,
        "available_slot": 38,
        "expires_slot": 76,
    }
    result = run_catalyst_day(
        bars, ratios, spy, [fact], as_of_slot=41, session_exit_slot=41
    )
    assert [(f["action"], f["slot"], f["price"]) for f in result["events"]] == [
        ("entry", 40, 102),
        ("exit", 41, 104),
    ]
    assert result["events"][-1]["reason"] == "scheduled_1255"
    assert not result["positions"] and not result["pending"]
    late = run_catalyst_day(
        bars,
        ratios,
        spy,
        [dict(fact, available_slot=39)],
        as_of_slot=41,
        session_exit_slot=41,
    )
    assert late["selected_catalyst"] is None and not late["events"]
