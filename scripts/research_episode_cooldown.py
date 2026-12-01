#!/usr/bin/env python3
"""Replay a frozen round-trip loss cooldown against an offline Alpaca Paper capture."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ZERO = Decimal(0)
SELL_FEE_RATE = Decimal("0.0000206")
FILL_FEE = Decimal("0.0001")
STRESS_RATE = Decimal("0.0005")


def time(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Timestamps must have a timezone")
    return stamp.astimezone(NY)


@dataclass
class Episode:
    symbol: str
    submitted: datetime
    opened: datetime
    quantity: Decimal = ZERO
    cash: Decimal = ZERO
    turnover: Decimal = ZERO
    fees: Decimal = ZERO
    closed: datetime | None = None
    skipped: bool = False

    def fill(self, signed, price, tape_fraction):
        self.quantity += signed
        self.cash -= signed * price
        self.turnover += abs(signed) * price
        self.fees += max(-signed, ZERO) * price * SELL_FEE_RATE + tape_fraction * FILL_FEE


def episodes_from_tape(fills, submissions, anchor):
    """Split reversals and reconcile starting inventory backwards to a verified flat anchor."""
    sequences = defaultdict(list)
    running = defaultdict(lambda: ZERO)
    last_side = {}
    seen = set()
    for fill in sorted(fills, key=lambda row: time(row["transaction_time"])):
        symbol = fill["symbol"]
        stamp = time(fill["transaction_time"])
        submitted = time(submissions[fill["order_id"]])
        qty, price = Decimal(fill["qty"]), Decimal(fill["price"])
        side = fill["side"]
        if (fill["activity_type"] != "FILL" or fill["id"] in seen or price <= 0 or qty <= 0
                or side not in {"buy", "buy_to_cover", "sell", "sell_short"} or submitted > stamp):
            raise ValueError("Invalid, duplicated, or chronologically inconsistent fill")
        seen.add(fill["id"])
        signed = qty if side in {"buy", "buy_to_cover"} else -qty
        if stamp <= anchor:
            running[symbol] += signed
        prior_stamp, prior_signed = last_side.get(symbol, (None, ZERO))
        if prior_stamp == stamp and prior_signed * signed < 0:
            raise ValueError("Opposite-side fills at the same timestamp cannot be sequenced")
        last_side[symbol] = stamp, signed
        sequence = sequences[symbol]
        active = sequence[-1] if sequence and sequence[-1].closed is None else None
        if active and active.quantity * signed < 0:
            closing_size = min(abs(active.quantity), qty)
            closing = closing_size if signed > 0 else -closing_size
            active.fill(closing, price, closing_size / qty)
            if not active.quantity:
                active.closed = stamp
                active = None
            signed -= closing
        if signed:
            if active is None:
                active = Episode(symbol, submitted, stamp)
                sequence.append(active)
            active.fill(signed, price, abs(signed) / qty)
    if any(running.values()):
        raise ValueError("Net fills to the verified flat broker snapshot do not support starting flat")
    return sequences


def apply_cooldown(sequences, first_session=None):
    triggers = []
    for symbol, sequence in sequences.items():
        windows = []
        previous_day = None
        loss_streak = 0
        for episode in sequence:
            episode.skipped = any(start < episode.submitted < end for start, end in windows)
            if episode.skipped or episode.closed is None:
                continue
            if first_session is not None and episode.closed.date() < first_session:
                continue
            day = episode.closed.date()
            if day != previous_day:
                loss_streak = 0
                previous_day = day
            loss_streak = loss_streak + 1 if episode.cash - episode.fees < 0 else 0
            if loss_streak == 2:
                windows.append((episode.closed, episode.closed + timedelta(minutes=30)))
                triggers.append({"symbol": symbol, "started_et": episode.closed.isoformat()})
                loss_streak = 0
    return triggers


def money(value):
    return float(round(value, 2))


def run(capture, receipt_path):
    def read(name):
        return json.loads((capture / name).read_text())

    anchor = json.loads(receipt_path.read_text())
    if anchor["runtime"]["positions"] != [] or anchor["runtime"]["open_orders"] != 0:
        raise ValueError("A flat broker position and order receipt is required")
    account = read("account_days.json")
    fills = read("episode_raw_fills.json")
    sequences = episodes_from_tape(fills, read("episode_submissions.json"), time(anchor["collected_et"]))
    triggers = apply_cooldown(sequences)
    sessions = [r["date"] for r in account["rows"]]
    by_day = defaultdict(list)
    cross_day_skips = []
    open_episodes = []
    for symbol, sequence in sequences.items():
        for ep in sequence:
            if ep.closed is None:
                open_episodes.append(dict(symbol=symbol, opened_et=ep.opened.isoformat(),
                                          quantity=str(ep.quantity), skipped=ep.skipped))
                continue
            close_day = str(ep.closed.date())
            # Broker late holiday executions accrue to the subsequent equity reporting session.
            reporting_day = next(d for d in sessions if d >= close_day)
            by_day[reporting_day].append(ep)
            if ep.skipped and ep.opened.date() != ep.closed.date():
                cross_day_skips.append(dict(symbol=symbol, opened_et=ep.opened.isoformat(),
                                            closed_et=ep.closed.isoformat(), gross=money(ep.cash)))
    rows = []
    for day in sessions:
        eps = by_day[day]
        skipped = [ep for ep in eps if ep.skipped]
        base = sum((ep.cash for ep in eps), ZERO)
        delta = -sum((ep.cash for ep in skipped), ZERO)
        skipped_notional = sum((ep.turnover for ep in skipped), ZERO)
        total_notional = sum((ep.turnover for ep in eps), ZERO)
        rows.append(dict(date=day, complete_episodes=len(eps), skipped=len(skipped),
                         baseline_closed_gross=money(base), cooldown_closed_gross=money(base+delta),
                         delta_zero_fee_credit=money(delta), skipped_turnover=money(skipped_notional),
                         missed_gross_wins=money(sum((max(ep.cash, ZERO) for ep in skipped), ZERO)),
                         avoided_gross_losses=money(sum((max(-ep.cash, ZERO) for ep in skipped), ZERO)),
                         candidate_additional_slippage_5bp=money(STRESS_RATE*(total_notional-skipped_notional)),
                         baseline_additional_slippage_5bp=money(STRESS_RATE*total_notional),
                         delta_if_both_stressed_5bp=money(delta+STRESS_RATE*skipped_notional)))
    return dict(method="Whole-campaign replay on original Paper fills, fixed original sizes and prices. "
                       "Main uplift credits no fee savings. Same extra 5bp per side is a separate stress. "
                       "Closed-episode columns use exit-session attribution. Across overnight skips these "
                       "are not daily NAV deltas. Unfinished episodes excluded from both comparison arms.",
                as_of_et=account["as_of_et"], flat_anchor_et=anchor["collected_et"],
                loss_trigger_fee_model="20.60 USD per million sell notional + 0.0001 per fill",
                fill_count=len(fills), rows=rows, open_episodes=open_episodes,
                cross_day_skips=cross_day_skips, triggers=triggers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--flat-receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.capture, args.flat_receipt)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
