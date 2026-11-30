"""Test the predeclared, signal-time opening-range budget against matched cash books."""

import argparse
from datetime import datetime
from pathlib import Path

from research_issuer_capped_replay import (
    EQUITY, PRIVATE, PUBLIC, ROOT, base_book, compact, digest, inputs, observed_day,
    read, summarize, write,
)
from app.research.relative_strength_sizing import range_budgeted_strength_entries


ARM = "range_budgeted_strength_entries"
CONTROL = "relative_strength_entries"
PROTOCOL = PUBLIC.with_name("opening_range_risk_protocol.json")
DAILY = PRIVATE.with_name("opening_range_risk_daily.json.gz")


def run():
    if read(PROTOCOL)["candidate"] != ARM or digest(PRIVATE) != read(PUBLIC)["private_daily_sha256"]:
        raise ValueError("Protocol or original common dates changed")
    rows = read(PRIVATE)
    tapes, spies, _, _, _ = inputs()
    for r in rows:
        day, cost = r["date"], r["cost_bps_per_side"]
        bars, ratios = tapes[day]
        parent = base_book("sentiment", bars, ratios, spies[day], (), equity=EQUITY, bps=cost)
        book = range_budgeted_strength_entries(parent["events"], bars, spies[day], equity=EQUITY,
                                               cost_bps=cost)
        r["books"] = {k: r["books"][k] for k in ("base", CONTROL)}
        r["books"][ARM] = compact(book)
        r["range_orders"] = book["fills"]
        r["range_offers"] = book["offers"]
    write(DAILY, rows)
    report = dict(protocol_sha256=digest(PROTOCOL), matched_archive_sha256=digest(PRIVATE),
                  daily_sha256=digest(DAILY), risk_budget_usd_per_issuer=500,
                  meaning="The completed-bar high-low range is a sizing proxy. A gap or price drift can exceed it.",
                  statistics={}, training_gate={})
    for cost in (5, 15):
        cost_rows = [r for r in rows if r["cost_bps_per_side"] == cost]
        groups = dict(all=cost_rows, training=cost_rows[:-78], evaluation=cost_rows[-78:])
        if [len(s) for s in groups.values()] != [416, 338, 78]:
            raise ValueError("Unexpected common-calendar groups")
        report["statistics"][cost] = {}
        for group, sample in groups.items():
            metrics = {k: summarize(sample, k, "base") for k in ("base", CONTROL, ARM)}
            metrics[ARM]["paired_vs_" + CONTROL] = summarize(sample, ARM, CONTROL)["paired_vs_" + CONTROL]
            report["statistics"][cost][group] = metrics
        base, candidate = (report["statistics"][cost]["training"][k] for k in ("base", ARM))
        gates = dict(worst_day_no_lower=candidate["worst_usd"] >= base["worst_usd"],
                     large_loss_days_no_more=candidate["loss_days"][2000] <= base["loss_days"][2000],
                     large_gain_days_no_fewer=candidate["gain_days"][2000] >= base["gain_days"][2000],
                     higher_total=candidate["total"] > base["total"])
        report["training_gate"][cost] = dict(**gates, passed=all(gates.values()))
    write(PUBLIC.with_name("opening_range_risk_replay.json"), report)
    print(f"{len(rows)} cost/session rows written and reconciled.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", nargs="+", type=datetime.fromisoformat)
    parser.add_argument("--scores", type=Path)
    args = parser.parse_args()
    if args.observations:
        if args.scores is None or not args.scores.is_dir():
            parser.error("Dated checks require a local score archive")
        results = []
        for cutoff in args.observations:
            for row in observed_day(cutoff, args.scores, range_candidate=True):
                if row["books"]:
                    row["books"] = {k: row["books"][k] for k in ("base", CONTROL, ARM)}
                results.append(row)
        write(PRIVATE.with_name("opening_range_risk_november.json.gz"), results)
    else:
        run()
