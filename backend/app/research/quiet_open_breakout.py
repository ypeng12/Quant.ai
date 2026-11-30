"""Second opening-range opportunity after a quiet first 15 minutes.

Research only. Supply start-labelled 5-minute regular-session slots in NY time.
Slot 0 opens at 09:30, slot 12 at 10:30 and slot 42 at 13:00.
No account, file or network access.
"""

from dataclasses import dataclass
from statistics import median

SYMBOLS = ("NVDA", "SNDK", "TSLA")


@dataclass(frozen=True)
class QuietOpening:
    symbol: str
    activity_ratio: float
    direction: int
    high: float
    low: float

    @property
    def midpoint(self):
        return (self.high + self.low) / 2


def opening_dollar_volume(bars, length):
    """Return the total using only the specified first slots; missing stays unknown."""
    if any(slot not in bars for slot in range(length)):
        return None
    return sum(bars[slot][3] * bars[slot][4] for slot in range(length))


def activity_ratio(current, prior):
    if current is None or len(prior) != 14 or any(x is None for x in prior):
        return None
    denominator = median(prior)
    return current / denominator if denominator > 0 else None


def select_quiet_opening(bars_by_symbol, history_15m, history_60m):
    """Call at 10:30 or later, using only today's first hour and prior session totals."""
    ranked = []
    for symbol in SYMBOLS:
        bars = bars_by_symbol[symbol]
        early = activity_ratio(opening_dollar_volume(bars, 3), history_15m[symbol])
        if early is None or early >= 1:
            return None
        hour = activity_ratio(opening_dollar_volume(bars, 12), history_60m[symbol])
        if hour is None:
            return None
        ranked.append((hour, symbol))
    ratio, symbol = min(ranked, key=lambda row: (-row[0], row[1]))
    if ratio < 1:
        return None
    bars = bars_by_symbol[symbol]
    change = bars[11][3] - bars[0][0]
    return QuietOpening(
        symbol, ratio, (change > 0) - (change < 0),
        max(bars[i][1] for i in range(12)), min(bars[i][2] for i in range(12)),
    )


def entry_signal(opening, completed_slot, close):
    """The next bar may open no later than 13:00. A flat first hour gives no direction."""
    if not 12 <= completed_slot < 42:
        return False
    return (opening.direction > 0 and close > opening.high) or (
        opening.direction < 0 and close < opening.low
    )


def midpoint_exit(opening, close):
    return opening.direction * (close - opening.midpoint) <= 0
