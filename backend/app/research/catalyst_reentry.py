"""Resume the opening strategy with settled cash after an early catalyst trade."""

from .catalyst_intraday import run_catalyst_day
from .opening_press import run_opening_press_day

STRATEGY_ID = "issuer_catalyst_released_cash_v2"
LAST_OPENING_SIGNAL = 23  # 11:25–11:30 bar; last possible core entry is the 11:30 open.


def run_catalyst_reentry_day(
    bars_by_symbol,
    opening_ratios,
    spy_bars,
    catalysts,
    *,
    equity=50000,
    cost_bps=2,
    as_of_slot=77,
    session_exit_slot=77,
):
    """Use v1 through its actual exit, then accept only previously untriggered core setups.

    The exit is filled at the open. Its bar's close is the first permitted core
    decision. Core orders, presses and marks use only the capital released.
    """
    event = run_catalyst_day(
        bars_by_symbol,
        opening_ratios,
        spy_bars,
        catalysts,
        equity=equity,
        cost_bps=cost_bps,
        as_of_slot=as_of_slot,
        session_exit_slot=session_exit_slot,
    )
    result = dict(event, strategy_id=STRATEGY_ID)
    if (
        not event["selected_catalyst"]
        or event["core_used"]
        or event["positions"]
        or event["pending"]
    ):
        return result
    exits = [fill for fill in event["events"] if fill["action"] == "exit"]
    if not exits:
        return result
    release = exits[-1]["slot"]
    if release > LAST_OPENING_SIGNAL or event["ending_equity"] <= 0:
        return result

    released_equity = event["ending_equity"]

    def allow_action(symbol, side, sleeve, slot):
        return slot >= release

    # The existing simulator permanently vetoes a name's entry after a false
    # callback. Thus a breakout during the event cannot be chased after exit.
    core = run_opening_press_day(
        bars_by_symbol,
        opening_ratios,
        equity=released_equity,
        cost_bps=cost_bps,
        as_of_slot=as_of_slot,
        session_exit_slot=session_exit_slot,
        allow_opening_action=allow_action,
    )
    result.update(
        state=core["state"],
        release_slot=release,
        released_equity=released_equity,
        opening_decisions=core["sentiment_decisions"],
        selected_opening=core["selected"],
        events=[*event["events"], *core["events"]],
        pending=core["pending"],
        positions=core["positions"],
        core_used=bool(core["events"]),
        marks=[m for m in event["marks"] if m["slot"] <= release]
        + [m for m in core["marks"] if m["slot"] > release],
        ending_equity=core["ending_equity"],
        post_release_core_net=core["net_pnl"],
    )
    if core["ending_equity"] is None:
        result.update(reason=core["reason"], cost=None, net_pnl=None)
    else:
        result.update(
            cost=event["cost"] + core["cost"], net_pnl=core["ending_equity"] - equity
        )
    return result
