"""Replay a one-time partial exit when an issuer move and its SPY-relative move fail."""

import argparse
from datetime import datetime, timezone
from functools import partial
from math import ceil, isclose
from pathlib import Path
from statistics import mean, median

from research_intraday_pnl_guard import ARCHIVE, ORDERS, ROOT, digest, read, write
from research_relative_strength_sizing import inputs


OUTPUT = ARCHIVE / "quant-failed-relative-move-20261121"
EPSILON_USD = 1e-7


def summarize(rows, policy):
    pnl = [row["policies"][policy]["net"] for row in rows]
    baseline = [row["policies"]["baseline"]["net"] for row in rows]
    changes = [new - old for new, old in zip(pnl, baseline, strict=True)]
    worst_count = ceil(len(pnl) * 0.05)
    reductions = [row["policies"][policy]["reductions"] for row in rows]
    return {
        "days": len(rows),
        "mean": mean(pnl),
        "median": median(pnl),
        "total": sum(pnl),
        "gross_losses": sum(min(gain, 0) for gain in pnl),
        "gross_gains": sum(max(gain, 0) for gain in pnl),
        "loss_days": sum(gain < -EPSILON_USD for gain in pnl),
        "flat_days": sum(abs(gain) <= EPSILON_USD for gain in pnl),
        "worst": min(pnl),
        "worst_day": rows[pnl.index(min(pnl))]["day"],
        "best": max(pnl),
        "best_day": rows[pnl.index(max(pnl))]["day"],
        "bottom_5pct_mean": mean(sorted(pnl)[:worst_count]),
        "gain_1_1pct": sum(
            gain >= row["equity"] * 0.011 for row, gain in zip(rows, pnl, strict=True)
        ),
        "gain_2000": sum(gain >= 2000 for gain in pnl),
        "gain_11000": sum(gain >= 11000 for gain in pnl),
        "loss_2000": sum(gain <= -2000 for gain in pnl),
        "intervention_days": sum(bool(r) for r in reductions),
        "recorded_reductions": sum(len(r) for r in reductions),
        "improved_days": sum(v > EPSILON_USD for v in changes),
        "worsened_days": sum(v < -EPSILON_USD for v in changes),
        "delta_on_original_loss_days": sum(
            v for v, old in zip(changes, baseline) if old < -EPSILON_USD
        ),
        "delta_on_original_gain_days": sum(
            v for v, old in zip(changes, baseline) if old > EPSILON_USD
        ),
        "original_11000_days": {
            row["day"]: gain
            for row, gain, old in zip(rows, pnl, baseline, strict=True)
            if old >= 11000
        },
        "largest_improvement": {
            "day": rows[changes.index(max(changes))]["day"],
            "delta": max(changes),
        },
        "largest_decline": {
            "day": rows[changes.index(min(changes))]["day"],
            "delta": min(changes),
        },
    }


def reconcile(result, source):
    """Abort if the comparison differs from the frozen transaction ledger."""
    for field, key in (
        ("net_pnl", "net"),
        ("stress_net", "stress_net"),
        ("fees", "fees"),
        ("funding_usd", "funding_usd"),
        ("gross_peak", "peak_gross"),
    ):
        if not isclose(result[field], source[key], rel_tol=0, abs_tol=1e-6):
            raise ValueError(
                f"Baseline mismatch {source['day']}: {field} {result[field]} vs {source[key]}"
            )
    if result["positions"]:
        raise ValueError(f"Baseline retained positions on {source['day']}")


def compare_day(source, tapes, spy, confirmation, policies, clocks, bps, leverage):
    from app.research.failed_relative_move import run_failed_move_day

    day = source["day"]
    options = dict(equity=source["start"], cost_bps=bps, leverage=leverage)
    results = {}
    for policy in policies:
        confirm = None
        mode = policy
        if policy in clocks:
            confirm = partial(confirmation, clocks[policy], day)
            mode = "confirmed"
        result = run_failed_move_day(
            source["fills"],
            tapes[day][0],
            spy[day],
            mode=mode,
            confirm=confirm,
            **options,
        )
        if policy == "baseline":
            reconcile(result, source)
        if result["positions"]:
            raise ValueError(f"Open end-of-day positions in {policy} on {day}")
        results[policy] = dict(
            net=result["stress_net"],
            net_before_funding=result["net_pnl"],
            fees=result["fees"],
            funding_usd=result["funding_usd"],
            reductions=result["reductions"],
        )
    return dict(
        day=day, window=source["window"], equity=source["start"], policies=results
    )


def main():
    from failed_relative_news import build_confirmations

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, default=OUTPUT / "protocol.json")
    parser.add_argument("--headline-addendum", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    args.output = args.output or (
        OUTPUT / "with_headline" if args.headline_addendum else OUTPUT
    )
    args.output.mkdir(parents=True, exist_ok=True)
    frozen = read(args.protocol)
    policies = list(frozen["policies"])
    clocks = {"opposing_610_proxy": "vendor_proxy", "opposing_610_observed": "observed"}
    if args.headline_addendum:
        supplement = read(args.headline_addendum)
        if supplement["original_protocol_sha256"] != digest(args.protocol):
            raise ValueError(
                "Headline protocol does not refer to this version of the main study"
            )
        policies.extend(supplement["policies"])
        clocks.update(supplement["policies"])
    order_receipts = read(ORDERS / "receipt.json")["output"]
    tapes, spy, _, _, market_receipts = inputs()
    confirm, coverage = build_confirmations(sorted(tapes))
    summary = {}
    source_hashes = {}
    products = []
    for bps in frozen["bps"]:
        for leverage in frozen["leverage"]:
            key = f"{bps}bp_{leverage}x"
            rows = []
            groups = {}
            for window, count in frozen["windows"].items():
                path = ORDERS / f"{window}_{key}.json.gz"
                actual = digest(path)
                if actual != order_receipts[path.name]:
                    raise ValueError(f"Unverified ledger {path}")
                source_hashes[path.name] = actual
                source = read(path)
                expected_equity = (
                    frozen["diagnostic_equity"]
                    if window == "diagnostic"
                    else frozen["equity"]
                )
                if len(source) != count or any(
                    r["start"] != expected_equity or r["window"] != window
                    for r in source
                ):
                    raise ValueError(f"Incorrect source window {path}")
                part = [
                    compare_day(r, tapes, spy, confirm, policies, clocks, bps, leverage)
                    for r in source
                ]
                groups[window] = part
                rows.extend(part)
            days = [r["day"] for r in rows]
            if (
                days != sorted(set(days))
                or days[-1] != "2026-11-20"
                or len(days) != 417
            ):
                raise ValueError("Invalid research session boundaries")
            groups["early273"] = groups["older1"] + groups["older2"]
            groups["news143"] = groups["development"] + groups["evaluation"]
            groups["all"] = groups["early273"] + groups["news143"]
            summary[key] = {
                window: {policy: summarize(part, policy) for policy in policies}
                for window, part in groups.items()
            }
            daily_path = args.output / f"daily_{key}.json.gz"
            write(daily_path, rows)
            products.append(daily_path)
            print(key, len(rows), flush=True)
    summary_path = args.output / "summary.json"
    write(summary_path, summary)
    products.append(summary_path)
    write(
        args.output / "receipt.json",
        {
            "completed_at_utc": datetime.now(timezone.utc).isoformat(),
            "protocol_sha256": digest(args.protocol),
            "headline_addendum_sha256": digest(args.headline_addendum)
            if args.headline_addendum
            else None,
            "ledger_sha256": source_hashes,
            "market": market_receipts,
            "news": coverage,
            "code_sha256": {
                str(p.relative_to(ROOT)): digest(p)
                for p in (
                    Path(__file__),
                    ROOT / "scripts/failed_relative_news.py",
                    ROOT / "backend/app/research/failed_relative_move.py",
                    ROOT / "scripts/research_relative_strength_sizing.py",
                )
            },
            "output_sha256": {p.name: digest(p) for p in products},
            "baseline_usd_tolerance": 1e-6,
        },
    )


if __name__ == "__main__":
    main()
