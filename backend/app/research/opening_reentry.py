"""Offline opportunity after an opening-range trade has exited at the midpoint."""

from dataclasses import dataclass
from math import floor
from statistics import median


@dataclass(frozen=True)
class ReentrySignal:
    symbol: str
    side: int
    slot: int
    signal_price: float
    midpoint: float


def select_reentry(bars_by_symbol, ratios, selected, midpoint_exits, positions, slot):
    """Evaluate one completed bar using only fills already known at its close.

    Slot 0 opens at 09:30 New York time. midpoint_exits maps a symbol to the
    bar-open slot at which its original base position was actually closed.
    The caller must stop requesting signals once a re-entry has been committed.
    """
    if not 24 <= slot <= 41 or any(positions.values()):
        return None
    for symbol in sorted(selected, key=lambda s: (-ratios[s], s)):
        exit_slot = midpoint_exits.get(symbol)
        if exit_slot is None or slot - 1 < exit_slot:
            continue
        bars = bars_by_symbol[symbol]
        first = [bars[i] for i in range(3)]
        delta = first[-1][3] - first[0][0]
        if delta == 0:
            continue
        side = 1 if delta > 0 else -1
        high = max(x[1] for x in first)
        low = min(x[2] for x in first)
        boundary = high if side == 1 else low
        if min(side * (bars[i][3] - boundary) for i in (slot - 1, slot)) <= 0:
            continue
        if bars[slot][4] >= median(bars[i][4] for i in range(slot - 6, slot)):
            return ReentrySignal(symbol, side, slot, bars[slot][3], (high + low) / 2)
    return None


def fill_reentry(signal, day_open_equity, next_open):
    """Fixed 25% day-opening budget. An opening gap may reduce the planned shares."""
    budget = day_open_equity * 0.25
    return signal.side * min(floor(budget / signal.signal_price), floor(budget / next_open))


def should_exit(signal, completed_close):
    return signal.side * (completed_close - signal.midpoint) <= 0
