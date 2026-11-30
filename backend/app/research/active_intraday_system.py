"""Offline, causal intraday strategy rules. No broker, network or text inputs."""

from dataclasses import dataclass
from datetime import datetime
from math import copysign, floor
from statistics import fmean


SYMBOLS = ("NVDA", "SNDK", "TSLA")
VARIANTS = ("momentum_follow", "failed_breakout")


@dataclass(frozen=True)
class Bar:
    at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class Setup:
    direction: int = 0
    size: float = 0.0
    signal_close: float = 0.0
    atr: float = 0.0
    extreme: float = 0.0
    midpoint: float = 0.0
    opposite: float = 0.0
    started: int = 0

    @property
    def target(self):
        return self.size * self.direction


def average_range(bars):
    ranges = []
    for i in range(max(0, len(bars) - 6), len(bars)):
        bar = bars[i]
        prior = bars[i - 1].close if i else bar.open
        ranges.append(
            max(bar.high - bar.low, abs(bar.high - prior), abs(bar.low - prior))
        )
    return max(fmean(ranges), 1e-12)


def momentum(bars, state, leadership):
    now = bars[-1]
    atr = average_range(bars)
    mean = fmean(b.close for b in bars[-6:])
    three_bar_change = now.close - bars[-4].close
    one_bar_change = now.close - bars[-2].close
    if state.direction:
        sign = state.direction
        if (
            sign * (now.close - mean) <= -0.25 * atr
            or sign * three_bar_change <= -0.8 * atr
        ):
            return Setup(), "momentum_failed"
        if state.size == 0.60 and (
            leadership != sign or sign * one_bar_change <= -0.35 * atr
        ):
            state.size = 0.28
            return state, "trim_weaker_trend"
        if (
            state.size == 0.28
            and leadership == sign
            and sign * (now.close - state.signal_close) >= 0.5 * state.atr
            and sign * one_bar_change > 0
        ):
            state.size = 0.60
            return state, "add_confirmed_trend"
        return state, "hold"
    prior = bars[-4:-1]
    if (
        leadership == 1
        and now.close > max(b.high for b in prior)
        and three_bar_change >= 0.6 * atr
        and now.close > mean
    ):
        return Setup(1, 0.28, now.close, atr), "long_leader_breakout"
    if (
        leadership == -1
        and now.close < min(b.low for b in prior)
        and three_bar_change <= -0.6 * atr
        and now.close < mean
    ):
        return Setup(-1, 0.28, now.close, atr), "short_laggard_breakdown"
    return state, "wait"


def reversal(bars, state):
    now = bars[-1]
    if state.direction:
        sign = state.direction
        if sign * (now.close - state.extreme) <= -0.10 * state.atr:
            return Setup(), "extreme_invalidated"
        if sign * (now.close - state.opposite) >= 0:
            return Setup(), "opposite_boundary"
        if len(bars) - state.started >= 12:
            return Setup(), "time_exit"
        if (
            state.size == 0.14
            and sign * (now.close - bars[-2].close) <= -0.35 * state.atr
        ):
            return Setup(), "reversal_after_trim"
        if state.size != 0.14 and sign * (now.close - state.midpoint) >= 0:
            state.size = 0.14
            return state, "trim_at_midpoint"
        if (
            state.size == 0.28
            and sign * (now.close - state.signal_close) >= 0.4 * state.atr
        ):
            state.size = 0.60
            return state, "add_confirmed_reversal"
        return state, "hold"
    prior = bars[-7:-1]
    high = max(b.high for b in prior)
    low = min(b.low for b in prior)
    midpoint = (high + low) / 2
    close_location = (now.close - now.low) / max(now.high - now.low, 1e-12)
    failed_downside = now.low < low < now.close < midpoint and close_location >= 0.65
    failed_upside = now.high > high > now.close > midpoint and close_location <= 0.35
    if failed_downside == failed_upside:
        return state, "wait"
    return Setup(
        1 if failed_downside else -1,
        0.28,
        now.close,
        average_range(bars),
        now.low if failed_downside else now.high,
        midpoint,
        high if failed_downside else low,
        len(bars),
    ), "failed_down_break" if failed_downside else "failed_up_break"


def decide(variant, histories, setups):
    length = len(histories[SYMBOLS[0]])
    if length < (6 if variant == "momentum_follow" else 7):
        return dict.fromkeys(SYMBOLS, "warmup")
    ranks = sorted(
        SYMBOLS, key=lambda s: (histories[s][-1].close / histories[s][-4].close, s)
    )
    reasons = {}
    for symbol, bars in histories.items():
        if variant == "momentum_follow":
            leadership = 1 if symbol == ranks[-1] else -1 if symbol == ranks[0] else 0
            setups[symbol], reasons[symbol] = momentum(bars, setups[symbol], leadership)
        elif variant == "failed_breakout":
            setups[symbol], reasons[symbol] = reversal(bars, setups[symbol])
        else:
            raise ValueError(f"Unknown variant {variant}")
    return reasons


def allocate(setups):
    targets = {s: min(0.70, x.size) * x.direction for s, x in setups.items()}
    gross = sum(abs(x) for x in targets.values())
    scale = min(1.0, 0.95 / gross) if gross else 1.0
    return {s: w * scale for s, w in targets.items()}


def fill_controls(targets, existing, opens, open_equity, rate):
    """Cap queued shares using an upper bound on costs even after a target reduction."""
    maximum_cost = (
        sum((abs(targets[s]) + abs(existing[s])) * opens[s] for s in SYMBOLS) * rate
    )
    capital = open_equity - maximum_cost
    if capital <= 0:
        raise ArithmeticError("Nonpositive account capital")
    capped = {
        s: int(copysign(min(abs(n), floor(0.70 * capital / opens[s])), n))
        for s, n in targets.items()
    }
    gross = sum(abs(n) * opens[s] for s, n in capped.items())
    scale = min(1.0, 0.95 * capital / gross) if gross else 1.0
    return {s: int(q * scale) for s, q in capped.items()}
