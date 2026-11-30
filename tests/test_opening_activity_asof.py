"""A cutoff can expose a new decision without exposing the next bar's fill."""

from scripts.research_opening_activity import opportunity


def test_asof_observations_distinguish_signals_marks_and_fills():
    bars = {
        0: (100, 102, 99, 101, 850),
        1: (101, 103, 100, 102, 950),
        2: (102, 104, 101, 103, 1200),
        3: (103, 105.5, 103, 105, 1100),  # Breakout confirmed at 09:50.
        4: (105.25, 106, 102, 104, 950),
        5: (104, 104.5, 100, 101, 1300),  # Exit confirmed at 10:00.
        6: (100.75, 102, 100, 101, 900),
    }
    at_entry_signal = opportunity("TEST", 1.2, bars, terminal_slot=3, mark_partial=True)
    assert at_entry_signal.pending_action == "entry"
    assert at_entry_signal.entry_slot == -1
    held = opportunity("TEST", 1.2, bars, terminal_slot=4, mark_partial=True)
    assert held.open_at_cutoff and (held.entry, held.exit) == (105.25, 104)
    before_exit = opportunity("TEST", 1.2, bars, terminal_slot=5, mark_partial=True)
    assert before_exit.open_at_cutoff and before_exit.pending_action == "exit"
    assert before_exit.exit == 101
    closed = opportunity("TEST", 1.2, bars, terminal_slot=6, mark_partial=True)
    assert not closed.open_at_cutoff and (closed.exit_slot, closed.exit) == (6, 100.75)
    assert closed == opportunity("TEST", 1.2, bars)
