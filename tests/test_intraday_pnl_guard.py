import pytest

from backend.app.research.intraday_pnl_guard import run_pnl_guard_day


def order(symbol, slot, shares, price, bps=0):
    return dict(
        symbol=symbol, slot=slot, signal_slot=slot - 1,
        shares=shares, price=price, commission=abs(shares) * price * bps / 10000,
    )


def test_target_waits_for_net_liquidation_value_and_takes_opening_gap():
    fills = [order("A", 1, 100, 100, 10), order("B", 3, 5, 100, 10),
             order("B", 5, -5, 100, 10), order("A", 5, -100, 103, 10)]
    bars = {"A": {1: {"o": 100, "c": 101.2}, 2: {"o": 101.2, "c": 102},
                  3: {"o": 99.5, "c": 101}, 4: {"o": 101, "c": 102},
                  5: {"o": 103, "c": 103}},
            "B": {i: {"o": 100, "c": 100} for i in (3, 4, 5)}}
    args = dict(equity=10000, cost_bps=10, mode="target_only", include_marks=True)
    pending = run_pnl_guard_day(fills, bars, as_of_slot=2, **args)
    assert pending["marks"][1]["pnl"] == pytest.approx(99.88)
    assert pending["target_hit_slot"] == pending["trigger_slot"] == 2
    assert pending["pending_exit"] and pending["exit_slot"] is None
    assert pending["positions"] == {"A": 100}
    assert pending["net_pnl"] == pytest.approx(179.8)
    final = run_pnl_guard_day(fills, bars, **args)
    assert final["trigger_reason"] == "target" and final["exit_slot"] == 3
    assert final["marks"][:3] == pending["marks"]
    assert final["net_pnl"] == pytest.approx(-69.95)
    assert final["fees"] == pytest.approx(19.95)
    assert len(final["fills"]) == 2 and not final["positions"]


def test_trail_observes_combined_portfolio_and_preserves_both_short_and_long_legs():
    def bar(opening, close):
        return (opening, 150, 50, close, 100)

    bars = {"A": {1: bar(100, 99), 2: bar(99, 98), 3: bar(98, 99),
                  4: bar(100.5, 98), 5: bar(98, 98)},
            "B": {1: bar(100, 102), 2: bar(102, 103), 3: bar(103, 101.5),
                  4: bar(101, 100), 5: bar(100, 100)}}
    fills = [order("A", 1, -100, 100), order("B", 1, 50, 100),
             order("A", 4, 100, 100.5), order("B", 5, -50, 100)]
    result = run_pnl_guard_day(fills, bars, equity=10000, cost_bps=0, mode="trail_and_loss")
    assert result["target_hit_slot"] == 1 and result["peak_pnl"] == 350
    assert (result["trigger_slot"], result["trigger_reason"], result["exit_slot"]) == (3, "trail", 4)
    assert result["net_pnl"] == 0
    assert [(f["symbol"], f["shares"]) for f in result["fills"][2:]] == [("A", 100), ("B", -50)]
    baseline = run_pnl_guard_day(fills, bars, equity=10000, cost_bps=0)
    assert baseline["net_pnl"] == -50 and baseline["trigger_slot"] is None


def test_realized_loss_locks_a_flat_account_and_suppresses_next_trade():
    bars = {"A": {1: {"o": 100, "c": 100}, 2: {"o": 90, "c": 90}},
            "B": {4: {"o": 100, "c": 150}, 5: {"o": 150, "c": 150}}}
    fills = [order("A", 1, 15, 100), order("A", 2, -15, 90),
             order("B", 4, 20, 100), order("B", 5, -20, 150)]
    for mode in ["loss_only", "both", "trail_and_loss"]:
        row = run_pnl_guard_day(fills, bars, equity=10000, cost_bps=0, mode=mode)
        assert (row["trigger_reason"], row["exit_slot"], row["net_pnl"]) == ("loss", 3, -150)
        assert len(row["fills"]) == 2
    row = run_pnl_guard_day(fills, bars, equity=10000, cost_bps=0)
    assert row["net_pnl"] == 850 and row["target_hit_slot"] == 4


def test_missing_mark_open_price_fee_and_causal_errors_fail_closed():
    bars = {"A": {1: {"o": 10, "c": 10}}}
    fill = order("A", 1, 10, 10)
    for bad_fill in [dict(fill, commission=10), dict(fill, price=11),
                     dict(fill, signal_slot=1), dict(fill, shares=1.5)]:
        with pytest.raises(ValueError):
            run_pnl_guard_day([bad_fill], bars, cost_bps=0, as_of_slot=1)
    with pytest.raises(ValueError, match="Missing c price"):
        run_pnl_guard_day([fill], bars, cost_bps=0, as_of_slot=2)
    with pytest.raises(ValueError, match="retains inventory"):
        run_pnl_guard_day([order("A", 77, 10, 10)], {"A": {77: {"o": 10, "c": 10}}}, cost_bps=0)
