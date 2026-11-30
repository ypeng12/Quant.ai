"""Day-level account exits applied to an existing, whole-share research fill ledger."""

from collections import defaultdict
from collections.abc import Mapping
from math import isclose, isfinite


MODES = {"baseline", "target_only", "loss_only", "both", "trail_and_loss"}
_DOLLAR_EPS = 1e-7


def _price(bars, symbol, slot, field):
    try:
        bar = bars[symbol][slot]
        value = bar[field] if isinstance(bar, Mapping) else bar[0 if field == "o" else 3]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"Missing {field} price for {symbol} at slot {slot}") from exc
    if not isfinite(value) or value <= 0:
        raise ValueError(f"Invalid {field} price for {symbol} at slot {slot}")
    return value


def run_pnl_guard_day(
    fills,
    bars_by_symbol,
    *,
    equity=50000,
    cost_bps=5,
    mode="baseline",
    target_return=0.011,
    loss_limit=0.011,
    as_of_slot=77,
    include_marks=False,
):
    """Observe completed five-minute closes and, when triggered, flatten at the next open.

    Input quantities are signed. The archived parent's fills run in order until the
    guard takes priority over all orders at the following open. A triggered session
    stays flat. For a partial session net_pnl is after estimated exit costs at the
    last completed close; fees includes only fills actually booked by that cutoff.
    Dollar extrema include the initial zero. The last regular slot is 77 (15:55 ET).
    """
    if mode not in MODES:
        raise ValueError(f"Unknown account exit mode {mode!r}")
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Positive starting equity and finite nonnegative costs are required")
    if not all(isfinite(x) and x > 0 for x in (target_return, loss_limit)):
        raise ValueError("Target and loss limit must be finite positive fractions")
    if type(as_of_slot) is not int or not -1 <= as_of_slot <= 77:
        raise ValueError("Invalid five-minute cutoff")

    by_slot = defaultdict(list)
    for fill in fills:
        slot = fill["slot"]
        if type(slot) is not int or not 0 <= slot <= 77:
            raise ValueError("Invalid archived fill slot")
        if slot <= as_of_slot:
            by_slot[slot].append(fill)

    rate = cost_bps / 10000
    target = equity * target_return
    loss = equity * loss_limit
    cash = equity
    fees = 0.0
    positions = {}
    executed = []
    marks = []
    peak = trough = pnl = 0.0
    target_slot = trigger_slot = reason = exit_slot = None

    def book(symbol, quantity, price, fee, fill):
        nonlocal cash, fees
        cash -= quantity * price + fee
        fees += fee
        remaining = positions.get(symbol, 0) + quantity
        if remaining:
            positions[symbol] = remaining
        else:
            positions.pop(symbol, None)
        executed.append(fill)

    for slot in range(as_of_slot + 1):
        if trigger_slot is not None and exit_slot is None:
            for symbol, quantity in list(positions.items()):
                price = _price(bars_by_symbol, symbol, slot, "o")
                fee = abs(quantity) * price * rate
                fill = dict(
                    symbol=symbol,
                    action="guard_exit",
                    slot=slot,
                    signal_slot=trigger_slot,
                    shares=-quantity,
                    price=price,
                    commission=fee,
                )
                book(symbol, -quantity, price, fee, fill)
            exit_slot = slot
        elif trigger_slot is None:
            for fill in by_slot[slot]:
                signal_slot = fill["signal_slot"]
                if type(signal_slot) is not int or not -1 <= signal_slot < slot:
                    raise ValueError("Archived fill must follow a completed decision")
                symbol = fill["symbol"]
                price = _price(bars_by_symbol, symbol, slot, "o")
                if not isclose(price, fill["price"], rel_tol=0, abs_tol=1e-8):
                    raise ValueError(f"Archived fill differs from the {symbol} open at slot {slot}")
                quantity = fill.get("shares", fill.get("signed_shares"))
                if type(quantity) is not int or quantity == 0:
                    raise ValueError("Archived fill needs signed nonzero whole shares")
                fee = fill.get("commission", fill.get("cost"))
                expected = abs(quantity) * price * rate
                if fee is None or not isclose(expected, fee, rel_tol=1e-12, abs_tol=1e-8) or fee < 0:
                    raise ValueError("Archived fee must match the specified cost per side")
                book(symbol, quantity, price, fee, dict(fill, shares=quantity, commission=fee))

        exposure = [q * _price(bars_by_symbol, s, slot, "c") for s, q in positions.items()]
        gross = sum(map(abs, exposure))
        pnl = cash + sum(exposure) - gross * rate - equity
        peak = max(peak, pnl)
        trough = min(trough, pnl)
        if target_slot is None and pnl >= target - _DOLLAR_EPS:
            target_slot = slot
        if include_marks:
            marks.append(dict(slot=slot, pnl=pnl, gross=gross))
        # A signal on the final close has no subsequent regular-session open.
        if trigger_slot is None and slot < 77:
            if mode in {"loss_only", "both", "trail_and_loss"} and pnl <= -loss + _DOLLAR_EPS:
                reason = "loss"
            elif mode in {"target_only", "both"} and target_slot is not None:
                reason = "target"
            elif (
                mode == "trail_and_loss"
                and target_slot is not None
                and pnl <= peak * 0.5 + _DOLLAR_EPS
            ):
                reason = "trail"
            if reason:
                trigger_slot = slot

    if as_of_slot == 77 and positions:
        raise ValueError("Full-session ledger retains inventory at the close")
    return dict(
        net_pnl=pnl,
        peak_pnl=peak,
        min_pnl=trough,
        target_hit_slot=target_slot,
        trigger_slot=trigger_slot,
        trigger_reason=reason,
        exit_slot=exit_slot,
        fees=fees,
        positions=positions,
        marks=marks,
        fills=executed,
        pending_exit=trigger_slot is not None and exit_slot is None,
    )
