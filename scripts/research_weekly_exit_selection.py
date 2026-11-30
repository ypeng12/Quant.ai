"""Choose a weekly exit mode using 40 strictly prior full-session shadow returns.

Inputs are two adjacent sets of validated full-session SIP archives for the
original three tickers. Both cost scenarios share a single weekly calendar.
"""

import argparse
from collections import Counter
import csv
from datetime import date, datetime, timezone
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
from statistics import fmean
import tempfile

MODES = ("midpoint", "trail_add", "confirm_midpoint", "both")
LOOKBACK = 40
OLDER = ("2025-03-24", "2025-11-19")
RECENT = ("2025-11-20", "2026-11-19")
SUBPERIODS = {
    "development": ("2026-09-14", "2026-10-27"),
    "later": ("2026-10-28", "2026-11-19"),
}


def build_calendar(dates, returns):
    """The first session in a New York ISO week fixes that week's mode."""
    if list(dates) != sorted(set(dates)) or any(
        len(returns[m]) != len(dates) for m in MODES
    ):
        raise ValueError(
            "Shadow return sequences must align with distinct sorted sessions"
        )
    chosen = {}
    weeks = []
    prev_week = None
    for i, day in enumerate(dates):
        iso = date.fromisoformat(day).isocalendar()
        week = f"{iso.year}-W{iso.week:02}"
        if week != prev_week:
            complete = i >= LOOKBACK
            averages = (
                {mode: fmean(returns[mode][i - LOOKBACK : i]) for mode in MODES}
                if complete
                else {}
            )
            mode = max(MODES, key=averages.__getitem__) if complete else MODES[0]
            weeks.append(
                dict(
                    week=week,
                    first_session=day,
                    prior_sessions=min(i, LOOKBACK),
                    history_from=dates[max(0, i - LOOKBACK)] if i else None,
                    history_through=dates[i - 1] if i else None,
                    means=averages,
                    selected=mode,
                )
            )
        chosen[day] = mode
        prev_week = week
    return chosen, weeks


def weekly_coverage(days, calendar):
    starts = [days[0]]
    for previous, current in zip(days, days[1:]):
        if (
            date.fromisoformat(previous).isocalendar()[:2]
            != date.fromisoformat(current).isocalendar()[:2]
        ):
            starts.append(current)
    modes = [calendar[d] for d in starts]
    return dict(
        weeks=len(starts),
        switches=sum(a != b for a, b in zip(modes, modes[1:])),
        weeks_by_mode=dict(Counter(modes)),
        days_by_mode=dict(Counter(calendar[d] for d in days)),
    )


def run(args, output):
    from research_opening_press import (
        csv_table,
        load_history,
        run_book,
        summarize,
        write_json,
    )

    old, old_receipt = load_history(args.older_input, *OLDER)
    recent, recent_receipt = load_history(args.recent_input, *RECENT)
    if len(old) != 167 or len(recent) != 249 or set(old).intersection(recent):
        raise ValueError(
            "Expected 167 and 249 distinct, consecutive assessment sessions"
        )
    data = {**old, **recent}
    dates = sorted(data)
    shadow_returns = {}
    for mode in MODES:
        records, _ = run_book(dates, data, 50_000, 5, mode, exit_study=True)
        csv_table(output / f"shadow_5bps_{mode}_daily.csv", records)
        shadow_returns[mode] = [row["net"] / row["start"] for row in records]
    calendar, weekly = build_calendar(dates, shadow_returns)
    write_json(output / "calendar.json", weekly)
    summary = {}
    periods = {"older": OLDER, "recent": RECENT, **SUBPERIODS}
    for name, (first, last) in periods.items():
        days = [d for d in dates if first <= d <= last]
        coverage = weekly_coverage(days, calendar)
        for cost in (2, 5):
            capital = 50_000.0
            selected = []
            for mode, group in groupby(days, key=calendar.__getitem__):
                daily, _ = run_book(
                    list(group), data, capital, cost, mode, exit_study=True
                )
                selected.extend(dict(**r, exit_mode=mode) for r in daily)
                capital = daily[-1]["end"]
            base, _ = run_book(days, data, 50_000, cost, "midpoint", exit_study=True)
            reference = args.baseline_reference
            if reference:
                folder = "older" if name == "older" else "recent"
                study = {"older": "custom", "recent": "continuous"}.get(name, name)
                with (
                    reference / folder / f"{study}_{cost}bps_midpoint_daily.csv"
                ).open(newline="") as stream:
                    known = list(csv.DictReader(stream))
                if len(known) != len(base) or any(
                    r["date"] != k["date"] or abs(r["net"] - float(k["net"])) > 1e-6
                    for r, k in zip(base, known)
                ):
                    raise ValueError(f"Daily midpoint baseline changed: {name}, {cost}")
            paired = [x["net"] - y["net"] for x, y in zip(selected, base)]
            csv_table(
                output / f"{name}_{cost}bps_daily.csv",
                [
                    {
                        **r,
                        "midpoint_net": b["net"],
                        "midpoint_ending_equity": b["end"],
                        "increment": inc,
                    }
                    for r, b, inc in zip(selected, base, paired)
                ],
            )
            summary[f"{name}_{cost}bps"] = {
                "selection": summarize(selected),
                "midpoint": summarize(base),
                "relative_net": sum(paired),
                "incremental_net_excluding_best_delta_day": sum(paired) - max(paired),
                "days_improved": sum(x > 1e-7 for x in paired),
                "days_worse": sum(x < -1e-7 for x in paired),
                **coverage,
            }
    # Preserve the uninterrupted 249-day capital path when attributing its two
    # previously reported subperiods as well as the separate $50k evaluations.
    for cost in (2, 5):
        with (output / f"recent_{cost}bps_daily.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        for name, (first, last) in SUBPERIODS.items():
            subset = [r for r in rows if first <= r["date"] <= last]
            summary[f"{name}_{cost}bps"]["slice_of_recent_capital_path"] = {
                "opening_equity": float(subset[0]["start"]),
                "ending_equity": float(subset[-1]["end"]),
                "net": sum(float(r["net"]) for r in subset),
                "midpoint_net": sum(float(r["midpoint_net"]) for r in subset),
            }
    write_json(output / "summary.json", summary)

    def dataset_digest(receipts):
        return sha256(json.dumps(receipts, sort_keys=True).encode()).hexdigest()

    write_json(
        output / "receipt.json",
        dict(
            completed_at_utc=datetime.now(timezone.utc).isoformat(),
            calendar_sessions=len(dates),
            hypothesis="Post hoc after examining the fixed exit-mode results in these dates",
            weekly_decision_before_open=True,
            shadow_cost_bps=5,
            shadow_start=50000,
            shadow_restart=False,
            shadow_net_returns="Independent integer-shadow daily net PnL / opening equity. Zero days retained.",
            days_by_mode=dict(Counter(calendar.values())),
            global_weekly_coverage=weekly_coverage(dates, calendar),
            comparison="Both evaluation costs use identical choices; each displayed standalone assessment starts at $50,000.",
            old_session_receipts_sha256=dataset_digest(old_receipt),
            recent_session_receipts_sha256=dataset_digest(recent_receipt),
            sources={
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in [
                    Path(__file__),
                    Path(__file__).with_name("research_opening_press.py"),
                    Path(__file__).resolve().parents[1]
                    / "backend/app/research/opening_press.py",
                ]
            },
        ),
    )
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("older-input", "recent-input", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument(
        "--baseline-reference",
        type=Path,
        help="Exit study directory containing older and recent replay ledgers",
    )
    args = p.parse_args()
    if args.output.exists():
        p.error("Use a new output directory")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        out = Path(temp) / "run"
        out.mkdir(mode=0o700)
        run(args, out)
        out.rename(args.output)
    print(args.output / "summary.json")


if __name__ == "__main__":
    main()
