"""A single-account research policy for issuer disclosures and their intraday price reaction."""

from collections import defaultdict
from math import floor, isfinite

from .session_clock import scheduled_exit_reason, validate_session_cutoff
from .opening_press import COMMON, run_opening_press_day

STRATEGY_ID = "issuer_catalyst_reaction_v1"
MODES = ("catalyst", "price_reaction", "reverse")
MIN_EXCESS = 0.002


def _bar(rows, slot):
    row = rows.get(slot)
    if (
        row is None
        or len(row) < 4
        or not all(isfinite(x) and x > 0 for x in (row[0], row[3]))
    ):
        raise ValueError(f"Missing or invalid open/close for reaction bar {slot}")
    return row


def _pressure(stocks, spy, s, i):
    first = _bar(stocks.get(s, {}), i)[0]
    last = _bar(stocks.get(s, {}), i + 1)[3]
    stock_move = last / first - 1
    market_move = _bar(spy, i + 1)[3] / _bar(spy, i)[0] - 1
    return last, stock_move, stock_move - market_move, abs(last - first) / 2


def _reaction_windows(catalysts, as_of_slot, mode, session_exit_slot):
    if mode == "price_reaction":
        catalysts = (
            dict(
                id=f"price-{s}-{i}",
                symbol=s,
                available_slot=i,
                expires_slot=session_exit_slot,
                event_type="price_only",
                direction=0,
            )
            for i in range(min(as_of_slot, session_exit_slot - 2))
            for s in COMMON
        )
    groups = defaultdict(list)
    for fact in catalysts:
        begin = fact["available_slot"]
        if type(begin) is not int or begin < 0:
            raise ValueError(
                "available_slot must be a nonnegative integer open boundary"
            )
        signal = begin + 1
        if signal > as_of_slot or signal > session_exit_slot - 2:
            continue
        if fact["symbol"] not in COMMON or fact["direction"] not in (-1, 0, 1):
            raise ValueError("Unsupported issuer or economic direction")
        boundary = signal + 1
        if boundary > fact["expires_slot"] or (
            fact.get("cancel_slot") is not None and boundary >= fact["cancel_slot"]
        ):
            continue
        groups[signal].append(fact)
    return groups


def _core_at(bars, ratios, equity, cost, cutoff, session_exit_slot):
    return run_opening_press_day(
        bars, ratios, equity=equity, cost_bps=cost, as_of_slot=cutoff, session_exit_slot=session_exit_slot
    )


def _core_committed(core, slot):
    # A close decision owns the capital before its next-open order is filled.
    if core["positions"] or core["pending"]:
        return True
    return slot < 24 and bool(core["events"])


def _choose(bars, ratios, spy, groups, equity, cost, decisions, session_exit_slot):
    for slot, facts in sorted(groups.items()):
        choices = []
        for fact in sorted(facts, key=lambda f: (f["symbol"], str(f["id"]))):
            s = fact["symbol"]
            close, move, excess, distance = _pressure(bars, spy, s, slot - 1)
            side = 1 if excess > 0 else -1
            reason = "matched"
            if abs(excess) + 1e-12 < MIN_EXCESS or side * move <= 0:
                reason = "weak_or_divergent_price_reaction"
            elif fact["direction"] not in (0, side):
                reason = "fundamental_price_conflict"
            # No revision clocks or post-cutoff source metadata in the signal trace.
            decision = dict(
                slot=slot,
                symbol=s,
                id=str(fact["id"]),
                event_type=fact["event_type"],
                direction=fact["direction"],
                available_slot=fact["available_slot"],
                issuer_return=move,
                excess_return=excess,
                reaction_side=side,
                reason=reason,
            )
            decisions.append(decision)
            if reason == "matched":
                choices.append((decision, close, distance))
        if not choices:
            continue
        core = _core_at(bars, ratios, equity, cost, slot, session_exit_slot)
        if core["state"] == "unavailable":
            raise ValueError(core["reason"])
        if _core_committed(core, slot):
            for decision, _, _ in choices:
                decision["reason"] = "opening_strategy_has_priority"
            continue
        capital = equity if core["ending_equity"] is None else core["ending_equity"]
        affordable = []
        for choice in choices:
            if 0.35 * capital >= choice[1]:
                affordable.append(choice)
            else:
                choice[0]["reason"] = "insufficient_capital_for_one_share"
        choices = affordable
        if not choices:
            continue
        choices.sort(
            key=lambda x: (-abs(x[0]["excess_return"]), x[0]["symbol"], x[0]["id"])
        )
        for decision, _, _ in choices[1:]:
            decision["reason"] = "another_event_ranked_first"
        return core, choices[0]
    return None


def _follow_through(price, market, entry, benchmark_entry, side):
    stock_move = price / entry - 1
    excess = stock_move - (market / benchmark_entry - 1)
    return side * stock_move > 0 and side * excess > 0


def _event_book(core, choice, bars, spy, equity, cost_bps, as_of_slot, mode, decisions, session_exit_slot):
    signal, signal_price, half_move = choice
    signal["reason"] = "selected"
    side = -signal["reaction_side"] if mode == "reverse" else signal["reaction_side"]
    symbol, start = signal["symbol"], signal["slot"]
    selected = dict(signal, trade_side=side, stop_price=signal_price - side * half_move)
    capital = equity if core["ending_equity"] is None else core["ending_equity"]
    rate = cost_bps / 10000
    events, marks = list(core["events"]), list(core["marks"])
    positions, lots = {}, {}
    cash = capital
    entry_slot = start + 1
    deadline = min(entry_slot + 12, session_exit_slot)
    quantity = floor(0.35 * capital / signal_price)
    pending = (
        [
            dict(
                symbol=symbol,
                sleeve="catalyst_base",
                shares=side * quantity,
                reason="confirmed_issuer_event",
                signal_slot=start,
            )
        ]
        if quantity
        else []
    )
    if not marks or marks[-1]["slot"] != start:
        marks.append(dict(slot=start, equity=cash, gross_exposure=0.0))
    confirmed = 0
    last = signal_price
    entry = market_entry = None
    closed = False

    def fill(sleeve, q, op, i, intent, opening):
        nonlocal cash
        fee = abs(q) * op * rate
        cash -= q * op + fee
        if opening:
            lots[sleeve] = q
        else:
            del lots[sleeve]
        events.append(
            dict(
                kind="fill",
                symbol=symbol,
                sleeve=sleeve,
                slot=i,
                action="entry" if opening else "exit",
                signed_shares=q,
                price=op,
                cost=fee,
                reason=intent["reason"],
                signal_slot=intent["signal_slot"],
                source_id=signal["id"],
            )
        )

    for slot in range(entry_slot, as_of_slot + 1):
        if closed or not (pending or lots):
            marks.append(dict(slot=slot, equity=cash, gross_exposure=0.0))
            continue
        stock_bar, market_bar = _bar(bars[symbol], slot), _bar(spy, slot)
        op, last = stock_bar[0], stock_bar[3]
        if pending:
            (intent,) = pending
            pending = []
            sleeve = intent["sleeve"]
            if sleeve == "all":
                for leg, q in list(lots.items()):
                    fill(leg, -q, op, slot, intent, False)
                closed = True
            elif sleeve == "catalyst_base":
                q = min(abs(intent["shares"]), floor(0.35 * capital / op))
                if q:
                    fill(sleeve, side * q, op, slot, intent, True)
                    entry, market_entry = op, market_bar[0]
            elif _follow_through(op, market_bar[0], entry, market_entry, side):
                gross = abs(sum(lots.values())) * op
                wealth = cash + sum(lots.values()) * op
                remaining = (0.60 * wealth - gross) / (1 + 0.60 * rate)
                q = max(
                    0,
                    min(
                        abs(intent["shares"]),
                        floor(min(0.25 * capital, remaining) / op),
                    ),
                )
                if q:
                    fill(sleeve, side * q, op, slot, intent, True)
        shares = sum(lots.values())
        wealth = cash + shares * last
        marks.append(
            dict(slot=slot, equity=wealth, gross_exposure=abs(shares * last) / wealth)
        )
        if not shares:
            continue
        if slot + 1 >= deadline or side * (last - selected["stop_price"]) <= 0:
            reason = (
                scheduled_exit_reason(session_exit_slot)
                if slot + 1 == session_exit_slot
                else (
                    "event_time_exit"
                    if slot + 1 >= deadline
                    else "event_midpoint_failed"
                )
            )
            pending = [
                dict(
                    symbol=symbol,
                    sleeve="all",
                    shares=-shares,
                    reason=reason,
                    signal_slot=slot,
                )
            ]
            continue
        confirmed = (
            confirmed + 1
            if _follow_through(last, market_bar[3], entry, market_entry, side)
            else 0
        )
        if confirmed >= 2 and "catalyst_press" not in lots and slot + 2 < deadline:
            room = max(0, (0.60 * wealth - abs(shares * last)) / (1 + 0.60 * rate))
            q = floor(min(0.25 * capital, room) / last)
            if q:
                pending = [
                    dict(
                        symbol=symbol,
                        sleeve="catalyst_press",
                        shares=side * q,
                        reason="issuer_follow_through",
                        signal_slot=slot,
                    )
                ]
    shares = sum(lots.values())
    if shares:
        positions[symbol] = shares
    ending = cash + shares * last
    return dict(
        strategy_id=STRATEGY_ID,
        mode=mode,
        state="complete" if as_of_slot == session_exit_slot else "as_of",
        net_pnl=ending - equity,
        ending_equity=ending,
        events=events,
        pending=pending,
        positions=positions,
        cost=sum(e["cost"] for e in events),
        marks=marks,
        core_used=bool(core["events"]),
        decisions=decisions,
        selected_catalyst=selected,
        catalyst_net_pnl=ending - capital,
    )


def run_catalyst_day(
    bars_by_symbol,
    opening_ratios,
    spy_bars,
    catalysts,
    *,
    equity=50000.0,
    cost_bps=2.0,
    as_of_slot=77,
    session_exit_slot=77,
    mode="catalyst",
):
    """Use the first qualifying setup, while keeping an already committed opening account intact.

    Slot zero begins at 09:30 New York time. Only completed bars through as_of_slot
    may affect this result. Event availability, expiry and cancellation use bar-open
    boundaries. With no qualifying event the full opening strategy runs normally.
    """
    validate_session_cutoff(as_of_slot, session_exit_slot)
    if mode not in MODES:
        raise ValueError("Invalid strategy mode or last completed five-minute slot")
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Positive capital and nonnegative finite costs are required")
    decisions = []
    groups = _reaction_windows(catalysts, as_of_slot, mode, session_exit_slot)
    chosen = _choose(
        bars_by_symbol, opening_ratios, spy_bars, groups, equity, cost_bps, decisions, session_exit_slot
    )
    if chosen:
        core, choice = chosen
        return _event_book(
            core,
            choice,
            bars_by_symbol,
            spy_bars,
            equity,
            cost_bps,
            as_of_slot,
            mode,
            decisions,
            session_exit_slot,
        )
    core = _core_at(bars_by_symbol, opening_ratios, equity, cost_bps, as_of_slot, session_exit_slot)
    return dict(
        core,
        strategy_id=STRATEGY_ID,
        mode=mode,
        decisions=decisions,
        core_used=bool(core["events"]),
        selected_catalyst=None,
        catalyst_net_pnl=0.0,
    )
