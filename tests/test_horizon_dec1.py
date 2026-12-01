from math import isclose

from scripts.research_horizon_dec1 import selections, simulate, summarize


def test_selection_uses_only_previous_sessions_and_requires_tradable_history():
    days = [str(i) for i in range(24)]
    raw = {"SPY": {}, "AAA": {}, "ZZZ": {}}
    adjusted = {s: {} for s in raw}
    for i, day in enumerate(days):
        for name in raw:
            close = 100 if name == "SPY" else 100 + i
            raw[name][day] = [close, close, 2_000_000]
            adjusted[name][day] = [close, close, 2_000_000]
    assert selections(days, raw, adjusted, ["ZZZ", "AAA"])[days[21]] == "AAA"
    for name, close in (("AAA", 1), ("ZZZ", 50_000)):
        adjusted[name][days[21]] = [close, close, 2_000_000]
    assert selections(days, raw, adjusted, ["ZZZ", "AAA"])[days[21]] == "AAA"
    del raw["AAA"][days[0]]
    assert selections(days, raw, adjusted, ["ZZZ", "AAA"])[days[21]] == "ZZZ"
    assert selections(days, raw, adjusted, ["ZZZ", "AAA"])[days[20]] is None


def test_pnl_accounts_for_gap_costs_and_only_marks_one_account():
    days = list("abcdefg")
    prices = {"A": {d: [100, 100, 99] for d in days}}
    prices["A"]["b"] = [80, 90, 99]
    picks = {d: "A" if d == "a" else None for d in days}
    ledger, trades = simulate(days, picks, prices, horizon=1, bps=5, start=100_000)
    qty = 25_000 / 1.0005 / 100
    assert len(trades) == 1
    assert isclose(ledger[0]["equity"], 75_000 + qty * 100)
    assert isclose(ledger[1]["overnight"], -20 * qty)
    assert isclose(ledger[1]["day_move"], 10 * qty)
    assert isclose(ledger[1]["fees"], 90 * qty * 0.0005)
    assert isclose(ledger[1]["equity"], 75_000 + 90 * qty * (1 - 0.0005))
    assert isclose(ledger[-1]["equity"], ledger[1]["equity"])
    s = summarize(ledger, trades, 100_000)
    assert (s["losses"], s["flat"]) == (2, 5)


def test_identical_four_sleeve_entries_and_terminal_flatness_vs_cash_free_policy():
    days = list("abcdefghijkl")
    prices = {"A": {d: [100, 100, 99] for d in days}}
    picks = {d: "A" for d in days}
    for horizon in (0, 1, 3):
        ledger, trades = simulate(
            days, picks, prices, horizon=horizon, bps=0, start=100_000
        )
        assert [r["date"] for r in trades] == days[:-3]
        assert all(
            isclose(r["equity"], 100_000) and r["invested_open_pct"] <= 100
            for r in ledger
        )
        assert ledger[-1]["invested_close_pct"] == 0
    _, trades = simulate(
        days, picks, prices, horizon=3, bps=0, start=100_000, mode="first_free"
    )
    assert [r["date"] for r in trades] == [days[0], days[4], days[8]]


def test_overnight_uses_adjusted_units_through_split_and_no_spurious_pnl():
    days = list("abcdef")
    # A two-for-one split changes the raw price from $100 to $50 at b.
    # Both dates' fully adjusted prices remain $50 per economic unit.
    adjusted = {"A": {d: [50, 50, 99] for d in days}}
    picks = {d: "A" if d == "a" else None for d in days}
    ledger, _ = simulate(
        days, picks, adjusted, horizon=1, bps=0, start=100_000, mode="first_free"
    )
    assert all(r["net"] == 0 and r["overnight"] == 0 for r in ledger)
