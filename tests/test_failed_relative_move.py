import pytest

from backend.app.research.failed_relative_move import run_failed_move_day


def tape(prices):
    return {i: (o, max(o, c), min(o, c), c, 1000) for i, (o, c) in enumerate(prices)}


def order(slot, shares, price, *, sleeve="base", action="entry", bps=0):
    return dict(
        symbol="A",
        sleeve=sleeve,
        action=action,
        slot=slot,
        signal_slot=slot - 1,
        shares=shares,
        price=price,
        commission=abs(shares) * price * bps / 10000,
    )


def test_early_loss_cuts_once_then_leaves_room_for_large_recovery():
    stock = tape([(100, 99), (99, 98), (94, 97), (97, 180), (185, 185)])
    spy = tape([(100, 100)] * 5)
    fills = [
        order(0, 15, 100),
        order(2, 3, 94, sleeve="press"),
        order(4, -15, 185, action="exit"),
        order(4, -3, 185, sleeve="press", action="exit"),
    ]
    args = dict(equity=5000, cost_bps=0)
    baseline = run_failed_move_day(fills, {"A": stock}, spy, mode="baseline", **args)
    pending = run_failed_move_day(fills, {"A": stock}, spy, as_of_slot=1, **args)
    changed = run_failed_move_day(fills, {"A": stock}, spy, **args)
    assert baseline["net_pnl"] == 15 * 85 + 3 * 91
    assert pending["positions"] == {"A": 15} and pending["pending_reductions"] == {
        "A": 7
    }
    assert not pending["reductions"]
    assert [(f["action"], f["shares"]) for f in changed["fills"]] == [
        ("entry", 15),
        ("reduce", -7),
        ("entry", 3),
        ("exit", -8),
        ("exit", -3),
    ]
    assert changed["net_pnl"] == baseline["net_pnl"] - 7 * (185 - 94)
    assert changed["net_pnl"] > 5000 * 0.011


def test_relative_move_reset_610_confirm_and_short_sign():
    stock = tape(
        [(100, 101), (101, 102), (102, 103), (103, 105), (105, 109), (109, 109)]
    )
    # The stock rises less than SPY on bar 1; the two adverse closes restart on bar 2.
    spy = tape([(100, 100), (100, 105), (105, 101), (101, 101), (101, 101), (101, 101)])
    entries = [order(0, -51, 100, bps=5), order(5, 51, 109, action="exit", bps=5)]
    checks = []

    def news(symbol, slot, side):
        checks.append((symbol, slot, side))
        return slot == 3

    result = run_failed_move_day(
        entries,
        {"A": stock},
        spy,
        equity=5000,
        leverage=2,
        cost_bps=5,
        mode="confirmed",
        confirm=news,
    )
    assert checks == [("A", 3, -1)]
    assert result["reductions"] == [dict(signal_slot=3, slot=4, symbol="A", shares=25)]
    closing = result["fills"][1:]
    assert [(f["price"], f["shares"]) for f in closing] == [(105, 25), (109, 26)]
    assert result["stress_net"] == pytest.approx(
        -25 * 5 - 26 * 9 - result["fees"] - result["funding_usd"]
    )
    assert result["gross_peak"] == 51 * 105
    assert result["funding_usd"] == pytest.approx((51 * 105 - 5000) * 0.0005)
    silent = run_failed_move_day(
        entries,
        {"A": stock},
        spy,
        equity=5000,
        leverage=2,
        cost_bps=5,
        mode="confirmed",
        confirm=lambda *_: False,
    )
    assert not silent["reductions"] and len(silent["fills"]) == 2


def test_native_exit_supplies_part_of_reduction_and_reentry_rearms():
    stock = tape(
        [
            (100, 100),
            (100, 99),
            (99, 98),
            (98, 98),
            (98, 100),
            (100, 99),
            (99, 98),
            (98, 98),
            (98, 97),
        ]
    )
    spy = tape([(100, 100)] * 9)
    fills = [
        order(0, 10, 100),
        order(1, 2, 100, sleeve="press"),
        order(3, -2, 98, sleeve="press", action="exit"),
        order(4, -10, 98, action="exit"),
        order(5, 10, 100),
        order(8, -10, 98, action="exit"),
    ]
    result = run_failed_move_day(fills, {"A": stock}, spy, cost_bps=0)
    assert [(r["slot"], r["shares"]) for r in result["reductions"]] == [(3, 4), (7, 5)]
    assert sum(f["shares"] for f in result["fills"]) == 0
    assert not result["positions"]
