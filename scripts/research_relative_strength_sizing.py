"""Compare realized integer-share concentration, a common-cap control and matched timing nulls."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from math import isclose
from pathlib import Path
import random
from statistics import mean, median, quantiles
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import research_catalyst_intraday as archived  # noqa: E402
from research_opening_activity import slots  # noqa: E402
from app.research.catalyst_reentry import run_catalyst_reentry_day  # noqa: E402
from app.research.opening_press import run_opening_press_day  # noqa: E402
from app.research.relative_strength_sizing import (  # noqa: E402
    allocate_fills,
    entry_key,
    run_concentrated_day,
)

PREVIOUS = ROOT / ".local_backups/quant-catalyst-intraday-20261120"
DATA = ROOT / ".local_backups/quant-sentiment-overlay-20261120"
RECENT = ROOT / ".local_backups/quant-active-system-20261120/stocks_in_play"
INITIAL = 50000
COSTS = (2, 5, 15)


def inputs():
    args = argparse.Namespace(
        sources=DATA,
        history=RECENT,
        protocol=PREVIOUS / "final_protocol.json",
        diagnostic_session=ROOT
        / ".local_backups/quant-exit-review-20261120/close/211008_sip_full.json",
    )
    tapes, spy, _, receipts = archived.load_inputs(args)
    source = PREVIOUS / "verified_replay/classification.json.gz"
    expected = archived.read(PREVIOUS / "verified_replay/receipt.json")[
        "output_sha256"
    ][source.name]
    assert archived.digest(source) == expected
    releases = archived.read(source)
    facts = archived.align_events(releases, tapes, "vendor_proxy")
    assert not any(archived.align_events(releases, tapes, "observed").values())
    windows = archived.read(args.protocol)["windows"]
    old = PREVIOUS / "older_price_check"
    price_dirs = [
        ROOT / ".local_backups/quant-press-revision-20261120/untouched",
        RECENT,
    ]
    periods = archived.read(old / "protocol.json")["windows"]
    assert (
        archived.digest(old / "spy.json.gz")
        == archived.read(old / "source.json")["sha256"]
    )
    for d, rows in archived.read(old / "spy.json.gz").items():
        spy[d] = slots(rows, d)
    for i, ((a, b), folder) in enumerate(zip(periods, price_dirs, strict=True)):
        block, _ = archived.load_history(folder, a, b)
        windows[f"older{i + 1}"] = [a, b, len(block), INITIAL]
        tapes.update(block)
    receipts.update(
        older_spy=archived.digest(old / "spy.json.gz"), semantic_projection=expected
    )
    return tapes, spy, facts, windows, receipts


def base_book(source, bars, ratios, spy, facts, *, equity, bps, as_of_slot=77):
    options = dict(equity=equity, cost_bps=bps, as_of_slot=as_of_slot)
    if source == "price":
        return run_opening_press_day(bars, ratios, **options)
    return run_catalyst_reentry_day(bars, ratios, spy, facts, **options)


def summarize(rows):
    gains = [r["net"] for r in rows]
    eq = rows[0]["start"]
    close_peak = mark_peak = eq
    close_dd = marked_dd = dollar_dd = 0.0
    for row in rows:
        close_peak = max(close_peak, row["end"])
        close_dd = min(close_dd, row["end"] / close_peak - 1)
        dollar_dd = min(dollar_dd, row["end"] - close_peak)
        marked_dd = min(marked_dd, row["within_dd"], row["min_mark"] / mark_peak - 1)
        mark_peak = max(mark_peak, row["max_mark"])
    return dict(
        days=len(rows),
        net=sum(gains),
        mean=mean(gains),
        median=median(gains),
        best=max(gains),
        worst=min(gains),
        up=sum(x > 1e-7 for x in gains),
        down=sum(x < -1e-7 for x in gains),
        flat=sum(abs(x) <= 1e-7 for x in gains),
        up_days={n: sum(x >= n for x in gains) for n in (2000, 3000, 10000)},
        down_days={n: sum(x <= -n for x in gains) for n in (2000, 3000, 10000)},
        drawdown=close_dd,
        drawdown_usd=dollar_dd,
        marked_drawdown=marked_dd,
        costs=sum(x["cost"] for x in rows),
        boosted_days=sum(bool(r["boosted_notional"]) for r in rows),
        offered=sum(x["offered"] for x in rows),
        boosted_notional=sum(x["boosted_notional"] for x in rows),
    )


def daily_row(day, start, end, marks, offers, fills):
    peak = start
    dd = 0
    series = [start] + [m["equity"] for m in marks] + [end]
    for v in series:
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    cashflow = sum(-f["signed_shares"] * f["price"] - f["cost"] for f in fills)
    assert isclose(cashflow, end - start, abs_tol=1e-6)
    return dict(
        day=day,
        start=start,
        end=end,
        net=end - start,
        max_mark=max(series),
        min_mark=min(series),
        within_dd=dd,
        offered=sum(o["selected"] for o in offers),
        boosted_notional=sum(o["boost_notional"] for o in offers),
        cost=sum(f["cost"] for f in fills),
        offers=offers,
        fills=fills,
    )


def ledger(days, tapes, spy, facts, initial, bps, source, mode):
    cash = initial
    rows = []
    for d in days:
        bars, ratios = tapes[d]
        ref = base_book(
            source, bars, ratios, spy[d], facts.get(d, ()), equity=cash, bps=bps
        )
        assert ref["state"] == "complete" and not ref["positions"]
        if mode == "reference":
            end = ref["ending_equity"]
            marks, offers, fills = ref["marks"], [], ref["events"]
        else:
            book = allocate_fills(
                ref["events"], bars, spy[d], equity=cash, cost_bps=bps, mode=mode
            )
            end = book["ending_equity"]
            marks, offers, fills = book["marks"], book["offers"], book["fills"]
        rows.append(daily_row(d, cash, end, marks, offers, fills))
        cash = end
    return rows


def timing_control(days, tapes, spy, facts, source):
    rng = random.Random(610304)
    groups = defaultdict(list)
    refs = {}
    actual = 0
    capped = 0
    for d in days:
        bars, ratios = tapes[d]
        ref = base_book(
            source, bars, ratios, spy[d], facts.get(d, ()), equity=INITIAL, bps=5
        )
        refs[d] = ref["events"]
        options = dict(equity=INITIAL, cost_bps=5, include_marks=False)
        book = allocate_fills(refs[d], bars, spy[d], mode="selective", **options)
        actual += book["net_pnl"]
        capped += allocate_fills(refs[d], bars, spy[d], mode="capped", **options)[
            "net_pnl"
        ]
        for f in book["offers"]:
            if f["signed_excess"] is not None:
                groups[(f["symbol"], f["sleeve"])].append(
                    (d, entry_key(f), f["selected"])
                )
    null = []
    for draw in range(199):
        assign = defaultdict(dict)
        for entries in groups.values():
            flags = [flag for _, _, flag in entries]
            rng.shuffle(flags)
            for (day, key, _), flag in zip(entries, flags, strict=True):
                assign[day][key] = flag
        total = 0
        for d in days:
            total += allocate_fills(
                refs[d],
                tapes[d][0],
                spy[d],
                equity=INITIAL,
                cost_bps=5,
                mode="assigned",
                include_marks=False,
                assignments=assign[d],
            )["net_pnl"]
        null.append(total - capped)
    q = quantiles(null, n=20, method="inclusive")
    delta = actual - capped
    return dict(
        offers=sum(map(len, groups.values())),
        selected=sum(flag for v in groups.values() for _, _, flag in v),
        observed_increment_fixed_daily_equity=delta,
        shuffled_p05=q[0],
        shuffled_median=median(null),
        shuffled_p95=q[-1],
        p_value=(1 + sum(v >= delta for v in null)) / (1 + len(null)),
        seed=610304,
        draws=199,
    )


def fixed_capital_dates(dates, tapes, spy, facts, source):
    rows = []
    cutoffs = orders = 0
    for day in dates:
        bars, ratios = tapes[day]
        market = spy[day]
        events = facts.get(day, ())
        book = run_concentrated_day(
            bars, ratios, market, events, equity=INITIAL, cost_bps=5, source=source
        )
        rows.append(
            dict(day=day, reference=book["reference_net"], selective=book["net_pnl"])
        )
        # Truncate the input tapes themselves, including superseding news reports.
        checks = (
            {f["signal_slot"] for f in book["fills"]}
            | {f["slot"] for f in book["fills"]}
            | {0, 77}
        )
        for slot in sorted(checks):
            tape = {
                s: {k: v for k, v in series.items() if k <= slot}
                for s, series in bars.items()
            }
            bench = {k: v for k, v in market.items() if k <= slot}
            known = [
                {k: v for k, v in e.items() if k != "cancel_slot" or v <= slot + 1}
                for e in events
                if e["available_slot"] <= slot + 1
            ]
            partial = run_concentrated_day(
                tape,
                ratios if slot >= 2 else {},
                bench,
                known,
                equity=INITIAL,
                cost_bps=5,
                source=source,
                as_of_slot=slot,
            )
            assert partial["fills"] == [
                f for f in book["fills"] if f["slot"] <= slot
            ], (day, slot)
            assert partial["marks"] == [m for m in book["marks"] if m["slot"] <= slot]
            for fill in book["fills"]:
                if fill["action"] == "entry" and fill["signal_slot"] == slot:
                    matches = [
                        p
                        for p in partial["pending"]
                        if p["symbol"] == fill["symbol"]
                        and p["sleeve"] == fill["sleeve"]
                        and p["action"] == "entry"
                    ]
                    assert len(matches) == 1, (day, slot, fill)
                    assert (
                        matches[0]["requested_signed_shares"] * fill["signed_shares"]
                        > 0
                    )
                    assert abs(matches[0]["requested_signed_shares"]) >= abs(
                        fill["signed_shares"]
                    )
                    orders += 1
            cutoffs += 1
    stats = {}
    for arm in ("reference", "selective"):
        gains = [r[arm] for r in rows]
        q = quantiles(gains, n=10, method="inclusive")
        stats[arm] = dict(
            days=len(gains),
            net=sum(gains),
            mean=mean(gains),
            median=median(gains),
            p10=q[0],
            p90=q[-1],
            best=max(gains),
            worst=min(gains),
            above={n: sum(x >= n for x in gains) for n in (2000, 3000, 10000)},
            below={n: sum(x <= -n for x in gains) for n in (2000, 3000, 10000)},
        )
    return rows, stats, cutoffs, orders


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    if not (output / "protocol.json").is_file() or (output / "summary.json").exists():
        raise ValueError("A registered fresh study directory is required")
    tapes, spy, facts, windows, receipts = inputs()
    summary = {}
    null = {}
    crosschecks = 0
    all_fixed = {}
    prefix_checks = order_checks = 0
    for window, (start, end, n, initial) in windows.items():
        dates = sorted(d for d in tapes if start <= d <= end)
        assert len(dates) == n
        sources = ["price"] if window.startswith("older") else ["price", "sentiment"]
        for source in sources:
            for bps in COSTS:
                key = f"{window}_{source}_{bps}bps"
                arms = {
                    m: ledger(dates, tapes, spy, facts, initial, bps, source, m)
                    for m in ["reference", "capped", "selective", "uniform"]
                }
                summary[key] = {k: summarize(v) for k, v in arms.items()}
                if window in {
                    "development",
                    "evaluation",
                    "week",
                    "diagnostic",
                } and bps in (2, 5):
                    archive = PREVIOUS / (
                        "released_cash" if source == "sentiment" else "verified_replay"
                    )
                    data = archived.read(
                        archive / f"{window}_vendor_proxy_{bps}bps.json.gz"
                    )
                    control = data if source == "sentiment" else data["original"]
                    for got, want in zip(arms["reference"], control, strict=True):
                        assert got["day"] == want["day"] and isclose(
                            got["net"], want["net"], abs_tol=1e-6
                        )
                        crosschecks += 1
                archived.write(output / (key + ".json.gz"), arms)
            if window in {"development", "evaluation"} or window.startswith("older"):
                null[f"{window}_{source}"] = timing_control(
                    dates, tapes, spy, facts, source
                )
        if window in {"development", "evaluation", "older1", "older2"}:
            source = "price" if window.startswith("older") else "sentiment"
            rows, stats, checks, orders = fixed_capital_dates(
                dates, tapes, spy, facts, source
            )
            all_fixed[window] = stats
            archived.write(output / (window + "_fixed_50k_daily.json.gz"), rows)
            prefix_checks += checks
            order_checks += orders
        print(window, "complete", flush=True)
    archived.write(output / "fixed_50k_endpoints.json", all_fixed)
    archived.write(output / "summary.json", summary)
    archived.write(output / "matched_timing.json", null)
    core = ROOT / "backend/app/research/relative_strength_sizing.py"
    archived.write(
        output / "receipt.json",
        dict(
            finished=datetime.now(timezone.utc).isoformat(),
            inputs=receipts,
            kernel_sha256=archived.digest(core),
            runner_sha256=archived.digest(Path(__file__)),
            protocol=archived.digest(output / "protocol.json"),
            reconciled_control_days=crosschecks,
            known_prefixes_checked=prefix_checks,
            entry_instructions_checked_before_fill=order_checks,
            output_sha256={
                p.name: archived.digest(p)
                for p in output.iterdir()
                if p.suffix == ".gz"
            },
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args().output)
