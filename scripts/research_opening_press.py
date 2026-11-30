"""Replay the frozen base, confirmed press and risk-matched timing control on saved SIP sessions.

python scripts/research_opening_press.py --input path/to/stocks_in_play --output path/to/new-folder
"""

import argparse
from collections import deque
import csv
from datetime import datetime, timezone
from datetime import date as calendar_date
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import mean, median
import sys
import tempfile

from research_opening_activity import COMMON, WINDOWS, slots

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.research.opening_press import run_opening_press_day  # noqa: E402

PERIODS = {
    **WINDOWS,
    "continuous": (WINDOWS["earlier"][0], WINDOWS["later"][1]),
    "week_through_thursday": ("2026-11-16", "2026-11-19"),
}
EXPECTED = dict(
    earlier=200, development=32, later=17, continuous=249, week_through_thursday=4
)
CONFIGS = {
    "base": dict(enable_press=False),
    "confirmed": dict(enable_press=True, press_mode="confirmed"),
    "first_eligible": dict(enable_press=True, press_mode="first_eligible"),
}
EXIT_CONFIGS = {
    mode: dict(enable_press=True, press_mode="first_eligible", exit_mode=mode)
    for mode in ("midpoint", "trail_add", "confirm_midpoint", "both")
}
TARGETS = (1000, 2000, 3000, 5000, 10000, 20000)


def checked_close(actual, expected, label):
    if not math.isclose(actual, expected, rel_tol=1e-11, abs_tol=1e-6):
        raise ValueError(f"{label}: expected {expected}, got {actual}")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def csv_table(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def load_history(source, first, last):
    meta = json.loads((source / "calendar.json").read_text())
    dates = meta["days"]
    if dates != sorted(set(dates)) or not set(COMMON).issubset(meta["symbols"]):
        raise ValueError("The archive has inconsistent dates or symbols")
    inputs, receipts = {}, {}
    previous = {s: deque(maxlen=14) for s in COMMON}
    for day in dates:
        blob = (source / "sessions" / f"{day}.json.gz").read_bytes()
        data = json.loads(gzip.decompress(blob))
        if (data["day"], data["feed"], data["adjustment"]) != (day, "sip", "raw"):
            raise ValueError(f"{day}: inconsistent session metadata")
        bars = {s: slots(data["bars"].get(s, []), day) for s in COMMON}
        ratios = {}
        for s, series in bars.items():
            if set(series) != set(range(78)):
                raise ValueError(f"{day}/{s}: incomplete regular session")
            dollar_volume = sum(series[i][3] * series[i][4] for i in range(3))
            past = previous[s]
            ratios[s] = (
                dollar_volume / median(past)
                if len(past) == 14 and median(past) > 0
                else None
            )
            past.append(dollar_volume)
        if first <= day <= last:
            if None in ratios.values():
                raise ValueError(f"{day}: missing 14-session opening observations")
            inputs[day] = (bars, ratios)
        received = data.get("receipt") or data.get("received_at")
        if not received:
            raise ValueError(f"{day}: source receipt time missing")
        receipts[day] = dict(
            archive_sha256=sha256(blob).hexdigest(), received_at=received
        )
    return inputs, receipts


def compare_archived_base(directory, period, cost, daily):
    path = directory / f"{period}_original3_{cost}bps_daily.csv"
    with path.open(newline="") as stream:
        archived = list(csv.DictReader(stream))
    if len(daily) != len(archived):
        raise ValueError(f"{period}: reference length mismatch")
    for row, old in zip(daily, archived):
        if (row["date"], row["selected"]) != (old["date"], old["selected"]):
            raise ValueError(f"{row['date']}: archived base selection mismatch")
        for new, key in (
            ("start", "opening_equity"),
            ("end", "equity"),
            ("net", "net"),
            ("cost", "cost"),
            ("gross", "gross"),
        ):
            checked_close(
                row[new], float(old[key]), f"{period}/{cost}/{row['date']}/{new}"
            )
    return {
        "sessions": len(daily),
        "checked": ["date", "selected", "start", "end", "gross", "cost", "net"],
        "archived_csv_sha256": sha256(path.read_bytes()).hexdigest(),
    }


def summarize(daily):
    vals = [r["net"] for r in daily]
    total = sum(vals)
    best = max(daily, key=lambda r: r["net"])
    worst = min(daily, key=lambda r: r["net"])
    pos = sum(x for x in vals if x > 0)
    peak = daily[0]["start"]
    drawdown = drawdown_usd = 0
    for r in daily:
        peak = max(peak, r["end"])
        drawdown = min(drawdown, r["end"] / peak - 1)
        drawdown_usd = min(drawdown_usd, r["end"] - peak)
    return dict(
        sessions=len(vals),
        start=daily[0]["start"],
        end=daily[-1]["end"],
        net=total,
        gross=sum(r["gross"] for r in daily),
        cost=sum(r["cost"] for r in daily),
        mean_daily_net=mean(vals),
        median_daily_net=median(vals),
        positive_days=sum(x > 0 for x in vals),
        negative_days=sum(x < 0 for x in vals),
        flat_days=sum(x == 0 for x in vals),
        daily_ge_and_le={
            str(t): {
                "positive": sum(round(x, 2) >= t for x in vals),
                "negative": sum(round(x, 2) <= -t for x in vals),
            }
            for t in TARGETS
        },
        best_day=best["date"],
        best_net=best["net"],
        worst_day=worst["date"],
        worst_net=worst["net"],
        best_share_of_winning_day_usd=(best["net"] / pos if pos else None),
        net_ex_best=total - best["net"],
        close_drawdown_fraction=drawdown,
        close_drawdown_usd=drawdown_usd,
        press_leg_net=sum(r["press_net"] for r in daily),
        base_leg_net=sum(r["base_net"] for r in daily),
        fills=sum(r["fills"] for r in daily),
        press_entries=sum(r["press_entries"] for r in daily),
        turnover=sum(r["turnover"] for r in daily),
    )


def giveback(row, marks):
    """Day-level portfolio marks while exposed; no future high is a fill."""
    held = [m["equity"] for m in marks if m["gross_exposure"] > 0]
    best_net = max(0.0, max(held, default=row["start"]) - row["start"])
    lost = min(best_net, max(0.0, best_net - row["net"]))
    return dict(positive_held_peak_usd=best_net, peak_profit_given_back_usd=lost)


def run_book(dates, data, equity, cost, config, *, exit_study=False):
    settings = (EXIT_CONFIGS if exit_study else CONFIGS)[config]
    daily, events = [], []
    for day in dates:
        bars, ratios = data[day]
        result = run_opening_press_day(
            bars, ratios, equity=equity, cost_bps=cost, **settings
        )
        if (
            result["net_pnl"] is None
            or any(result["positions"].values())
            or result["pending"]
        ):
            raise ValueError(
                f"{day}: day accounting incomplete ({result.get('reason')})"
            )
        legs = result["sleeves"]
        fills = result["events"]
        turnover = sum(abs(f["signed_shares"]) * f["price"] for f in fills)
        checked_close(result["cost"], turnover * cost / 10000, f"{day} turnover cost")
        checked_close(
            result["gross_pnl"] - result["cost"],
            result["net_pnl"],
            f"{day} gross reconciliation",
        )
        checked_close(
            legs["base"]["net_pnl"] + legs["press"]["net_pnl"],
            result["net_pnl"],
            f"{day} sleeves",
        )
        checked_close(
            equity + result["net_pnl"], result["ending_equity"], f"{day} equity"
        )
        daily.append(
            dict(
                date=day,
                selected=",".join(result["selected"]),
                start=equity,
                end=result["ending_equity"],
                net=result["net_pnl"],
                gross=result["gross_pnl"],
                cost=result["cost"],
                base_net=legs["base"]["net_pnl"],
                press_net=legs["press"]["net_pnl"],
                fills=len(fills),
                turnover=turnover,
                press_entries=sum(
                    f["sleeve"] == "press" and f["action"] == "entry" for f in fills
                ),
            )
        )
        if exit_study:
            daily[-1].update(giveback(daily[-1], result["marks"]))
        events.extend({"date": day, **fill} for fill in fills)
        equity = result["ending_equity"]
    return daily, events


def run(args, out):
    periods = {"custom": tuple(args.period)} if args.period else PERIODS
    first = min(v[0] for v in periods.values())
    last = max(v[1] for v in periods.values())
    observations, inputs_receipt = load_history(args.input, first, last)
    summary, audits, comparisons = {}, {}, {}
    configs = EXIT_CONFIGS if args.exit_study else CONFIGS
    for period, (first, last) in periods.items():
        dates = sorted(d for d in observations if first <= d <= last)
        if not dates or (period in EXPECTED and len(dates) != EXPECTED[period]):
            raise ValueError(f"{period}: unexpected session count {len(dates)}")
        if period == "custom" and (dates[0] != first or dates[-1] != last):
            raise ValueError("Custom range must begin and end on archived sessions")
        start = args.week_equity if period == "week_through_thursday" else 50_000.0
        for cost in (2, 5):
            books = {}
            for config in configs:
                tag = f"{period}_{cost}bps_{config}"
                daily, events = run_book(
                    dates, observations, start, cost, config, exit_study=args.exit_study
                )
                if config == "base" and period in WINDOWS:
                    audits[tag] = compare_archived_base(
                        args.input / "replay", period, cost, daily
                    )
                csv_table(out / f"{tag}_daily.csv", daily)
                with gzip.open(out / f"{tag}_fills.jsonl.gz", "wt") as stream:
                    for event in events:
                        stream.write(json.dumps(event, allow_nan=False) + "\n")
                books[config] = daily
                summary[tag] = summarize(daily)
                if args.exit_study:
                    peak = sum(r["positive_held_peak_usd"] for r in daily)
                    surrendered = sum(r["peak_profit_given_back_usd"] for r in daily)
                    summary[tag].update(
                        positive_peak_sessions=sum(
                            r["positive_held_peak_usd"] > 0 for r in daily
                        ),
                        peak_profit_given_back_usd=surrendered,
                        peak_profit_given_back_fraction=surrendered / peak
                        if peak
                        else None,
                    )
                    if config == "midpoint" and args.midpoint_reference:
                        audits[tag] = check_midpoint(
                            args.midpoint_reference, period, cost, daily, events
                        )
            comparisons[f"{period}_{cost}bps"] = {}
            pairs = (
                [(variant, "midpoint") for variant in configs if variant != "midpoint"]
                if args.exit_study
                else [("confirmed", k) for k in ("base", "first_eligible")]
            )
            for candidate, rival in pairs:
                paired = [
                    v["net"] - r["net"] for v, r in zip(books[candidate], books[rival])
                ]
                comparisons[f"{period}_{cost}bps"][f"{candidate}_minus_{rival}"] = {
                    "terminal_usd": sum(paired),
                    "mean_daily_usd": mean(paired),
                    "median_daily_usd": median(paired),
                    "improved_days": sum(x > 1e-7 for x in paired),
                    "worse_days": sum(x < -1e-7 for x in paired),
                }
    write_json(out / "summary.json", summary)
    write_json(out / "comparisons.json", comparisons)
    write_json(
        out / "receipts.json",
        dict(
            completed_at_utc=datetime.now(timezone.utc).isoformat(),
            configurations=configs,
            control=(
                "Midpoint baseline: same first-eligible add-on, universe, entry and budget. Only exit mode varies. Given-back profit is summed positive five-minute in-position equity peak above day start less retained profit at the close, floored at zero and capped at the positive peak."
                if args.exit_study
                else "Same budgets, single add, eligibility timing, capacity and simulated execution. First eligible skips extra continuation confirmation; realized exposure may differ."
            ),
            windows=periods,
            weekly_start=args.week_equity,
            conditional_on_historical_bars=True,
            sources={
                f.name: sha256(f.read_bytes()).hexdigest()
                for f in [
                    Path(__file__),
                    ROOT / "backend/app/research/opening_press.py",
                    ROOT / "scripts/research_opening_activity.py",
                    args.input / "calendar.json",
                ]
            },
            historical_reference_checks=audits,
            session_archives=inputs_receipt,
        ),
    )


def check_midpoint(directory, period, cost, daily, events):
    prefix = f"{period}_{cost}bps_first_eligible"
    daily_path = directory / f"{prefix}_daily.csv"
    fills_path = directory / f"{prefix}_fills.jsonl.gz"
    with daily_path.open(newline="") as f:
        historical = list(csv.DictReader(f))
    with gzip.open(fills_path, "rt") as f:
        historical_events = [json.loads(line) for line in f]
    if len(daily) != len(historical) or len(events) != len(historical_events):
        raise ValueError(f"{prefix}: midpoint reference counts changed")
    for row, old in zip(daily, historical):
        if (row["date"], row["selected"]) != (old["date"], old["selected"]):
            raise ValueError(f"{prefix}: midpoint reference date or selection changed")
        for key in (
            "start",
            "end",
            "net",
            "gross",
            "cost",
            "base_net",
            "press_net",
            "fills",
            "turnover",
        ):
            checked_close(row[key], float(old[key]), f"{prefix}/{row['date']}/{key}")
    for fill, old in zip(events, historical_events):
        if any(
            fill[key] != old[key]
            for key in (
                "date",
                "symbol",
                "sleeve",
                "slot",
                "action",
                "signed_shares",
                "price",
                "cost",
                "reason",
                "signal_slot",
            )
        ):
            raise ValueError(f"{prefix}: midpoint reference fill changed")
    return dict(
        sessions=len(daily),
        fills=len(events),
        daily_sha256=sha256(daily_path.read_bytes()).hexdigest(),
        fills_sha256=sha256(fills_path.read_bytes()).hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--week-equity", type=float, default=47_600.98)
    parser.add_argument(
        "--exit-study",
        action="store_true",
        help="Compare the four exit modes using identical first-eligible entry/press rules",
    )
    parser.add_argument(
        "--midpoint-reference",
        type=Path,
        help="Prior first-eligible replay directory for day and fill equivalence checks",
    )
    parser.add_argument(
        "--period",
        type=lambda s: calendar_date.fromisoformat(s).isoformat(),
        nargs=2,
        metavar=("START", "END"),
        help="Run one additional historical window with 50,000 starting equity",
    )
    args = parser.parse_args()
    if not math.isfinite(args.week_equity) or args.week_equity <= 0:
        parser.error("Weekly starting equity must be finite and positive")
    if args.period and args.period[0] > args.period[1]:
        parser.error("Custom window ends before its start")
    if args.output.exists():
        parser.error("Output directory already exists")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        stage = Path(tmp) / "output"
        stage.mkdir(mode=0o700)
        run(args, stage)
        stage.rename(args.output)
    print(args.output / "summary.json")


if __name__ == "__main__":
    main()
