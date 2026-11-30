"""Causal fill and portfolio-priority regressions for the isolated press candidate."""

from math import isclose
import pytest
from backend.app.research.opening_press import run_opening_press_day


def bar(op, close):
    return op, max(op, close, 101), min(op, close, 99), close, 100


def mirror(data):
    return {
        i: (200 - opening, 200 - low, 200 - high, 200 - close, volume)
        for i, (opening, high, low, close, volume) in data.items()
    }


def bars(*, flip=False):
    data = {i: bar(100.4, 100.5) for i in range(78)}
    data.update(
        {
            0: bar(100, 100.4),
            3: bar(100.5, 101.4),
            4: bar(101.4, 102.8),
            5: bar(102.8, 103.0),
            6: bar(103, 104),
            7: bar(104, 99.5),
            8: bar(99.4, 99.4),
        }
    )
    if flip:
        return mirror(data)
    return data


def run(data=None, other=None, **kwargs):
    return run_opening_press_day(
        {"NVDA": bars() if data is None else data, "TSLA": other or {}},
        {"NVDA": 2, "SNDK": 0.3, "TSLA": 1.1 if other else 0.1},
        **kwargs,
    )


def additions(result):
    return [
        x for x in result["events"] if x["sleeve"] == "press" and x["action"] == "entry"
    ]


@pytest.mark.parametrize("flip", [False, True])
def test_two_closes_add_at_next_open_then_exit_both_at_next_open(flip):
    tape = bars(flip=flip)
    base = run(tape, enable_press=False)
    candidate = run(tape, press_mode="confirmed")
    assert [x for x in candidate["events"] if x["sleeve"] == "base"] == base["events"]
    (add,) = [x for x in additions(candidate)]
    assert add["slot"] == 6 and add["signal_slot"] == 5 and add["price"] == tape[6][0]
    assert (add["signed_shares"] < 0) == flip
    assert {x["slot"] for x in candidate["events"] if x["action"] == "exit"} == {8}
    assert (
        candidate["positions"] == {}
        and candidate["sleeves"]["press"]["unrealized_pnl"] == 0
    )
    assert isclose(
        candidate["net_pnl"] - base["net_pnl"],
        candidate["sleeves"]["press"]["net_pnl"],
        abs_tol=1e-7,
    )


def test_asof_pending_both_entry_and_add_and_future_tail_invariant():
    tape = bars()
    initial = run(tape, as_of_slot=3)
    assert not initial["events"] and initial["pending"][0]["sleeve"] == "base"
    at = run(tape, as_of_slot=5)
    assert not additions(at) and at["pending"][0]["sleeve"] == "press"
    assert at == run({i: v for i, v in tape.items() if i <= 5}, as_of_slot=5)
    assert abs(at["realized_net"] + at["unrealized_pnl"] - at["net_pnl"]) < 1e-8
    tape[6] = bar(98, 99)
    assert not additions(run(tape, as_of_slot=6))


def test_budget_reservation_and_baseline_order_priority():
    other = {i: bar(100, 100.5) for i in range(78)}
    other[8] = bar(101, 102)
    one = additions(run())[0]["signed_shares"]
    two = run(other=other)
    (add,) = additions(two)
    assert 0 < add["signed_shares"] < one / 2
    base = run(other=other, enable_press=False)
    assert [x for x in two["events"] if x["sleeve"] == "base"] == base["events"]
    assert add["slot"] == 6 and any(
        x["symbol"] == "TSLA" and x["action"] == "entry" and x["slot"] == 9
        for x in base["events"]
    )


def test_rank_orders_simultaneous_press_when_gross_is_binding():
    both = run(other=bars())
    sized = additions(both)
    assert sized and sized[0]["symbol"] == "NVDA" and sized[0]["slot"] == 6
    assert (
        both["marks"][3]["gross_exposure"] <= 0.951
    )  # slot 6 close includes permitted mark drift
    assert sum(1 for x in sized if x["symbol"] == "NVDA") == 1


def test_default_takes_first_eligible_add_and_confirmation_is_optional():
    tape = bars()
    tape[4] = bar(101.4, 101.7)
    tape[5] = bar(101.7, 101.8)
    assert not run(tape, as_of_slot=5, press_mode="confirmed")["pending"]
    default = run(tape, as_of_slot=5)
    assert default == run(tape, as_of_slot=5, press_mode="first_eligible")
    assert default["pending"][0]["sleeve"] == "press"


def test_confirmation_cannot_add_after_its_deadline():
    tape = bars()
    tape.update({i: bar(101.5, 101.5) for i in range(4, 48)})
    tape[48] = bar(103, 104)
    tape[49] = bar(104, 105)
    result = run(tape, press_mode="confirmed")
    assert not additions(result)
    assert [e["slot"] for e in result["events"] if e["action"] == "exit"] == [77]
    assert (
        run(tape, as_of_slot=76, press_mode="confirmed")["pending"][0]["reason"]
        == "scheduled_1555"
    )


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("mode", ["trail_add", "both"])
def test_trailing_exit_uses_best_completed_close_and_only_flattens_press(flip, mode):
    tape = bars()
    # Add at 103; close exactly one opening range above the fill, then make
    # a new best close. A one-point giveback is insufficient, two is enough.
    tape.update(
        {
            6: bar(103, 105),
            7: bar(105, 107),
            8: bar(107, 106),
            9: bar(106, 105),
            10: bar(104.5, 105),
        }
    )
    if flip:
        tape = mirror(tape)
    assert run(tape, as_of_slot=8, exit_mode=mode)["pending"] == []
    at = run(tape, as_of_slot=9, exit_mode=mode)
    (add,) = additions(at)
    assert at["pending"] == [
        dict(
            symbol="NVDA",
            sleeve="press",
            reason="press_trailing_exit",
            signal_slot=9,
            shares=-add["signed_shares"],
        )
    ]
    assert at == run(
        {i: r for i, r in tape.items() if i <= 9}, as_of_slot=9, exit_mode=mode
    )
    assert len(at["events"]) == 2
    filled = run(tape, as_of_slot=10, exit_mode=mode)
    event = filled["events"][-1]
    assert (
        event["sleeve"],
        event["action"],
        event["reason"],
        event["signal_slot"],
        event["slot"],
    ) == ("press", "exit", "press_trailing_exit", 9, 10)
    assert (
        event["price"] == tape[10][0]
        and event["signed_shares"] == -add["signed_shares"]
    )
    assert filled["positions"]["NVDA"] == at["events"][0]["signed_shares"]
    assert filled["sleeves"]["press"]["unrealized_pnl"] == 0
    assert len(additions(run(tape, exit_mode=mode))) == 1


@pytest.mark.parametrize("flip", [False, True])
def test_press_trail_ignores_intrabar_extremes_and_pre_add_profit(flip):
    tape = bars()
    tape[5] = bar(102.8, 110)  # Occurs before the press fill
    tape[6] = (103, 120, 99, 104.75, 100)
    tape[7] = bar(104.75, 102)
    if flip:
        tape = mirror(tape)
    at = run(tape, as_of_slot=7, exit_mode="trail_add")
    assert len(additions(at)) == 1 and not at["pending"]


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("mode", ["confirm_midpoint", "both"])
def test_confirm_midpoint_needs_consecutive_held_bars_and_resets(flip, mode):
    tape = bars()
    tape.update(
        {
            4: bar(101.4, 100),
            5: bar(100, 101),
            6: bar(101, 99.9),
            8: bar(100.1, 100),
            9: bar(100, 99.9),
            10: bar(99.6, 101),
        }
    )
    del tape[7]
    if flip:
        tape = mirror(tape)
    for slot in (4, 5, 6, 8):
        assert not run(tape, as_of_slot=slot, exit_mode=mode)["pending"]
    pending = run(tape, as_of_slot=9, exit_mode=mode)
    assert pending["pending"] == [
        dict(symbol="NVDA", sleeve="all", reason="confirmed_midpoint", signal_slot=9)
    ]
    assert pending == run(
        {i: r for i, r in tape.items() if i <= 9}, as_of_slot=9, exit_mode=mode
    )
    closed = run(tape, as_of_slot=10, exit_mode=mode)
    assert not closed["positions"] and closed["events"][-1]["price"] == tape[10][0]


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("reason", ["midpoint", "scheduled_1555"])
def test_full_exit_preempts_press_trail_at_same_close(flip, reason):
    tape = bars()
    tape[6] = bar(103, 106)
    signal = 7 if reason == "midpoint" else 76
    tape.update({slot: bar(106, 106) for slot in range(7, signal)})
    tape[signal] = bar(106, 100)
    if flip:
        tape = mirror(tape)
    at = run(tape, as_of_slot=signal, exit_mode="trail_add")
    assert at["pending"] == [
        dict(symbol="NVDA", sleeve="all", reason=reason, signal_slot=signal)
    ]
    complete = run(tape, as_of_slot=signal + 1, exit_mode="trail_add")
    exits = [e for e in complete["events"] if e["action"] == "exit"]
    assert [(e["slot"], e["sleeve"], e["reason"]) for e in exits] == [
        (signal + 1, "base", reason),
        (signal + 1, "press", reason),
    ]
    assert not complete["positions"]


def test_exit_mode_must_be_known():
    with pytest.raises(ValueError, match="Unknown exit mode"):
        run(as_of_slot=0, exit_mode="other")


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("sleeve", ["base", "press"])
def test_veto_is_taken_at_signal_close_and_never_retried(flip, sleeve):
    tape = bars(flip=flip)
    side = -1 if flip else 1
    cutoff = 3 if sleeve == "base" else 5
    callback = lambda symbol, direction, leg, slot: leg != sleeve
    prefix = {i: row for i, row in tape.items() if i <= cutoff}
    partial = run(prefix, as_of_slot=cutoff, allow_opening_action=callback)
    assert partial == run(tape, as_of_slot=cutoff, allow_opening_action=callback)
    assert not partial["pending"]
    complete = run(tape, allow_opening_action=callback)
    log = complete["sentiment_decisions"]
    assert log == partial["sentiment_decisions"]
    assert log[-1] == dict(
        symbol="NVDA", side=side, sleeve=sleeve, slot=cutoff, allowed=False
    )
    base = run(tape, enable_press=False)
    assert complete["events"] == ([] if sleeve == "base" else base["events"])
    assert complete["net_pnl"] == (0 if sleeve == "base" else base["net_pnl"])


def test_base_veto_releases_companion_reserve_at_same_close_without_reranking():
    companion = bars()
    companion.update({i: bar(100.2, 100.4) for i in range(3, 5)})
    companion[5] = bar(100.4, 103)  # First breakout at the NVDA press decision.
    tapes = {"NVDA": bars(), "TSLA": companion, "SNDK": bars()}
    ratios = {"NVDA": 2, "TSLA": 1.5, "SNDK": 1.1}
    control = run_opening_press_day(tapes, ratios)
    veto = run_opening_press_day(
        tapes,
        ratios,
        allow_opening_action=lambda symbol, side, sleeve, slot: symbol != "TSLA",
    )
    assert veto["selected"] == ["NVDA", "TSLA"]
    assert {f["symbol"] for f in veto["events"]} == {"NVDA"}
    assert additions(veto)[0]["signed_shares"] == additions(run())[0]["signed_shares"]
    assert additions(veto)[0]["signed_shares"] > additions(control)[0]["signed_shares"]
    assert [
        (d["symbol"], d["sleeve"])
        for d in veto["sentiment_decisions"]
        if d["slot"] == 5
    ] == [("TSLA", "base"), ("NVDA", "press")]


@pytest.mark.parametrize("cutoff", [1, 3, 4, 5, 6, 77])
@pytest.mark.parametrize("equity", [1, 50000])
def test_all_allowed_preserves_baseline_and_logs_only_sized_intents(cutoff, equity):
    expected = run(as_of_slot=cutoff, equity=equity)
    assert "sentiment_decisions" not in expected
    result = run(as_of_slot=cutoff, equity=equity, allow_opening_action=lambda *_: True)
    audited = result.pop("sentiment_decisions")
    assert result == expected
    assert all(d["allowed"] for d in audited)
    candidates = [("base", 3), ("press", 5)] if equity == 50000 else []
    assert [(d["sleeve"], d["slot"]) for d in audited] == [
        (leg, slot) for leg, slot in candidates if slot <= cutoff
    ]


@pytest.mark.parametrize("flip", [False, True])
def test_combined_confirmed_midpoint_preempts_trail_after_gap_in_fill(flip):
    tape = bars()
    # A gap places both entries below the midpoint. Both rules mature on slot 8.
    tape.update(
        {
            4: bar(98.5, 101.2),
            5: bar(101.2, 101.3),
            6: bar(99.4, 101.5),
            7: bar(101.5, 100),
            8: bar(100, 99.5),
        }
    )
    if flip:
        tape = mirror(tape)
    assert not run(tape, as_of_slot=7, exit_mode="both")["pending"]
    at = run(tape, as_of_slot=8, exit_mode="both")
    assert len(additions(at)) == 1
    assert at["pending"] == [
        dict(symbol="NVDA", sleeve="all", reason="confirmed_midpoint", signal_slot=8)
    ]
    done = run(tape, as_of_slot=9, exit_mode="both")
    assert [
        (e["sleeve"], e["reason"]) for e in done["events"] if e["action"] == "exit"
    ] == [
        ("base", "confirmed_midpoint"),
        ("press", "confirmed_midpoint"),
    ]
