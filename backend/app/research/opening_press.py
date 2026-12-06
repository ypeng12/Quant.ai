"""Frozen opening-activity baseline with an optional one-time, cost-aware add.

Slot 0 denotes the 09:30 five-minute bar. The caller supplies already known opening
ratios and can retain later rows in memory: the simulation reads only through
``as_of_slot``, inclusive. Positions and fills belong to this model ledger.
"""

from dataclasses import dataclass, field
from math import floor, isfinite

from .session_clock import scheduled_exit_reason, validate_session_cutoff

COMMON = ("NVDA", "SNDK", "TSLA")
SLEEVES = ("base", "press")
DEFAULT_EXIT_MODE = "midpoint"


@dataclass
class Stock:
    side: int
    high: float
    low: float
    lots: dict = field(default_factory=dict)  # sleeve -> (signed shares, entry price)
    opened: bool = False
    added: bool = False
    entry_slot: int = -1
    last_close: float | None = None
    previous_bar: int = -1
    base_order: dict | None = None
    add_order: dict | None = None
    exit_order: dict | None = None
    press_exit_order: dict | None = None
    best_press_close: float | None = None

    @property
    def shares(self):
        return sum(q for q, _ in self.lots.values())

    def midpoint_exit(self, close, slot, confirm):
        midpoint = (self.high + self.low) / 2
        if self.side * (close - midpoint) > 0:
            return False
        return not confirm or (
            self.entry_slot < slot
            and self.previous_bar == slot - 1
            and self.side * (self.last_close - midpoint) <= 0
        )

    def trailing_press_exit(self, close):
        qty, entry = self.lots["press"]
        if (
            self.best_press_close is None
            or self.side * (close - self.best_press_close) > 0
        ):
            self.best_press_close = close
        width = self.high - self.low
        peak_profit = self.side * (self.best_press_close - entry)
        giveback = self.side * (self.best_press_close - close)
        return -qty if width > 0 and peak_profit >= width and giveback >= width else 0


def _account(cash, stocks, prices):
    values = {s: x.shares * prices[s] for s, x in stocks.items() if x.shares}
    return cash + sum(values.values()), values


def _additional_shares(
    symbol, order_price, cash, stocks, prices, initial, rate, reserve, planned=None
):
    equity, values = _account(cash, stocks, prices)
    gross = sum(abs(v) for v in values.values())
    # Adding n shares costs n*price*rate, reducing the denominator at the fill.
    gross_room = (0.95 * equity - gross - reserve) / (1 + 0.95 * rate)
    name_room = (0.70 * equity - abs(values.get(symbol, 0.0))) / (1 + 0.70 * rate)
    room = min(0.25 * initial, gross_room, name_room)
    for other, exposure in values.items():
        if other != symbol and rate > 0:
            room = min(room, (equity - abs(exposure) / 0.70) / rate)
    max_shares = max(0, floor(room / order_price))
    return max_shares if planned is None else min(max_shares, planned)


def _blocked(state, reason, audit):
    return dict(
        state=state,
        reason=reason,
        selected=[],
        events=[],
        pending=[],
        positions={},
        gross_pnl=None,
        cost=None,
        net_pnl=None,
        realized_net=None,
        unrealized_pnl=None,
        ending_equity=None,
        sleeves={},
        marks=[],
        **audit,
    )


def run_opening_press_day(
    bars_by_symbol,
    opening_ratios,
    *,
    equity=50_000.0,
    cost_bps=2.0,
    as_of_slot=77,
    session_exit_slot=77,
    enable_press=True,
    press_mode="first_eligible",
    exit_mode=DEFAULT_EXIT_MODE,
    allow_opening_action=None,
):
    """Return the base and add-on cashflows, holdings and unexecuted close decisions.

    The default ``first_eligible`` adds at the first eligible signal after two
    completed post-entry bars with the original position in profit. The
    ``confirmed`` comparison also requires range distance and continuation.
    Both modes use the same close sizing and next-open fill constraints.
    By default one adverse midpoint close exits both legs. The confirm_midpoint
    mode needs two consecutive adverse closes. The trail_add mode adds a press-only
    trailing exit, and both applies the two changes together.
    An optional allow_opening_action(symbol, side, sleeve, signal_slot) controls
    positive-size entry decisions at the close. False vetoes that sleeve for
    the day. Exits always follow the selected price rule.
    """
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Positive capital and non-negative finite costs required")
    validate_session_cutoff(as_of_slot, session_exit_slot)
    if press_mode not in ("confirmed", "first_eligible"):
        raise ValueError("Unknown press mode")
    if exit_mode not in ("midpoint", "trail_add", "confirm_midpoint", "both"):
        raise ValueError("Unknown exit mode")
    confirm_midpoint = exit_mode in ("confirm_midpoint", "both")
    trail_add = exit_mode in ("trail_add", "both")
    audit = {"sentiment_decisions": []} if allow_opening_action is not None else {}
    vetoed = set()

    def action_allowed(symbol, side, sleeve, slot):
        if allow_opening_action is None:
            return True
        allowed = allow_opening_action(symbol, side, sleeve, slot)
        if type(allowed) is not bool:
            raise ValueError("allow_opening_action must return a boolean")
        audit["sentiment_decisions"].append(
            dict(symbol=symbol, side=side, sleeve=sleeve, slot=slot, allowed=allowed)
        )
        if not allowed:
            vetoed.add((symbol, sleeve))
        return allowed

    if as_of_slot < 2:
        return _blocked("waiting_for_opening", "first_three_bars_incomplete", audit)
    stocks = {}
    rate = cost_bps / 10000
    if any(
        opening_ratios.get(s) is None
        or not isfinite(opening_ratios[s])
        or opening_ratios[s] < 0
        for s in COMMON
    ):
        return _blocked("unavailable", "missing_opening_ratio", audit)
    ranked = sorted(
        (s for s in COMMON if opening_ratios[s] >= 1),
        key=lambda s: (-opening_ratios[s], s),
    )[:2]
    for s in ranked:
        rows = bars_by_symbol.get(s, {})
        if any(i not in rows for i in range(3)):
            return _blocked("unavailable", "missing_opening_bars", audit)
        first = [rows[i] for i in range(3)]
        delta = first[-1][3] - first[0][0]
        stocks[s] = Stock(
            1 if delta > 0 else -1 if delta < 0 else 0,
            max(r[1] for r in first),
            min(r[2] for r in first),
        )
    events = []
    marks = []
    cash = equity
    costs = dict.fromkeys(SLEEVES, 0.0)
    closed = dict.fromkeys(SLEEVES, 0.0)
    prices = {s: bars_by_symbol[s][2][3] for s in ranked}

    def execute(symbol, sleeve, qty, price, slot, signal, opening):
        nonlocal cash
        stock = stocks[symbol]
        fee = abs(qty) * price * rate
        cash -= qty * price + fee
        costs[sleeve] += fee
        if opening:
            stock.lots[sleeve] = (qty, price)
        else:
            prior_q, entry = stock.lots.pop(sleeve)
            assert qty == -prior_q
            closed[sleeve] += prior_q * (price - entry)
        events.append(
            dict(
                kind="fill",
                symbol=symbol,
                sleeve=sleeve,
                slot=slot,
                action="entry" if opening else "exit",
                signed_shares=qty,
                price=price,
                cost=fee,
                reason=signal["reason"],
                signal_slot=signal["signal_slot"],
            )
        )

    def reserved_for_other(symbol, slot):
        for s, x in stocks.items():
            if (
                s != symbol
                and x.side
                and not x.opened
                and (s, "base") not in vetoed
                and (slot < 23 or x.base_order is not None)
            ):
                return 0.45 * equity
        return 0.0

    for slot in range(3, as_of_slot + 1):
        current = {
            s: bars_by_symbol[s][slot] for s in ranked if slot in bars_by_symbol[s]
        }
        for s, row in current.items():
            if (
                len(row) < 4
                or not all(isfinite(p) and p > 0 for p in row[:4])
                or not row[2] <= min(row[0], row[3]) <= max(row[0], row[3]) <= row[1]
            ):
                raise ValueError("Invalid observed OHLC")
        opens = {s: r[0] for s, r in current.items()}
        # Model baseline first, including every exit; a stock can never add at its exit.
        for s, x in stocks.items():
            if s not in current:
                if slot == session_exit_slot and x.shares:
                    return _blocked("unavailable", "missing_closing_fill_price", audit)
                continue
            if x.shares and (x.exit_order or slot == session_exit_slot):
                signal = x.exit_order or dict(reason=scheduled_exit_reason(session_exit_slot), signal_slot=slot - 1)
                for sleeve, (qty, _) in list(x.lots.items()):
                    execute(s, sleeve, -qty, opens[s], slot, signal, False)
                x.exit_order = x.add_order = x.press_exit_order = None
            elif x.press_exit_order:
                signal = x.press_exit_order
                execute(s, "press", signal["shares"], opens[s], slot, signal, False)
                x.press_exit_order = None
            if x.base_order and slot <= 24:
                pending = x.base_order
                qty = pending["shares"]
                if qty:
                    execute(s, "base", qty, opens[s], slot, pending, True)
                    x.entry_slot = slot
                    x.opened = True
                x.base_order = None
        for s, x in stocks.items():
            if not x.add_order:
                continue
            p = x.add_order
            x.add_order = None
            if s not in current or x.exit_order or "base" not in x.lots or slot == session_exit_slot:
                continue
            base_entry = x.lots["base"][1]
            if x.side * (opens[s] - base_entry) <= 0:
                continue
            if any(other not in opens for other, st in stocks.items() if st.shares):
                continue
            # Before the last possible base fill (slot 24), an unopened eligible
            # companion still owns its 45% budget. Slot 23's close hasn't yet arrived.
            reserve = reserved_for_other(s, slot - 1) if slot < 24 else 0.0
            qty = _additional_shares(
                s,
                opens[s],
                cash,
                stocks,
                opens,
                equity,
                rate,
                reserve,
                abs(p["shares"]),
            )
            if qty:
                execute(s, "press", qty * x.side, opens[s], slot, p, True)
                x.added = True
                wealth, values = _account(cash, stocks, opens)
                assert sum(
                    abs(v) for v in values.values()
                ) <= 0.95 * wealth + 1e-7 and all(
                    abs(v) <= 0.70 * wealth + 1e-7 for v in values.values()
                )
        prices.update({s: r[3] for s, r in current.items()})
        for s, x in stocks.items():
            if s not in current:
                continue
            close = current[s][3]
            if (
                not x.opened
                and (s, "base") not in vetoed
                and x.base_order is None
                and slot <= 23
                and ((x.side > 0 and close > x.high) or (x.side < 0 and close < x.low))
            ):
                shares = floor(0.45 * equity / close) * x.side
                if not shares or action_allowed(s, x.side, "base", slot):
                    x.base_order = dict(
                        reason="opening_breakout", signal_slot=slot, shares=shares
                    )
            if slot >= 24:
                x.base_order = None
            if x.shares:
                if slot == session_exit_slot - 1:
                    x.exit_order = dict(reason=scheduled_exit_reason(session_exit_slot), signal_slot=slot)
                elif x.midpoint_exit(close, slot, confirm_midpoint):
                    reason = "confirmed_midpoint" if confirm_midpoint else "midpoint"
                    x.exit_order = dict(reason=reason, signal_slot=slot)
                elif trail_add and "press" in x.lots:
                    shares = x.trailing_press_exit(close)
                    if shares:
                        x.press_exit_order = dict(
                            reason="press_trailing_exit",
                            signal_slot=slot,
                            shares=shares,
                        )
        # Resolve the baseline decisions of both names before reserving their budget.
        for s, x in stocks.items():
            if s not in current:
                continue
            close = current[s][3]
            if (
                enable_press
                and x.shares
                and not x.added
                and (s, "press") not in vetoed
                and not x.exit_order
                and slot <= 47
                and x.entry_slot < slot
                and x.previous_bar == slot - 1
            ):
                threshold = 0.5 * (x.high - x.low)
                entry = x.lots["base"][1]
                advances = (
                    x.side * (close - entry) > 0 and x.side * (x.last_close - entry) > 0
                )
                confirmed = (
                    x.side * (close - entry) >= threshold
                    and x.side * (x.last_close - entry) >= threshold
                    and x.side * (close - x.last_close) > 0
                )
                if advances and (press_mode == "first_eligible" or confirmed):
                    # Final shares are reduced, never enlarged, on the following open.
                    reserve = reserved_for_other(s, slot)
                    qty = _additional_shares(
                        s, close, cash, stocks, prices, equity, rate, reserve
                    )
                    if qty and action_allowed(s, x.side, "press", slot):
                        x.add_order = dict(
                            reason="confirmed_press"
                            if press_mode == "confirmed"
                            else "first_eligible_press",
                            signal_slot=slot,
                            shares=x.side * qty,
                        )
            x.previous_bar = slot
            x.last_close = close
        wealth, values = _account(cash, stocks, prices)
        marks.append(
            dict(
                slot=slot,
                equity=wealth,
                gross_exposure=sum(abs(v) for v in values.values()) / wealth,
            )
        )
    pending = []
    for s, x in stocks.items():
        for sleeve, order in [
            ("base", x.base_order),
            ("press", x.add_order),
            ("press", x.press_exit_order),
            ("all", x.exit_order),
        ]:
            if order is not None:
                pending.append(dict(symbol=s, sleeve=sleeve, **order))
    sleeves = {}
    for which in SLEEVES:
        floating = sum(
            q * (prices[s] - entry)
            for s, x in stocks.items()
            for sleeve, (q, entry) in x.lots.items()
            if sleeve == which
        )
        sleeves[which] = dict(
            gross_pnl=closed[which] + floating,
            cost=costs[which],
            realized_net=closed[which] - costs[which],
            unrealized_pnl=floating,
            net_pnl=closed[which] + floating - costs[which],
        )
    total = {k: sum(row[k] for row in sleeves.values()) for k in sleeves["base"]}
    ending, values = _account(cash, stocks, prices)
    assert abs(ending - equity - total["net_pnl"]) < 1e-7
    if as_of_slot == session_exit_slot:
        assert not values
    return dict(
        state="complete" if as_of_slot == session_exit_slot else "as_of",
        selected=ranked,
        events=events,
        pending=pending,
        positions={s: x.shares for s, x in stocks.items() if x.shares},
        sleeves=sleeves,
        marks=marks,
        ending_equity=ending,
        **total,
        **audit,
    )
