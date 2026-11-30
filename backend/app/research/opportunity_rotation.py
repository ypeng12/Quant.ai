"""Two prescheduled issuer-momentum scans using observed five-minute stock and SPY bars."""

from math import floor, isfinite

from .universe import LIQUID_US_IEX_30

PANEL = tuple(
    sorted(set(LIQUID_US_IEX_30) - {"SPY", "QQQ", "IWM", "XLK", "SOXX", "XLF"})
)
THREE = ("NVDA", "SNDK", "TSLA")
SCANS = {5: "10:00", 47: "13:30"}
STRATEGY_ID = "liquid_relative_rotation_v1"


def _valid(row):
    return (
        row is not None
        and len(row) >= 5
        and all(isfinite(x) for x in row[:5])
        and 0 < row[2] <= min(row[0], row[3]) <= max(row[0], row[3]) <= row[1]
        and row[4] >= 0
    )


def trailing_market_metrics(tape, slot):
    """Six completed bars, split into consecutive fifteen-minute return windows."""
    segment = [tape.get(i) for i in range(slot - 5, slot + 1)]
    if not all(_valid(row) for row in segment):
        return None
    return (
        sum(r[3] * r[4] for r in segment),
        segment[2][3] / segment[0][0] - 1,
        segment[5][3] / segment[3][0] - 1,
        segment[5][3] / segment[0][0] - 1,
    )


def rotation_signal(bars_by_symbol, spy_bars, slot, mode="wide24"):
    """Rank the trailing half hour at a completed scan, without inspecting later rows."""
    if slot not in SCANS or mode not in ("wide24", "original3"):
        raise ValueError("Unsupported checkpoint or universe")
    tickers = (*PANEL, "SPY")
    observations = {}
    for symbol in tickers:
        tape = spy_bars if symbol == "SPY" else bars_by_symbol.get(symbol, {})
        metrics = trailing_market_metrics(tape, slot)
        if metrics is None:
            return dict(
                slot=slot,
                scan=SCANS[slot],
                reason="incomplete_panel",
                missing_symbol=symbol,
            )
        if metrics[0] <= 0:
            return dict(
                slot=slot,
                scan=SCANS[slot],
                reason="no_observed_turnover",
                missing_symbol=symbol,
            )
        observations[symbol] = metrics
    liquid = sorted(PANEL, key=lambda s: (-observations[s][0], s))[:12]
    benchmark = observations["SPY"]
    candidates = []
    for symbol in liquid:
        if mode == "original3" and symbol not in THREE:
            continue
        turnover, early, late, own = observations[symbol]
        side = 1 if own > 0 else -1 if own < 0 else 0
        excess = own - benchmark[3]
        if (
            side * excess + 1e-12 >= 0.005
            and side * (early - benchmark[1]) > 0
            and side * (late - benchmark[2]) > 0
        ):
            candidates.append(
                dict(
                    symbol=symbol,
                    side=side,
                    excess=excess,
                    own_return=own,
                    turnover=turnover,
                    first_excess=early - benchmark[1],
                    last_excess=late - benchmark[2],
                )
            )
    out = dict(
        slot=slot, scan=SCANS[slot], liquid=liquid, eligible_count=len(candidates)
    )
    if not candidates:
        return dict(out, reason="no_aligned_leader")
    pick = min(candidates, key=lambda c: (-abs(c["excess"]), c["symbol"]))
    return dict(out, reason="selected", **pick)


def run_opportunity_day(
    bars_by_symbol, spy_bars, *, equity=50000, cost_bps=5, as_of_slot=77, mode="wide24"
):
    """Mark one standalone account through the last completed bar (zero is 09:30).

    The selection, integer-share budget and queued exits are evaluated at a close.
    A new buy or short may fill at the next open; a price gap can reduce its shares.
    """
    if not isfinite(equity) or equity <= 0 or not isfinite(cost_bps) or cost_bps < 0:
        raise ValueError("Require positive finite equity and nonnegative finite costs")
    if (
        type(as_of_slot) is not int
        or not -1 <= as_of_slot <= 77
        or mode not in ("wide24", "original3")
    ):
        raise ValueError("Invalid cutoff or universe")
    cash, rate = float(equity), cost_bps / 10000
    holding, pending = None, None
    decisions, events, marks = [], [], []
    pnl_by_scan = dict.fromkeys(SCANS.values(), 0.0)
    for slot in range(as_of_slot + 1):
        if pending is not None:
            order, pending = pending, None
            symbol, action = order["symbol"], order["action"]
            row = bars_by_symbol[symbol].get(slot)
            if not _valid(row):
                raise ValueError(f"Missing execution bar for {symbol} at slot {slot}")
            price = row[0]
            if action == "entry":
                quantity = order["side"] * min(
                    abs(order["shares"]),
                    floor(0.80 * cash / ((1 + 0.8 * rate) * price)),
                )
            else:
                quantity = -holding["shares"]
            cost = abs(quantity) * price * rate
            before = cash
            cash -= quantity * price + cost
            if quantity:
                events.append(
                    dict(
                        symbol=symbol,
                        slot=slot,
                        action=action,
                        signed_shares=quantity,
                        price=price,
                        cost=cost,
                        reason=order["reason"],
                        signal_slot=order["signal_slot"],
                        scan=order["scan"],
                    )
                )
            if action == "entry" and quantity:
                holding = dict(
                    symbol=symbol,
                    shares=quantity,
                    start=before,
                    scan=order["scan"],
                    exit_slot=slot + 18,
                )
            elif action == "exit":
                pnl_by_scan[holding["scan"]] += cash - holding["start"]
                holding = None
        if holding:
            symbol, quantity = holding["symbol"], holding["shares"]
            rows = bars_by_symbol[symbol]
            if not _valid(rows.get(slot)):
                raise ValueError(f"Missing held bar for {symbol} at slot {slot}")
            last = rows[slot][3]
            wealth = cash + quantity * last
            prior = [rows.get(i) for i in range(slot - 3, slot)]
            if not all(_valid(r) for r in prior):
                raise ValueError(
                    f"Missing held stop history for {symbol} at slot {slot}"
                )
            broken = (
                last < min(r[2] for r in prior)
                if quantity > 0
                else last > max(r[1] for r in prior)
            )
            due = slot + 1 >= min(77, holding["exit_slot"])
            if broken or due:
                pending = dict(
                    symbol=symbol,
                    shares=-quantity,
                    action="exit",
                    reason="time_exit" if due else "trailing_break",
                    signal_slot=slot,
                    scan=holding["scan"],
                )
        else:
            wealth = cash
        if slot in SCANS:
            if pending or holding:
                raise RuntimeError("Scheduled trading windows must not overlap")
            decision = rotation_signal(bars_by_symbol, spy_bars, slot, mode)
            decisions.append(decision)
            if decision["reason"] == "selected":
                symbol, side = decision["symbol"], decision["side"]
                quantity = side * floor(0.80 * cash / bars_by_symbol[symbol][slot][3])
                if quantity:
                    pending = dict(
                        symbol=symbol,
                        side=side,
                        shares=quantity,
                        action="entry",
                        reason="relative_momentum",
                        signal_slot=slot,
                        scan=decision["scan"],
                    )
        marks.append(dict(slot=slot, equity=wealth))
    end = marks[-1]["equity"] if marks else cash
    return dict(
        strategy_id=STRATEGY_ID,
        mode=mode,
        state="complete" if as_of_slot == 77 else "as_of",
        opening_equity=equity,
        ending_equity=end,
        net_pnl=end - equity,
        cost=sum(f["cost"] for f in events),
        events=events,
        marks=marks,
        decisions=decisions,
        pending=[pending] if pending else [],
        positions={holding["symbol"]: holding["shares"]} if holding else {},
        realized_by_scan=pnl_by_scan,
    )
