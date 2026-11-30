"""Replay the 610 core and liquid-universe issuer events in a single cash account."""

from collections import defaultdict
from math import floor, isfinite

from .catalyst_intraday import _pressure
from .catalyst_reentry import run_catalyst_reentry_day
from .opening_press import COMMON
from .universe import LIQUID_US_IEX_30

EQUITIES = frozenset(LIQUID_US_IEX_30) - set("SPY QQQ IWM XLK SOXX XLF".split())
NEW_ISSUERS = EQUITIES - set(COMMON)
STRATEGY_ID = "expanded_issuer_event_account_v1"


class CashBook:
    def __init__(self, equity, rate, tapes):
        self.cash = equity
        self.rate = rate
        self.tapes = tapes
        self.lots = {}
        self.fills = []
        self.cost = 0.0
        self.max_entry_gross = 0.0

    def balance(self, slot, field):
        values = [q * self.tapes[s][slot][field] for (s, _), q in self.lots.items()]
        return self.cash + sum(values), sum(map(abs, values))

    def fill(
        self,
        symbol,
        sleeve,
        requested,
        price,
        slot,
        action,
        signal_slot,
        reason,
        source=None,
    ):
        key = symbol, sleeve
        if action == "exit":
            qty = -self.lots.pop(key, 0)
        else:
            if key in self.lots:
                raise ValueError("Duplicate open lot in shared account")
            wealth, gross = self.balance(slot, 0)
            room = (0.95 * wealth - gross) / (1 + 0.95 * self.rate)
            if symbol in NEW_ISSUERS:
                name_exposure = (
                    abs(sum(q for (s, _), q in self.lots.items() if s == symbol))
                    * price
                )
                room = min(
                    room, (0.75 * wealth - name_exposure) / (1 + 0.75 * self.rate)
                )
            qty = min(abs(requested), max(0, floor(room / price)))
            qty *= 1 if requested > 0 else -1
            if qty:
                self.lots[key] = qty
        if not qty:
            return 0
        cost = abs(qty) * price * self.rate
        self.cash -= qty * price + cost
        self.cost += cost
        self.fills.append(
            dict(
                symbol=symbol,
                sleeve=sleeve,
                slot=slot,
                action=action,
                signed_shares=qty,
                price=price,
                cost=cost,
                reason=reason,
                signal_slot=signal_slot,
                source_id=source,
            )
        )
        if action == "entry":
            wealth, gross = self.balance(slot, 0)
            if gross > 0.95 * wealth + 1e-7:
                raise ValueError("Opening fill exceeds combined gross exposure limit")
            self.max_entry_gross = max(self.max_entry_gross, gross / wealth)
        return qty


def _windows(events, cutoff):
    windows = defaultdict(list)
    for row in events:
        start = row["available_slot"]
        if type(start) is not int or start < 0:
            raise ValueError(
                "Availability must be a nonnegative five-minute open boundary"
            )
        decision = start + 1
        if decision > min(cutoff, 75):
            continue
        if row["symbol"] not in NEW_ISSUERS or row["direction"] not in (-1, 0, 1):
            raise ValueError(
                "Unsupported issuer in expansion sleeve or invalid event direction"
            )
        boundary = decision + 1
        if boundary <= row["expires_slot"] and (
            row.get("cancel_slot") is None or boundary < row["cancel_slot"]
        ):
            windows[decision].append(row)
    return windows


def _choose(rows, trades, tapes, market, slot, reverse):
    matches = []
    for row in rows:
        s = row["symbol"]
        if s in trades:
            continue
        close, move, excess, half = _pressure(tapes, market, s, slot - 1)
        sign = 1 if excess > 0 else -1
        if (
            abs(excess) + 1e-12 < 0.005
            or sign * move <= 0
            or row["direction"] not in (0, sign)
        ):
            continue
        side = -sign if reverse else sign
        matches.append(
            dict(
                symbol=s,
                side=side,
                source_id=str(row["id"]),
                event_type=row["event_type"],
                excess_return=excess,
                fundamental_side=row["direction"],
                signal_slot=slot,
                signal_close=close,
                stop=close - side * half,
            )
        )
    return (
        min(
            matches,
            key=lambda m: (-abs(m["excess_return"]), m["symbol"], m["source_id"]),
        )
        if matches
        else None
    )


def _continues(price, market, position):
    sign = position["side"]
    move = price / position["entry_price"] - 1
    extra = move - (market / position["market_entry"] - 1)
    return (
        sign * move > 0
        and sign * extra > 0
        and sign * (price - position["signal_close"]) > 0
    )


def _core_orders(book, orders, slot, action):
    for order in orders:
        if order["action"] != action:
            continue
        s, sleeve = order["symbol"], order["sleeve"]
        parent = {"press": "base", "catalyst_press": "catalyst_base"}.get(sleeve)
        if action == "entry" and parent and (s, parent) not in book.lots:
            continue
        book.fill(
            s,
            sleeve,
            order["signed_shares"],
            order["price"],
            slot,
            action,
            order["signal_slot"],
            order["reason"],
            order.get("source_id"),
        )


def run_expanded_event_day(
    tapes,
    ratios,
    spy,
    core_events,
    expanded_events,
    *,
    equity=50_000,
    cost_bps=5,
    as_of_slot=77,
    reverse=False,
    concentrate=False,
):
    """Keep the core's causal trade requests, clipping each fill to currently available capital.

    Core and expansion symbols are disjoint. The price used to plan a share count is
    the decision close. Each later fill uses a new opening price and the same cash book.
    """
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Positive equity and finite nonnegative costs required")
    core = run_catalyst_reentry_day(
        tapes,
        ratios,
        spy,
        core_events,
        equity=equity,
        cost_bps=cost_bps,
        as_of_slot=as_of_slot,
    )
    if core["state"] == "unavailable":
        return dict(
            strategy_id=STRATEGY_ID,
            state="unavailable",
            reason=core["reason"],
            net_pnl=None,
        )
    orders = defaultdict(list)
    reference_fills = core["events"]
    if concentrate:
        from .relative_strength_sizing import allocate_fills

        reference_fills = allocate_fills(
            reference_fills,
            tapes,
            spy,
            equity=equity,
            cost_bps=cost_bps,
            as_of_slot=as_of_slot,
            mode="selective",
            include_marks=False,
        )["fills"]
    for fill in reference_fills:
        orders[fill["slot"]].append(fill)
    windows = _windows(expanded_events, as_of_slot)
    book = CashBook(equity, cost_bps / 10000, tapes)
    traded = set()
    position = pending = None
    decisions, marks = [], []
    for slot in range(as_of_slot + 1):
        _core_orders(book, orders[slot], slot, "exit")
        if pending and pending["action"] == "exit":
            for leg in ("issuer_base", "issuer_add"):
                book.fill(
                    position["symbol"],
                    leg,
                    0,
                    tapes[position["symbol"]][slot][0],
                    slot,
                    "exit",
                    pending["signal_slot"],
                    pending["reason"],
                    position["source_id"],
                )
            pending = position = None
        _core_orders(book, orders[slot], slot, "entry")
        if pending:
            signed = pending["shares"]
            s = pending["symbol"]
            op = tapes[s][slot][0]
            addition = pending["action"] == "add"
            if not addition or _continues(op, spy[slot][0], position):
                leg = "issuer_add" if addition else "issuer_base"
                q = min(abs(signed), floor(equity * (0.30 if addition else 0.45) / op))
                filled = book.fill(
                    s,
                    leg,
                    q * pending["side"],
                    op,
                    slot,
                    "entry",
                    pending["signal_slot"],
                    "relative_follow_through" if addition else "issuer_event_breakout",
                    pending["source_id"],
                )
                if filled and not addition:
                    position = dict(
                        pending,
                        entry_slot=slot,
                        entry_price=op,
                        market_entry=spy[slot][0],
                        consecutive=0,
                    )
                    traded.add(s)
            pending = None
        wealth, gross = book.balance(slot, 3)
        if wealth <= 0:
            raise ValueError("Nonpositive marked account equity")
        marks.append(dict(slot=slot, equity=wealth, gross_exposure=gross / wealth))
        if position:
            s, side = position["symbol"], position["side"]
            rows = tapes[s]
            close = rows[slot][3]
            stop = position["stop"]
            if slot - position["entry_slot"] >= 6:
                if side > 0:
                    stop = max(stop, min(rows[i][2] for i in range(slot - 6, slot)))
                else:
                    stop = min(stop, max(rows[i][1] for i in range(slot - 6, slot)))
            if slot == 76 or side * (close - stop) <= 0:
                pending = dict(
                    action="exit",
                    symbol=s,
                    signal_slot=slot,
                    reason="scheduled_1555" if slot == 76 else "event_trend_exit",
                )
            else:
                position["consecutive"] = (
                    position["consecutive"] + 1
                    if _continues(close, spy[slot][3], position)
                    else 0
                )
                if (
                    position["consecutive"] >= 2
                    and (s, "issuer_add") not in book.lots
                    and slot < 75
                ):
                    pending = dict(
                        action="add",
                        symbol=s,
                        side=side,
                        signal_slot=slot,
                        source_id=position["source_id"],
                        shares=side * floor(0.30 * equity / close),
                    )
        elif len(traded) < 2 and windows[slot]:
            candidate = _choose(windows[slot], traded, tapes, spy, slot, reverse)
            if candidate:
                decisions.append(candidate)
                pending = dict(
                    candidate,
                    action="entry",
                    shares=candidate["side"]
                    * floor(0.45 * equity / candidate["signal_close"]),
                )
    if as_of_slot == 77 and (book.lots or pending):
        raise ValueError("Session ended with unsettled shared-account positions")
    ending = marks[-1]["equity"] if marks else equity
    positions = {
        s: sum(q for (name, _), q in book.lots.items() if name == s)
        for s, _ in book.lots
    }
    return dict(
        strategy_id=STRATEGY_ID,
        state="complete" if as_of_slot == 77 else "as_of",
        reverse=reverse,
        concentrated_core=concentrate,
        net_pnl=ending - equity,
        ending_equity=ending,
        cost=book.cost,
        events=book.fills,
        expansion_orders=[pending] if pending else [],
        core_intents=core["pending"],
        positions=positions,
        decisions=decisions,
        marks=marks,
        max_gross_after_entry=book.max_entry_gross,
    )
