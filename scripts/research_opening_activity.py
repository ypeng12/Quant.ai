"""Offline study of opening dollar-volume selection with same-rule universe controls.

Inputs are full-session Alpaca SIP captures from the accompanying research receipt.
Bar timestamps label the start. The decision bar's close can only trade at a later open.
"""

import argparse
import csv
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
import gzip
import json
import math
from pathlib import Path
import random
from statistics import mean, median
from zoneinfo import ZoneInfo


NY = ZoneInfo("America/New_York")
COMMON = {"NVDA", "SNDK", "TSLA"}
WINDOWS = {
    "earlier": ("2025-11-20", "2026-09-11"),
    "development": ("2026-09-14", "2026-10-27"),
    "later": ("2026-10-28", "2026-11-19"),
}
INITIAL = 50_000.0


@dataclass(frozen=True)
class Opportunity:
    symbol: str
    ratio: float
    side: int = 0
    signal_close: float = 0.0
    entry: float = 0.0
    exit: float = 0.0
    entry_slot: int = -1
    exit_slot: int = -1
    open_at_cutoff: bool = False
    pending_action: str = ""


def slots(rows, day):
    bars = {}
    for timestamp, op, high, low, close, volume in rows:
        stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(NY)
        offset = stamp.hour * 60 + stamp.minute - 570
        if (
            stamp.date().isoformat() != day
            or not 0 <= offset <= 385
            or offset % 5
            or stamp.second
            or offset // 5 in bars
            or not 0 < low <= min(op, close) <= max(op, close) <= high
            or volume < 0
        ):
            raise ValueError(f"Malformed five-minute bar on {day} at {timestamp}")
        bars[offset // 5] = (op, high, low, close, volume)
    return bars


def opportunity(symbol, ratio, bars, *, terminal_slot=77, mark_partial=False, session_exit_slot=77):
    """Replay up to the last supplied complete bar, including unfilled signals at the cutoff."""
    if not 2 <= terminal_slot <= session_exit_slot <= 77 or (terminal_slot != session_exit_slot and not mark_partial):
        raise ValueError("Partial sessions require an explicit mark-to-market request")
    if mark_partial and terminal_slot not in bars:
        raise ValueError("Missing the cutoff bar needed for an as-of mark")
    opening = [bars[i] for i in range(3)]
    high = max(bar[1] for bar in opening)
    low = min(bar[2] for bar in opening)
    midpoint = (high + low) / 2
    delta = opening[-1][3] - opening[0][0]
    side = 1 if delta > 0 else -1 if delta < 0 else 0
    # Eligibility/rank is determined by 09:45, regardless of subsequent bars or fills.
    for slot in range(3, min(23, terminal_slot) + 1):
        if slot not in bars:
            continue
        close = bars[slot][3]
        if not ((side == 1 and close > high) or (side == -1 and close < low)):
            continue
        next_slot = next(
            (i for i in range(slot + 1, min(24, terminal_slot) + 1) if i in bars), None
        )
        if next_slot is None:
            if mark_partial and terminal_slot < 24:
                return Opportunity(symbol, ratio, side, close, pending_action="entry")
            break
        exit_slot = session_exit_slot if terminal_slot == session_exit_slot else None
        pending = "exit" if terminal_slot + 1 == session_exit_slot else ""
        for i in range(next_slot, min(terminal_slot + 1, session_exit_slot)):
            if i in bars and side * (bars[i][3] - midpoint) <= 0:
                exit_slot = next(
                    (j for j in range(i + 1, terminal_slot + 1) if j in bars), None
                )
                pending = "" if exit_slot is not None else "exit"
                break
        if exit_slot is None and mark_partial and terminal_slot < session_exit_slot:
            return Opportunity(
                symbol,
                ratio,
                side,
                close,
                bars[next_slot][0],
                bars[terminal_slot][3],
                next_slot,
                terminal_slot,
                open_at_cutoff=True,
                pending_action=pending,
            )
        if exit_slot not in bars:
            raise ValueError(f"Cannot value an exit for {symbol}, slot {exit_slot}")
        return Opportunity(
            symbol,
            ratio,
            side,
            close,
            bars[next_slot][0],
            bars[exit_slot][0],
            next_slot,
            exit_slot,
        )
    return Opportunity(symbol, ratio)


def load_candidates(source):
    meta = json.loads((source / "calendar.json").read_text())
    history = {s: deque(maxlen=14) for s in meta["symbols"]}
    result = {}
    for day in meta["days"]:
        data = json.loads(
            gzip.decompress((source / "sessions" / f"{day}.json.gz").read_bytes())
        )
        if data["day"] != day or data["feed"] != "sip" or data["adjustment"] != "raw":
            raise ValueError(f"Inconsistent source on {day}")
        candidates = []
        for symbol, previous in history.items():
            bars = slots(data["bars"].get(symbol, []), day)
            value = (
                sum(bars[i][3] * bars[i][4] for i in range(3))
                if all(i in bars for i in range(3))
                else None
            )
            if (
                value is not None
                and len(previous) == 14
                and None not in previous
                and median(previous) > 0
            ):
                ratio = value / median(previous)
                if ratio >= 1:
                    candidates.append(opportunity(symbol, ratio, bars))
            previous.append(value)
        result[day] = sorted(candidates, key=lambda x: (-x.ratio, x.symbol))
    return result


def replay(days, bps, universe=None, rng=None):
    equity = peak = INITIAL
    daily, fills = [], []
    drawdown = 0.0
    for day, candidates in days:
        eligible = [x for x in candidates if universe is None or x.symbol in universe]
        chosen = (
            eligible[:2] if rng is None else rng.sample(eligible, min(len(eligible), 2))
        )
        start = equity
        cost = gross = 0.0
        for trade in chosen:
            if not trade.side:
                continue
            qty = math.floor(0.45 * start / trade.signal_close)
            if not qty:
                continue
            friction = qty * (trade.entry + trade.exit) * bps / 10000
            profit = qty * trade.side * (trade.exit - trade.entry)
            cost += friction
            gross += profit
            if rng is None:
                fills.append(
                    dict(
                        date=day,
                        shares=qty * trade.side,
                        gross=profit,
                        cost=friction,
                        net=profit - friction,
                        **asdict(trade),
                    )
                )
        equity += gross - cost
        peak = max(equity, peak)
        drawdown = min(drawdown, equity / peak - 1)
        daily.append(
            dict(
                date=day,
                opening_equity=start,
                equity=equity,
                gross=gross,
                cost=cost,
                net=gross - cost,
                eligible=len(eligible),
                selected=",".join(x.symbol for x in chosen),
            )
        )
    if rng is not None:
        return equity - INITIAL
    pnl = [r["net"] for r in daily]
    counts = {
        str(t): {
            "up": sum(round(x, 2) >= t for x in pnl),
            "down": sum(round(x, 2) <= -t for x in pnl),
        }
        for t in (2000, 3000, 10000, 20000)
    }
    assert abs(sum(x["net"] for x in fills) - (equity - INITIAL)) < 1e-6
    summary = dict(
        sessions=len(days),
        net=equity - INITIAL,
        cost=sum(x["cost"] for x in fills),
        median_daily_net=median(pnl),
        best=max(pnl),
        worst=min(pnl),
        win_days=sum(x > 0 for x in pnl),
        close_drawdown=drawdown,
        round_trips=len(fills),
        thresholds=counts,
    )
    return summary, daily, fills


def table(path, rows):
    if rows:
        with path.open("x", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    pool = load_candidates(args.input)
    args.output.mkdir(parents=True, exist_ok=False)
    summary = {}
    for window, (first, last) in WINDOWS.items():
        days = [(day, rows) for day, rows in pool.items() if first <= day <= last]
        if not days:
            raise ValueError(f"Empty {window} window")
        for label, symbols in (("original3", COMMON), ("wide24", None)):
            for bps in (2, 5):
                tag = f"{window}_{label}_{bps}bps"
                metrics, daily, fills = replay(days, bps, symbols)
                summary[tag] = metrics
                table(args.output / f"{tag}_daily.csv", daily)
                table(args.output / f"{tag}_trades.csv", fills)
        if window == "later":
            rng = random.Random(610)
            null = [replay(days, 2, rng=rng) for _ in range(1000)]
            observed = summary["later_wide24_2bps"]["net"]
            summary["conditional_stock_selection"] = dict(
                draws=len(null),
                seed=610,
                random_net_median=median(null),
                random_net_mean=mean(null),
                fraction_at_least_observed=(1 + sum(x >= observed for x in null))
                / (len(null) + 1),
                null_range=[min(null), max(null)],
                interpretation="Conditional on the realized bars and daily eligible stocks, with the same trading rule.",
            )
    (args.output / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    main()
