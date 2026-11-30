"""Compare fixed-equity participation-based sizing on archived decisions and raw SIP bars."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from math import isclose
from pathlib import Path
import random
from statistics import mean, median

import numpy as np

from research_intraday_pnl_guard import ARCHIVE, ROOT, digest, read, write
from research_relative_strength_sizing import (
    allocate_fills,
    base_book,
    entry_key,
    inputs,
)
from participation_history import historical_activity_medians, prior_full_sessions
from participation_news import build_participation_news

OUTPUT = ROOT / "reports/strategy_research_20261122/replay"
OLD_LEDGER = ARCHIVE / "quant-opportunity-20261120/concentration/verified"
SESSION_DIRS = [
    ARCHIVE / "quant-press-revision-20261120/untouched/sessions",
    ARCHIVE / "quant-active-system-20261120/stocks_in_play/sessions",
    ARCHIVE / "quant-opportunity-20261120/universe/fetch/sessions",
]
WINDOWS = ("older1", "older2", "development", "evaluation")
ARMS = ("capped", "selective", "activity", "tone_proxy", "tone_observed")
EPS = 1e-6


def compact_book(book):
    if book["positions"]:
        raise ValueError("Unclosed positions at the end of a replay day")
    net_cash = sum(-f["signed_shares"] * f["price"] - f["cost"] for f in book["fills"])
    if not isclose(net_cash, book["net_pnl"], rel_tol=0, abs_tol=EPS):
        raise ValueError("Net P&L disagrees with the complete signed cash ledger")
    offers = book["offers"]
    return dict(
        net=book["net_pnl"],
        fees=book["cost"],
        boost_requests=sum(bool(o["selected"]) for o in offers),
        funded_boosts=sum(o["boosted_shares"] > 0 for o in offers),
        boost_notional=sum(o["boost_notional"] for o in offers),
        mean_gross_dollars=mean(m["gross"] * m["equity"] for m in book["marks"]),
        fills=book["fills"],
        offers=offers,
    )


def day_books(day, source, equity, bps, tapes, spies, facts, medians, evidence):
    bars, ratios = tapes[day]
    spy = spies[day]
    reference = base_book(
        source, bars, ratios, spy, facts.get(day, ()), equity=equity, bps=bps
    )
    if reference["state"] != "complete" or reference["positions"]:
        raise ValueError(f"Incomplete original ledger at {day}")
    orders = reference["events"]
    cards = {
        clock: {
            (f["symbol"], f["signal_slot"]): evidence(
                clock, day, f["symbol"], f["signal_slot"]
            )
            for f in orders
            if f["action"] == "entry" and f["sleeve"] in {"base", "catalyst_base"}
        }
        for clock in ("vendor_proxy", "observed")
    }
    policies = {}
    for arm in ARMS:
        if arm in {"capped", "selective"}:
            result = allocate_fills(
                orders, bars, spy, equity=equity, cost_bps=bps, mode=arm
            )
        else:
            headlines = (
                {}
                if arm == "activity"
                else cards["observed" if arm == "tone_observed" else "vendor_proxy"]
            )
            result = allocate_fills(
                orders,
                bars,
                spy,
                equity=equity,
                cost_bps=bps,
                mode="participation",
                activity_medians=medians,
                headline_evidence=headlines,
            )
        policies[arm] = compact_book(result)
    return policies, orders


def report(rows, arm):
    books = [r["policies"][arm] for r in rows]
    pnl = np.array([r["net"] for r in books])
    delta = pnl - np.array([r["policies"]["selective"]["net"] for r in rows])
    reasons = Counter(
        o["participation"]["reason"]
        for b in books
        for o in b["offers"]
        if "participation" in o
    )
    rates = [
        r["mean_gross_dollars"] / d["equity"] for r, d in zip(books, rows, strict=True)
    ]
    return dict(
        count=len(rows),
        mean=float(pnl.mean()),
        median=float(np.median(pnl)),
        total=float(pnl.sum()),
        worst=float(pnl.min()),
        best=float(pnl.max()),
        best_day=rows[pnl.argmax()]["day"],
        worst_day=rows[pnl.argmin()]["day"],
        loss_days=int((pnl < -EPS).sum()),
        gain_2000=int((pnl >= 2000).sum()),
        gain_11000=int((pnl >= 11000).sum()),
        loss_2000=int((pnl <= -2000).sum()),
        gain_1_1pct=int((pnl >= np.array([r["equity"] for r in rows]) * 0.011).sum()),
        better_days=int((delta > EPS).sum()),
        worse_days=int((delta < -EPS).sum()),
        delta_vs_selective_mean=float(delta.mean()),
        fees=sum(b["fees"] for b in books),
        boost_requests=sum(b["boost_requests"] for b in books),
        funded_boosts=sum(b["funded_boosts"] for b in books),
        boosted_days=sum(bool(b["funded_boosts"]) for b in books),
        boost_notional=sum(b["boost_notional"] for b in books),
        mean_daily_gross_dollars=mean(b["mean_gross_dollars"] for b in books),
        mean_daily_gross_to_equity=mean(rates),
        eligibility_reasons=dict(reasons),
    )


def group_rows(rows):
    groups = {
        w: [r for r in rows if r["window"] == w] for w in (*WINDOWS, "diagnostic")
    }
    groups["all"] = [r for r in rows if r["window"] in WINDOWS]
    return groups


def paired_intervals(groups):
    rng = np.random.default_rng(6101122)
    result = {}
    pooled = np.zeros((5000, len(ARMS)))
    count = 0
    for w in WINDOWS:
        rows = groups[w]
        x = np.array(
            [
                [
                    r["policies"][a]["net"] - r["policies"]["selective"]["net"]
                    for a in ARMS
                ]
                for r in rows
            ]
        )
        n = len(rows)
        starts = rng.integers(n - 5 + 1, size=(5000, (n + 4) // 5))
        indices = (starts[:, :, None] + np.arange(5)).reshape(5000, -1)[:, :n]
        sums = x[indices].sum(axis=1)
        percentiles = np.quantile(sums / n, [0.025, 0.975], axis=0).T
        result[w] = {a: v.tolist() for a, v in zip(ARMS, percentiles, strict=True)}
        pooled += sums
        count += n
    bounds = np.quantile(pooled / count, [0.025, 0.975], axis=0).T
    result["all"] = {a: v.tolist() for a, v in zip(ARMS, bounds, strict=True)}
    return result


def timing_null(rows, refs, tapes, spies):
    """Permute only historically eligible boost requests, holding counts within each stratum."""
    strata = defaultdict(list)
    row_by_day = {r["day"]: r for r in rows}
    cache = {}
    observed_assignments = defaultdict(set)
    for row in rows:
        day, window = row["day"], row["window"]
        chosen = {
            entry_key(o)
            for o in row["policies"]["tone_observed"]["offers"]
            if o["selected"]
        }
        eligible = [o for o in row["policies"]["selective"]["offers"] if o["selected"]]
        if not chosen.issubset({entry_key(o) for o in eligible}):
            raise ValueError(f"Challenger exceeded the original signal domain on {day}")
        observed_assignments[day].update(chosen)
        for offer in eligible:
            key = entry_key(offer)
            strata[window, offer["symbol"], offer["sleeve"], offer["side"]].append(
                (day, key, key in chosen)
            )

    def simulated(day, keys):
        k = (day, tuple(sorted(keys)))
        if k not in cache:
            assigned = dict.fromkeys(keys, True)
            result = allocate_fills(
                refs[day],
                tapes[day][0],
                spies[day],
                equity=row_by_day[day]["equity"],
                cost_bps=5,
                mode="assigned",
                assignments=assigned,
                include_marks=False,
            )
            cache[k] = result["net_pnl"] - row_by_day[day]["policies"]["capped"]["net"]
        return cache[k]

    observed = defaultdict(float)
    for row in rows:
        delta = simulated(row["day"], observed_assignments[row["day"]])
        actual = (
            row["policies"]["tone_observed"]["net"] - row["policies"]["capped"]["net"]
        )
        if not isclose(delta, actual, rel_tol=0, abs_tol=EPS):
            raise ValueError(
                "Original assignment does not reproduce the observed challenger"
            )
        observed[row["window"]] += delta
        observed["all"] += delta

    rng = random.Random(20261122)
    distribution = defaultdict(list)
    for _ in range(499):
        by_day = defaultdict(set)
        for entries in strata.values():
            flags = [is_chosen for _, _, is_chosen in entries]
            rng.shuffle(flags)
            for (day, key, _), selected in zip(entries, flags, strict=True):
                if selected:
                    by_day[day].add(key)
        totals = defaultdict(float)
        for day, keys in by_day.items():
            delta = simulated(day, keys)
            totals[row_by_day[day]["window"]] += delta
            totals["all"] += delta
        for w in (*WINDOWS, "all"):
            distribution[w].append(totals[w])
    stats = {}
    for w, null in distribution.items():
        relevant = [v for k, v in strata.items() if w == "all" or k[0] == w]
        stats[w] = dict(
            eligible=sum(len(g) for g in relevant),
            selected=sum(sum(c for _, _, c in g) for g in relevant),
            movable_strata=sum(len({c for _, _, c in g}) > 1 for g in relevant),
            observed_increment=observed[w],
            null_p05=float(np.quantile(null, 0.05)),
            null_median=median(null),
            null_p95=float(np.quantile(null, 0.95)),
            one_sided_p=(1 + sum(v >= observed[w] - 1e-7 for v in null)) / 500,
        )
    return dict(draws=499, seed=20261122, stats=stats)


def run(output, protocol_path):
    registered = read(protocol_path)
    if registered["arms"] != list(ARMS) or tuple(registered["windows"]) != WINDOWS:
        raise ValueError(
            "This script requires its registered intervention and four windows"
        )
    output.mkdir(parents=True, exist_ok=True)
    tapes, spies, facts, cuts, input_receipts = inputs()
    days = [
        d
        for w in (*WINDOWS, "diagnostic")
        for d in sorted(tapes)
        if cuts[w][0] <= d <= cuts[w][1]
    ]
    if len(set(days)) != len(days) or len(days) != 417 or days != sorted(days):
        raise ValueError(
            "Expected 416 disjoint chronological sessions and a later diagnostic day"
        )
    evidence, news_receipt = build_participation_news(days)
    activity = {}
    history = {}
    for day in days:
        activity[day], history[day] = historical_activity_medians(
            day, prior_full_sessions(day), SESSION_DIRS
        )
    reference_files = {w: OLD_LEDGER / f"{w}_fixed_50k_daily.json.gz" for w in WINDOWS}
    prior_net = {
        r["day"]: r["selective"] for f in reference_files.values() for r in read(f)
    }
    if set(prior_net) != set(days[:-1]):
        raise ValueError("Original fixed-equity reference dates differ")
    summary = {}
    interval = {}
    products = []
    refs = {}
    for bps in registered["cost_bps_per_side"]:
        rows = []
        for w in (*WINDOWS, "diagnostic"):
            selected_days = [d for d in days if cuts[w][0] <= d <= cuts[w][1]]
            expected_days = 1 if w == "diagnostic" else registered["windows"][w]
            if len(selected_days) != expected_days:
                raise ValueError(f"Invalid session count in {w}")
            equity = (
                registered["diagnostic"]["starting_equity"]
                if w == "diagnostic"
                else registered["reset_equity"]
            )
            source = "price" if w.startswith("older") else "sentiment"
            for day in selected_days:
                policies, orders = day_books(
                    day,
                    source,
                    equity,
                    bps,
                    tapes,
                    spies,
                    facts,
                    activity[day],
                    evidence,
                )
                if bps == 5 and w != "diagnostic":
                    if not isclose(
                        policies["selective"]["net"],
                        prior_net[day],
                        rel_tol=0,
                        abs_tol=EPS,
                    ):
                        raise ValueError(f"Original daily P&L mismatch on {day}")
                    refs[day] = orders
                rows.append(dict(day=day, window=w, equity=equity, policies=policies))
        groups = group_rows(rows)
        summary[str(bps)] = {
            w: {a: report(block, a) for a in ARMS} for w, block in groups.items()
        }
        interval[str(bps)] = paired_intervals(groups)
        path = output / f"daily_{bps}bp.json.gz"
        write(path, rows)
        products.append(path)
        if bps == 5:
            null = timing_null(groups["all"], refs, tapes, spies)
            write(output / "timing_null.json", null)
        print(f"{bps}bp: {len(rows)} sessions reconciled", flush=True)
    eval_ok = all(
        summary[str(b)]["evaluation"]["tone_observed"]["mean"]
        >= summary[str(b)]["evaluation"]["selective"]["mean"] - EPS
        for b in (5, 15)
    )
    old, new = (summary["5"]["all"][a] for a in ("selective", "tone_observed"))
    gate = dict(
        last_78_mean_no_lower_both_costs=eval_ok,
        all_gain_2000_days_no_fewer=new["gain_2000"] >= old["gain_2000"],
        all_loss_2000_days_no_more=new["loss_2000"] <= old["loss_2000"],
    )
    gate["passes"] = all(gate.values())
    write(output / "summary.json", summary)
    write(output / "paired_intervals.json", interval)
    write(output / "selection_gate.json", gate)
    write(output / "history_receipts.json.gz", history)
    write(output / "news_receipt.json", news_receipt)
    products += [
        output / name
        for name in (
            "timing_null.json",
            "summary.json",
            "paired_intervals.json",
            "selection_gate.json",
            "history_receipts.json.gz",
            "news_receipt.json",
        )
    ]
    code = [
        Path(__file__),
        ROOT / "scripts/participation_history.py",
        ROOT / "scripts/participation_news.py",
        ROOT / "backend/app/research/relative_strength_sizing.py",
    ]
    write(
        output / "receipt.json",
        dict(
            completed_at_utc=datetime.now(timezone.utc).isoformat(),
            registered_protocol_sha256=digest(protocol_path),
            prior_net_reconciled_days=len(prior_net),
            upstream=input_receipts,
            original_daily_ledger_sha256={
                w: digest(p) for w, p in reference_files.items()
            },
            code_sha256={str(p.relative_to(ROOT)): digest(p) for p in code},
            output_sha256={p.name: digest(p) for p in products},
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--protocol", type=Path, default=OUTPUT / "protocol.json")
    args = parser.parse_args()
    run(args.output, args.protocol)
