import pytest

from backend.app.research.catalyst_intraday import run_catalyst_day
from backend.app.research.opening_press import COMMON, run_opening_press_day


def bar(op, close):
    return op, max(op, close), min(op, close), close, 100


def market():
    spy = {i: bar(100, 100) for i in range(78)}
    return {s: dict(spy) for s in COMMON}, {s: 0.5 for s in COMMON}, spy


def fact(slot=0, **kw):
    return dict(
        dict(
            id="n",
            symbol="NVDA",
            available_slot=slot,
            expires_slot=77,
            event_type="earnings_release",
            direction=0,
        ),
        **kw,
    )


@pytest.mark.parametrize("sign", [-1, 1])
def test_entry_press_exit_are_observed_at_three_distinct_boundaries(sign):
    stocks, ratios, spy = market()
    t = stocks["NVDA"]
    path = [
        (100, 101),
        (101, 102),
        (102, 103),
        (103, 104),
        (104, 104.2),
        (104, 100.8),
        (100.5, 100.5),
    ]
    for i, (opening, close) in enumerate(path):
        t[i] = bar(100 + sign * (opening - 100), 100 + sign * (close - 100))

    def observed(slot):
        # Actual truncated data and full data should produce identical output at the boundary.
        known = {
            s: {k: b for k, b in rows.items() if k <= slot}
            for s, rows in stocks.items()
        }
        args = dict(equity=47300, cost_bps=5, as_of_slot=slot)
        result = run_catalyst_day(
            known, ratios, {i: r for i, r in spy.items() if i <= slot}, [fact()], **args
        )
        assert result == run_catalyst_day(stocks, ratios, spy, [fact()], **args)
        return result

    assert not observed(0)["pending"]
    signal = observed(1)
    assert not signal["events"] and signal["pending"][0]["sleeve"] == "catalyst_base"
    assert observed(2)["events"][0]["signed_shares"] * sign > 0
    assert observed(3)["pending"][0]["sleeve"] == "catalyst_press"
    assert observed(4)["events"][1]["slot"] == 4
    assert observed(5)["pending"][0]["reason"] == "event_midpoint_failed"
    final = observed(6)
    assert final["positions"] == {} and len(final["events"]) == 4
    assert [e["slot"] for e in final["events"]] == [2, 4, 6, 6]
    cash_net = sum(
        -e["price"] * e["signed_shares"] - e["cost"] for e in final["events"]
    )
    assert final["catalyst_net_pnl"] == pytest.approx(cash_net)
    assert final["net_pnl"] == pytest.approx(cash_net)


def test_expiry_revision_conflict_and_newest_bar_cannot_create_a_trade():
    stocks, ratios, spy = market()
    stocks["NVDA"][1] = bar(100, 102)
    for news in (
        [fact(cancel_slot=2)],
        [fact(expires_slot=1)],
        [fact(direction=-1)],
        [],
    ):
        result = run_catalyst_day(stocks, ratios, spy, news, as_of_slot=5)
        assert not result["events"] and result["selected_catalyst"] is None
    # If both the issuer and the index rise by the same amount, there is no excess reaction.
    spy[1] = bar(100, 102)
    assert run_catalyst_day(stocks, ratios, spy, [fact()])["selected_catalyst"] is None
    assert (
        run_catalyst_day(stocks, ratios, {}, [fact(slot=5)], as_of_slot=5)["decisions"]
        == []
    )


def test_price_only_fallback_and_first_right_on_equal_signal_time():
    stocks, ratios, spy = market()
    t = stocks["NVDA"]
    ratios["NVDA"] = 1.5
    for i, (op, close) in enumerate(
        [
            (100, 100.2),
            (100.2, 100.3),
            (100.3, 100.6),
            (100.6, 101.9),
            (101.9, 101.6),
            (101.5, 98),
            (98, 98),
        ]
    ):
        t[i] = bar(op, close)
    original = run_opening_press_day(stocks, ratios)
    for news in ([], [fact(slot=2)]):
        result = run_catalyst_day(stocks, ratios, spy, news)
        assert result["events"] == original["events"]
        assert (
            result["marks"] == original["marks"]
            and result["net_pnl"] == original["net_pnl"]
        )
        assert result["selected_catalyst"] is None
        if news:
            assert result["decisions"][0]["reason"] == "opening_strategy_has_priority"

    # The opening book has now closed at a loss. A new afternoon event can use its remaining equity.
    stocks["TSLA"][31] = bar(100, 102)
    news = [fact(slot=30, symbol="TSLA")]
    result = run_catalyst_day(stocks, ratios, spy, news)
    assert (
        result["core_used"]
        and result["events"][: len(original["events"])] == original["events"]
    )
    assert result["net_pnl"] == pytest.approx(
        original["net_pnl"] + result["catalyst_net_pnl"]
    )
    assert result["events"][len(original["events"])]["signed_shares"] == int(
        0.35 * original["ending_equity"] / 102
    )


def test_scheduled_deadline_reversed_risk_and_price_control():
    stocks, ratios, spy = market()
    stocks["TSLA"][65] = bar(100, 103)
    for i in range(66, 78):
        stocks["TSLA"][i] = bar(103, 103)
    news = [fact(slot=64, symbol="TSLA")]
    early = run_catalyst_day(stocks, ratios, spy, news, as_of_slot=66)
    assert early["positions"]["TSLA"] > 0
    final = run_catalyst_day(stocks, ratios, spy, news)
    assert (
        final["events"][-1]["reason"] == "scheduled_1555"
        and final["events"][-1]["slot"] == 77
    )
    reversed_book = run_catalyst_day(stocks, ratios, spy, news, mode="reverse")
    assert reversed_book["selected_catalyst"]["stop_price"] == 104.5
    assert reversed_book["events"][0]["signed_shares"] < 0
    placebo = run_catalyst_day(stocks, ratios, spy, [], mode="price_reaction")
    assert placebo["selected_catalyst"]["event_type"] == "price_only"
    # No later information is needed to decide the fixed sixteenth-slot fill after a ten-minute observation.
    for i in range(16):
        stocks["NVDA"][i] = bar(100 if i < 2 else 102, 100 if i == 0 else 102)
    regular = run_catalyst_day(stocks, ratios, spy, [fact()])
    assert (
        regular["events"][-1]["slot"] == 14
        and regular["events"][-1]["reason"] == "event_time_exit"
    )
