"""Apply the frozen daily-dollar comparison to matched issuer-capped ledgers."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median


CANDIDATES = ("base", "relative_strength", "activity", "activity_and_tone")
DIAGNOSTICS = ("relative_strength_entries", "strict_610_entries")
PROTOCOL_SHA = "905425c8ad082d250643844d598c0861e859caa38b7a751fe4eea6bb7270c45e"


def metrics(rows, book):
    ledger = [row["books"][book] for row in rows]
    net = [entry["net"] for entry in ledger]
    if not all(isfinite(x) for x in net):
        raise ValueError("Missing or invalid daily return")
    total = high = drawdown = 0
    for value in net:
        total += value
        high = max(high, total)
        drawdown = max(drawdown, high - total)
    return dict(days=len(net), trading_days=sum(e["fills"] > 0 for e in ledger),
                wins=sum(x > 0 for x in net), losses=sum(x < 0 for x in net),
                flat=sum(x == 0 for x in net), total=round(total, 2),
                mean=round(total / len(net), 2), median=round(median(net), 2),
                best=round(max(net), 2), worst=round(min(net), 2),
                peak_to_trough=round(drawdown, 2), fees=round(sum(e["fees"] for e in ledger), 2),
                at_least_2k=sum(x >= 2000 for x in net), at_least_3k=sum(x >= 3000 for x in net),
                at_least_10k=sum(x >= 10000 for x in net), loss_2k=sum(x <= -2000 for x in net))


def assess(rows):
    indexed = {(r["date"], r["cost_bps_per_side"]): r for r in rows}
    days = sorted({r["date"] for r in rows})
    if len(days) <= 78 or len(indexed) != len(rows) or set(indexed) != {
            (day, cost) for day in days for cost in (5, 15)}:
        raise ValueError("Expected fully paired distinct sessions for both cost settings")
    splits = {"training": days[:-78], "assessment": days[-78:], "all": days}
    report = {}
    for name, split in splits.items():
        report[name] = {
            "first": split[0], "last": split[-1],
            "metrics": {str(cost): {book: metrics([indexed[d, cost] for d in split], book)
                                    for book in (*CANDIDATES, *DIAGNOSTICS)}
                        for cost in (5, 15)},
        }
    training = report["training"]["metrics"]["5"]
    allowed = [key for key in CANDIDATES if training[key]["worst"] >= training["base"]["worst"]
               and training[key]["loss_2k"] <= training["base"]["loss_2k"]]
    choice = max(allowed, key=lambda key: (training[key]["at_least_2k"], training[key]["total"]))
    coverage = Counter(card for d in days for card in indexed[d, 5]["observed_cards"].values())
    return dict(selected=choice, eligible_candidates=allowed, splits=report,
                signal_availability=dict(sorted(coverage.items())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("daily", type=Path)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if sha256(args.protocol.read_bytes()).hexdigest() != PROTOCOL_SHA:
        raise ValueError("Selection protocol differs from the frozen specification")
    with gzip.open(args.daily, "rt") as stream:
        result = assess(json.load(stream))
    result.update(protocol_sha256=PROTOCOL_SHA, daily_sha256=sha256(args.daily.read_bytes()).hexdigest(),
                  assessed_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
