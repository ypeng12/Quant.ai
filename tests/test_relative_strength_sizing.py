from math import isclose

import pytest

from backend.app.research.relative_strength_sizing import (
    allocate_fills,
    compare_issuer_capped_fills,
    concentration_signal,
    range_budgeted_strength_entries,
    range_risk_per_share,
    relative_strength_entry_attribution,
    run_concentrated_day,
    window_dollar_volume,
)


def bar(price, close=None):
    close = price if close is None else close
    return price, max(price, close), min(price, close), close, 100


def order(symbol, slot, quantity, price, *, action="entry", leg="base", signal=None):
    return dict(
        symbol=symbol,
        slot=slot,
        signal_slot=slot - 1 if signal is None else signal,
        price=price,
        signed_shares=quantity,
        action=action,
        sleeve=leg,
        cost=0,
    )


@pytest.mark.parametrize("side,base,press", [(1, "base", "press"), (-1, "catalyst_base", "catalyst_press")])
def test_entry_attribution_tracks_only_the_qualified_lifecycle(side, base, press):
    # Identical symbol and sleeves can re-enter later under a different base decision.
    sizes = [10, 3, -10, -3]
    fills = []
    for start in (2, 6):
        for offset, (leg, size) in enumerate(zip([base, press, base, press], sizes)):
            price = 100 + offset
            fill = order("NVDA", start + offset, side * size, price, leg=leg,
                         action="entry" if size > 0 else "exit")
            fill["cost"] = abs(size) * price * 0.0005
            fills.append(fill)
    comparison = dict(
        state="as_of", net_pnl=0, fills=fills,
        offers=[dict(fills[i], selected=i == 4) for i in (0, 4)],
        pending=[{"symbol": "NVDA", "sleeve": "press"}],
    )
    bars = {"NVDA": {7: bar(101, 102)}}
    early = relative_strength_entry_attribution(comparison, bars, equity=50000, as_of_slot=3)
    assert early["net_pnl"] == 0 and early["positions"] == {} and early["fills"] == []
    assert early["skipped_base_entries"] == 1 and early["included_base_entries"] == 0
    assert "pending" not in early

    opened = relative_strength_entry_attribution(comparison, bars, equity=50000, as_of_slot=7)
    assert opened["positions"] == {f"NVDA:{base}": side * 10, f"NVDA:{press}": side * 3}
    opening_costs = sum(f["cost"] for f in fills[4:6])
    assert opened["net_pnl"] == pytest.approx(side * (10 * 2 + 3) - opening_costs)
    assert opened["ending_equity"] == 50000 + opened["net_pnl"]

    closed = relative_strength_entry_attribution(comparison, {}, equity=50000, as_of_slot=9)
    costs = sum(f["cost"] for f in fills[4:])
    assert closed["positions"] == {} and len(closed["fills"]) == 4
    assert closed["included_base_entries"] == closed["skipped_base_entries"] == 1
    assert closed["cost"] == pytest.approx(costs)
    assert closed["net_pnl"] == pytest.approx(side * (10 * 2 + 3 * 2) - costs)


def test_confirmed_relative_signal_uses_only_completed_returns_with_minimum_two_bars():
    tape = {
        0: bar(100, 100.2),
        1: bar(100.2, 100.9),
        2: bar(100.9, 101.3),
        3: bar(105, 80),
    }
    spy = {i: bar(100, 100.1) for i in tape}
    assert concentration_signal(tape, spy, 0, 1) is None
    assert not concentration_signal(tape, spy, 1, 1)["qualified"]
    sig = concentration_signal(tape, spy, 2, 1)
    assert sig["qualified"]
    assert isclose(sig["signed_excess"], 0.012)
    assert sig == concentration_signal(
        {k: v for k, v in tape.items() if k < 3}, spy, 2, 1
    )
    assert not concentration_signal(tape, spy, 2, -1)["qualified"]
    # Underperforming a surging market is not sufficient when the stock itself rises.
    assert not concentration_signal(tape, {i: bar(100, 105) for i in tape}, 2, -1)[
        "qualified"
    ]


@pytest.mark.parametrize("side", [1, -1])
def test_issuer_capped_books_rebuild_funded_sizes_and_require_directional_receipt(side):
    market = {i: bar(100) for i in range(7)}
    tape = {s: dict(market) for s in ("NVDA", "TSLA")}
    tape["NVDA"][2] = bar(100, 100 + side * 2)
    fills = [order("TSLA", 3, 60, 100), order("NVDA", 3, side * 90, 100),
             order("NVDA", 4, side * 10, 100, leg="press"),
             order("TSLA", 5, -60, 100, action="exit"),
             order("NVDA", 5, -side * 90, 100, action="exit"),
             order("NVDA", 5, -side * 10, 100, action="exit", leg="press")]
    common = dict(equity=10000, cost_bps=5, as_of_slot=5)
    confirm = {("NVDA", 2): {"state": "fresh", "sign": side}}
    medians = {("NVDA", 2): 20000}
    books = compare_issuer_capped_fills(fills, tape, market, activity_medians=medians,
                                       headline_evidence=confirm, **common)
    selected = books["relative_strength_entries"]
    assert [f["signed_shares"] for f in selected["fills"]] == [69 * side, -69 * side]
    assert books["strict_610_entries"]["fills"] == selected["fills"]
    assert selected["net_pnl"] == pytest.approx(-6.90)
    assert [abs(f["signed_shares"]) for f in books["base"]["fills"][:2]] == [60, 34]
    for book in books.values():
        assert not book["positions"]
        for fill in book["fills"]:
            assert fill["largest_issuer_at_fill"] <= .70 and fill["gross_at_fill"] <= .95
    for card, prior in (({}, medians), ({("NVDA", 2): {"state": "fresh", "sign": -side}}, medians),
                        (confirm, {("NVDA", 2): 50000})):
        strict = compare_issuer_capped_fills(fills, tape, market, activity_medians=prior,
                                            headline_evidence=card, **common)["strict_610_entries"]
        assert strict["fills"] == [] and strict["net_pnl"] == 0


@pytest.mark.parametrize("side", [1, -1])
def test_range_risk_budget_uses_only_completed_windows_and_includes_existing_press_shares(side):
    spy = {i: bar(100) for i in range(7)}
    tape = dict(spy)
    tape[2] = bar(100, 100 + 2 * side)
    tape[5] = bar(100, 150)
    risk = 2 + (100 + 2 * side) * .003
    assert range_risk_per_share(tape, 2) == pytest.approx(risk)
    assert range_risk_per_share(tape, 0) is None
    assert range_risk_per_share({2: tape[2]}, 2) is None
    fills = [order("NVDA", 3, 90 * side, 100), order("NVDA", 4, 20 * side, 100, leg="press"),
             order("NVDA", 5, -90 * side, 100, action="exit"),
             order("NVDA", 5, -20 * side, 100, action="exit", leg="press")]
    book = range_budgeted_strength_entries(fills, {"NVDA": tape}, spy,
                                          equity=10000, cost_bps=5, as_of_slot=5)
    q = int(100 / risk)
    assert book["offers"][0]["max_issuer_shares"] == q
    assert [f["signed_shares"] for f in book["fills"]] == [q * side, -q * side]
    earlier = range_budgeted_strength_entries(fills, {"NVDA": dict(list(tape.items())[:4])},
                                             spy, equity=10000, cost_bps=5, as_of_slot=3)
    assert earlier["fills"] == book["fills"][:1]


def test_shared_cap_and_fees_actual_units_and_closeouts():
    tape = {s: {i: bar(100) for i in range(6)} for s in ["NVDA", "TSLA"]}
    for s in tape:
        tape[s][2] = bar(100, 102)
        tape[s][3] = bar(102, 103)
        tape[s][4] = bar(104)
    spy = {i: bar(100) for i in range(6)}
    entries = [order("NVDA", 3, 220, 102), order("TSLA", 3, 220, 102)]
    exits = [order(s, 4, -220, 104, action="exit") for s in tape]
    result = allocate_fills(
        entries + exits, tape, spy, equity=50000, cost_bps=5, as_of_slot=5
    )
    first, second, exit1, exit2 = result["fills"]
    assert first["signed_shares"] == 367
    assert second["signed_shares"] < 100 and second["boosted_shares"] == 0
    assert first["gross_at_fill"] < 0.95 and second["gross_at_fill"] <= 0.95
    assert [x["signed_shares"] for x in [exit1, exit2]] == [
        -first["signed_shares"],
        -second["signed_shares"],
    ]
    assert isclose(
        result["net_pnl"],
        2 * (first["signed_shares"] + second["signed_shares"]) - result["cost"],
    )
    early = allocate_fills(
        entries + exits, tape, spy, equity=50000, cost_bps=5, as_of_slot=3
    )
    assert (
        early["fills"] == result["fills"][:2] and early["marks"] == result["marks"][:4]
    )


def test_short_risk_is_funded_by_equity_and_press_cannot_open_orphaned_lot():
    spy = {i: bar(100) for i in range(6)}
    tape = {"NVDA": dict(spy), "TSLA": dict(spy)}
    tape["NVDA"][2] = bar(100, 97)
    # Reference base for TSLA cannot fit a single $50k share; its later press is also suppressed.
    tape["TSLA"][3] = bar(50000)
    tape["TSLA"][4] = bar(30000)
    events = [
        order("NVDA", 3, -230, 100),
        order("TSLA", 3, 1, 50000),
        order("TSLA", 4, 1, 30000, leg="press"),
    ]
    out = allocate_fills(events, tape, spy, equity=50000, cost_bps=2, as_of_slot=4)
    assert [(f["symbol"], f["signed_shares"]) for f in out["fills"]] == [("NVDA", -380)]
    assert out["positions"] == {"NVDA:base": -380}
    assert out["fills"][0]["gross_at_fill"] < 0.95
    with pytest.raises(ValueError):
        allocate_fills(
            [order("NVDA", 3, 3, 100, signal=3)], tape, spy, equity=50000, cost_bps=5
        )


def test_closed_signal_exposes_gross_order_before_next_open():
    spy = {i: bar(100) for i in range(6)}
    bars = {s: dict(spy) for s in ("NVDA", "TSLA", "SNDK")}
    bars["NVDA"].update(
        {
            0: bar(100, 100.1),
            1: bar(100.1, 100.2),
            2: bar(100.2, 100.4),
            3: bar(100.4, 102.8),
            4: bar(105),
            5: bar(105),
        }
    )
    ratios = {"NVDA": 2, "TSLA": 0, "SNDK": 0}
    early = run_concentrated_day(bars, ratios, spy, equity=50000, as_of_slot=3)
    assert not early["fills"]
    [request] = early["pending"]
    assert request["boost_budget_shares"] == int(15000 / 102.8)
    assert request["requested_signed_shares"] == int(22500 / 102.8) + int(15000 / 102.8)
    after = run_concentrated_day(bars, ratios, spy, equity=50000, as_of_slot=4)
    [fill] = after["fills"]
    assert fill["signed_shares"] <= request["requested_signed_shares"]
    assert fill["boosted_shares"] == int(15000 / 105)


def test_activity_window_is_bounded_by_the_decision_close():
    prices = {i: bar(100 + i) for i in range(7)}
    assert window_dollar_volume(prices, 0) is None
    assert window_dollar_volume(prices, 1) == 20100
    assert window_dollar_volume(prices, 4) == 30900
    bad = dict(prices)
    bad[3] = (*prices[3][:4], float("nan"))
    assert window_dollar_volume(bad, 4) is None
    assert window_dollar_volume(bad, 2) == 30300
    assert window_dollar_volume({2: prices[2], 4: prices[4]}, 4) is None


@pytest.mark.parametrize(
    "side,last_close,median,card,reason,boost",
    [
        (1, 102, 30200, None, "activity_confirmed", True),
        (1, 102, 60000, None, "low_activity", False),
        (-1, 98, 60000, {"state": "fresh", "sign": -1}, "fresh_supporting_headline", True),
        (-1, 98, 25000, {"state": "fresh", "sign": 1}, "fresh_opposing_headline", False),
        (1, 102, 60000, {"state": "duplicate", "sign": 1}, "low_activity", False),
        (1, 102, 25000, {"state": "stale", "sign": -1}, "activity_confirmed", True),
        (1, 100.5, 10000, {"state": "fresh", "sign": 1}, "price_unqualified", False),
        (1, 102, None, {"state": "fresh", "sign": 1}, "activity_unavailable", False),
        (1, 102, 0, {"state": "fresh", "sign": 1}, "activity_unavailable", False),
        (1, 102, float("inf"), {"state": "fresh", "sign": 1}, "activity_unavailable", False),
    ],
)
def test_participation_only_modifies_the_extra_order(side, last_close, median, card, reason, boost):
    stock = {i: bar(100) for i in range(4)}
    stock[2] = bar(100, last_close)
    spy = {i: bar(100) for i in stock}
    key = "NVDA", 2
    result = allocate_fills(
        [order("NVDA", 3, side * 100, 100)], {"NVDA": stock}, spy, equity=50000,
        cost_bps=5, as_of_slot=3, mode="participation", activity_medians={key: median},
        headline_evidence={key: card},
    )
    fill, = result["fills"]
    offer, = result["offers"]
    assert fill["signed_shares"] == side * (100 + fill["boosted_shares"])
    assert bool(fill["boosted_shares"]) is boost
    assert offer["selected"] is boost
    assert offer["participation"]["reason"] == reason
    assert offer["participation"]["headline_evidence"] == card


def test_participation_pending_and_filled_decision_use_identical_evidence():
    spy = {i: bar(100) for i in range(7)}
    stocks = {s: dict(spy) for s in ("NVDA", "TSLA", "SNDK")}
    stocks["NVDA"][2] = bar(100, 100.4)
    stocks["NVDA"][3] = bar(100.4, 103)
    stocks["NVDA"][4] = (102, 106, 98, 105, 10**9)
    key = ("NVDA", 3)
    options = dict(
        mode="participation", source="price", cost_bps=5, equity=50000,
        activity_medians={key: 70000},
        headline_evidence={key: {"state": "fresh", "sign": 1, "source_id": "first"},
                           ("NVDA", 4): {"state": "fresh", "sign": -1}},
    )
    ratios = {"NVDA": 2, "TSLA": 0, "SNDK": 0}
    intent, = run_concentrated_day(stocks, ratios, spy, as_of_slot=3, **options)["pending"]
    result = run_concentrated_day(stocks, ratios, spy, as_of_slot=4, **options)
    offer, = result["offers"]
    fill, = result["fills"]
    assert intent["participation"] == offer["participation"]
    assert intent["participation"]["volume_ratio"] == pytest.approx(30340 / 70000)
    assert intent["participation"]["reason"] == "fresh_supporting_headline"
    assert fill["boosted_shares"] == intent["boost_budget_shares"] == int(15000 / 103)
    assert 0 < fill["gross_at_fill"] <= 0.95


def test_unavailable_signal_volume_keeps_original_base_shares_despite_fresh_headline():
    spy = {i: bar(100) for i in range(4)}
    stock = dict(spy)
    stock[1] = (100, 100, 100, 100)
    stock[2] = bar(100, 102)
    key = ("TSLA", 2)
    result = allocate_fills(
        [order("TSLA", 3, 40, 100)], {"TSLA": stock}, spy,
        equity=50000, cost_bps=5, as_of_slot=3, mode="participation",
        activity_medians={key: 25000}, headline_evidence={key: {"state": "fresh", "sign": 1}},
    )
    assert result["offers"][0]["participation"]["reason"] == "activity_unavailable"
    assert result["fills"][0]["signed_shares"] == 40
