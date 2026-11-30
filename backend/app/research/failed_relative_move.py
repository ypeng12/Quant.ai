"""Replay partial exits when an open position and its relative return both reverse."""

from collections import defaultdict
from dataclasses import dataclass
from math import floor, isclose, isfinite

from .intraday_pnl_guard import _price
from .relative_strength_sizing import BASE, GROSS_LIMIT


@dataclass
class Lot:
    shares: int
    original_shares: int
    entry: float
    slot: int


@dataclass
class Move:
    stock_open: float
    benchmark_open: float
    adverse_closes: int = 0
    cut_requested: bool = False


def run_failed_move_day(
    fills,
    bars_by_symbol,
    spy,
    *,
    equity=50000.0,
    cost_bps=5.0,
    leverage=1.0,
    mode="price",
    confirm=None,
    as_of_slot=77,
):
    """Replay original whole-share instructions, optionally cutting losing exposure once.

    A position is a continuous same-side holding in an issuer, including its adds.
    Two adverse closes are measured from that holding's first fill and the benchmark
    open at that time. Net open-lot P&L must be negative at the decision. In confirmed
    mode, confirm(symbol, completed_slot, side) must also be true at that decision.
    """
    if mode not in {"baseline", "price", "confirmed"}:
        raise ValueError("Unknown relative-move policy")
    if mode == "confirmed" and not callable(confirm):
        raise ValueError("Confirmed mode requires decision-time event confirmations")
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Invalid opening equity or trading cost")
    if (
        leverage not in {1, 1.5, 2}
        or type(as_of_slot) is not int
        or not -1 <= as_of_slot <= 77
    ):
        raise ValueError("Invalid buying-power scenario or five-minute cutoff")
    tape = {**bars_by_symbol, "SPY": spy}
    orders = defaultdict(list)
    for fill in fills:
        slot = fill["slot"]
        if type(slot) is not int or not 0 <= slot <= 77:
            raise ValueError("Invalid fill slot")
        if slot <= as_of_slot:
            orders[slot].append(fill)

    lots = {}
    positions = {}
    moves = {}
    pending = {}
    executed = []
    reductions = []
    cash = equity
    fees = gross_peak = gross = 0.0
    wealth = equity
    rate = cost_bps / 10000
    limit = GROSS_LIMIT * leverage

    def mark(slot, field):
        nonlocal gross_peak
        values = [
            q * _price(tape, symbol, slot, field) for symbol, q in positions.items()
        ]
        gross = sum(map(abs, values))
        gross_peak = max(gross_peak, gross)
        return cash + sum(values), gross

    def book(symbol, sleeve, quantity, price, slot, signal_slot, action):
        nonlocal cash, fees
        fee = abs(quantity) * price * rate
        cash -= quantity * price + fee
        fees += fee
        positions[symbol] = positions.get(symbol, 0) + quantity
        if not positions[symbol]:
            del positions[symbol]
            moves.pop(symbol, None)
        wealth, gross = mark(slot, "o")
        if action == "entry" and gross > limit * wealth + 1e-6:
            raise ValueError("Entry exceeds the post-cost gross limit")
        executed.append(
            dict(
                symbol=symbol,
                sleeve=sleeve,
                action=action,
                slot=slot,
                signal_slot=signal_slot,
                shares=quantity,
                price=price,
                commission=fee,
                post_fill_gross=gross,
                post_fill_equity=wealth,
            )
        )

    for slot in range(as_of_slot + 1):
        mark(slot, "o")
        # Original exits at this open already cut the closing inventory. Add only
        # the residual needed, from newest lots first, before any fresh orders.
        exiting = {
            (f["symbol"], f["sleeve"]) for f in orders[slot] if f["action"] == "exit"
        }
        for symbol, desired in pending.items():
            exiting_size = sum(
                abs(lots[k].shares) for k in exiting if k[0] == symbol and k in lots
            )
            remaining = max(0, desired - exiting_size)
            keys = sorted(
                (
                    k
                    for k in lots
                    if k[0] == symbol and k not in exiting and lots[k].shares
                ),
                key=lambda k: (lots[k].slot, k[1]),
                reverse=True,
            )
            for key in keys:
                if not remaining:
                    break
                lot = lots[key]
                amount = min(abs(lot.shares), remaining)
                quantity = -amount if lot.shares > 0 else amount
                price = _price(tape, symbol, slot, "o")
                lot.shares += quantity
                book(symbol, key[1], quantity, price, slot, slot - 1, "reduce")
                remaining -= amount
            if remaining:
                raise ValueError("Position changed before the scheduled reduction")
            if desired > exiting_size:
                reductions.append(
                    dict(
                        symbol=symbol,
                        signal_slot=slot - 1,
                        slot=slot,
                        shares=desired - exiting_size,
                    )
                )
        pending = {}

        for source in orders[slot]:
            symbol, sleeve, signal_slot = (
                source["symbol"],
                source["sleeve"],
                source["signal_slot"],
            )
            quantity = source.get("shares", source.get("signed_shares"))
            fee = source.get("commission", source.get("cost"))
            price = _price(tape, symbol, slot, "o")
            if type(signal_slot) is not int or not -1 <= signal_slot < slot:
                raise ValueError("Archived order must follow its signal")
            if (
                type(quantity) is not int
                or not quantity
                or not isclose(price, source["price"], rel_tol=0, abs_tol=1e-8)
            ):
                raise ValueError("Invalid original quantity or execution price")
            if fee is None or not isclose(
                fee, abs(quantity) * price * rate, rel_tol=1e-12, abs_tol=1e-8
            ):
                raise ValueError(
                    "Original fee differs from the requested cost scenario"
                )
            key = symbol, sleeve
            if source["action"] == "exit":
                lot = lots.pop(key)
                if lot.original_shares != -quantity:
                    raise ValueError("Original exit does not close the source sleeve")
                actual = -lot.shares
            elif source["action"] == "entry":
                if key in lots or positions.get(symbol, 0) * quantity < 0:
                    raise ValueError("Unexpected overlapping or opposite-side entry")
                wealth, gross = mark(slot, "o")
                room = max(0, (limit * wealth - gross) / (1 + limit * rate))
                size = min(abs(quantity), floor(room / price))
                if sleeve not in BASE:
                    parent = "catalyst_base" if sleeve == "catalyst_press" else "base"
                    parent_lot = lots.get((symbol, parent))
                    if not parent_lot or not parent_lot.shares:
                        size = 0
                actual = size if quantity > 0 else -size
                lots[key] = Lot(actual, quantity, price, slot)
                if actual and symbol not in positions and mode != "baseline":
                    moves[symbol] = Move(price, _price(tape, "SPY", slot, "o"))
            else:
                raise ValueError("Unknown source order action")
            if actual:
                book(symbol, sleeve, actual, price, slot, signal_slot, source["action"])

        wealth, gross = mark(slot, "c")
        for symbol, move in moves.items():
            quantity = positions[symbol]
            if slot == 77 or move.cut_requested:
                continue
            side = 1 if quantity > 0 else -1
            close = _price(tape, symbol, slot, "c")
            change = close / move.stock_open - 1
            benchmark = _price(tape, "SPY", slot, "c") / move.benchmark_open - 1
            if side * change < 0 and side * (change - benchmark) < 0:
                move.adverse_closes += 1
            else:
                move.adverse_closes = 0
            if move.adverse_closes < 2 or abs(quantity) < 2:
                continue
            # Allocate opening and prospective closing fees to the still-open shares.
            open_net = sum(
                lot.shares * (close - lot.entry)
                - abs(lot.shares) * (close + lot.entry) * rate
                for (issuer, _), lot in lots.items()
                if issuer == symbol
            )
            if open_net < 0 and (mode == "price" or confirm(symbol, slot, side)):
                pending[symbol] = abs(quantity) // 2
                move.cut_requested = True

    if as_of_slot == 77 and (positions or lots):
        raise ValueError("Unclosed source or replay inventory at end of session")
    net = wealth - equity - gross * rate
    funding = 0.0005 * max(0, gross_peak - equity)
    return dict(
        net_pnl=net,
        stress_net=net - funding,
        funding_usd=funding,
        fills=executed,
        reductions=reductions,
        fees=fees,
        gross_peak=gross_peak,
        positions=positions,
        pending_reductions=pending,
    )
