"""Post-hoc leveraged sensitivity using the frozen position-sizing replay."""

import argparse
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_allocation_dec1 import (
    OUT, PRIVATE, PUBLIC_SEED, REFERENCE, WINDOWS, base_book, day_book, digest, inputs,
    intents, read, summarize, write,
)

LEVERAGE = (1.25, 1.50, 2.00)
PROTOCOL = OUT / "allocation_leverage_protocol.json"


def sensitivity(rows):
    result = summarize(rows)
    best = max(rows, key=lambda r: r["return_fraction"])
    gains = [r["net"] for r in rows]
    result["target_diagnostics"] = dict(
        best_fraction_date=best["date"],
        best_date_starting_equity=best["start"],
        best_fraction_day_net_usd=best["net"],
        peak_gross_on_best_fraction_day=best["peak_mark_gross"],
        equity_to_gain_10000_at_best_observed_day_return=(
            10_000 / best["return_fraction"] if best["return_fraction"] > 0 else None
        ),
        days_at_least_20000=sum(p >= 20_000 for p in gains),
        days_at_least_30000=sum(p >= 30_000 for p in gains),
    )
    return result


def run(extra_seed=None):
    protocol = read(PROTOCOL)
    if tuple(protocol["variants"]) != LEVERAGE:
        raise ValueError("Post-hoc protocol parameters changed")
    initial = {"reference": PUBLIC_SEED}
    if extra_seed is not None:
        initial["additional"] = extra_seed
    frozen_report = read(OUT / "allocation_replay.json")
    original_rows = read(PRIVATE / "allocation_daily.json.gz")
    control = {
        (b["cost_bps_per_side"], r["date"]): r
        for b in original_rows
        if b["capital_source"] == "reference" and b["period"] == "all" and b["arm"] == "fixed_100"
        for r in b["daily"]
    }
    tapes, spies, _, windows, receipts = inputs()
    if receipts != frozen_report["source_receipts"]:
        raise ValueError("Price/source archive differs from the first study")
    sessions = [(d, w) for w in WINDOWS for d in sorted(tapes)
                if windows[w][0] <= d <= windows[w][1]]
    days = [d for d, _ in sessions]
    if (days != sorted(set(days)) or len(days) != 416 or len(control) != 2*len(days)
            or days[-78] != frozen_report["coverage"]["evaluation_first"]):
        raise ValueError("Chronological baseline no longer matches")
    books = defaultdict(list)
    for day, window in sessions:
        bars, ratios = tapes[day]
        spy = spies[day]
        fixed_parent = base_book("sentiment", bars, ratios, spy, (), equity=REFERENCE, bps=5)
        if fixed_parent["positions"] or fixed_parent["state"] != "complete":
            raise ValueError(f"Unexpected parent state on {day}")
        orders = intents(fixed_parent["events"], bars, spy)
        for bps in protocol["costs_bps_per_side"]:
            ref = control[bps, day]
            replay = day_book(orders, bars, ref["start"], bps, 1.0)
            if dict(date=day, **replay) != ref:
                raise ValueError(f"Fixed-100 control differs on {day} at {bps} bps")
            phases = ("all", "evaluation") if window == "evaluation" else ("all",)
            for name, seed in initial.items():
                for fraction in LEVERAGE:
                    for phase in phases:
                        rows = books[name, fraction, phase, bps]
                        start = rows[-1]["end"] if rows else seed
                        rows.append(dict(date=day, **day_book(orders, bars, start, bps, fraction)))
    summaries = {}
    for (name, fraction, phase, bps), rows in books.items():
        groups = {phase: rows}
        if phase == "all":
            groups["development"] = rows[:-78]
        for group, subset in groups.items():
            bucket = summaries.setdefault(name, {}).setdefault(group, {}).setdefault(bps, {})
            bucket[f"fixed_{int(100*fraction)}"] = sensitivity(subset)
    report = dict(status="retrospective_post_hoc_leverage_sensitivity",
                  protocol_sha256=digest(PROTOCOL), previous_report_sha256=digest(OUT/"allocation_replay.json"),
                  dates=frozen_report["coverage"], years_previously_examined=True,
                  baseline_100pct_exact_daily_rows_reconciled=len(control),
                  financing="Hypothetical unrestricted intraday long and short financing. The gross fraction caps exposure at new entry. Price drift may exceed it. No margin calls, rejects, borrow, locate, actual interest or size-dependent impact.",
                  target_diagnostic="10,000 divided by best observed daily return is an ex-post algebraic illustration ignoring rounding. It does not estimate the capital needed to earn the target routinely.",
                  reference=summaries["reference"])
    write(OUT/"allocation_leverage_replay.json",report)
    write(PRIVATE/"allocation_leverage_summary.json",summaries)
    write(PRIVATE/"allocation_leverage_daily.json.gz", [
        dict(capital_source=name, leverage=fraction, phase=phase, bps=bps, daily=rows)
        for (name, fraction, phase, bps), rows in books.items()
    ])
    print(f"{len(sessions)} days; {len(control)} exact control rows reconciled.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--additional-capital", type=float)
    run(parser.parse_args().additional_capital)
