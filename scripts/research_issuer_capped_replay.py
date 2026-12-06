"""Replay the observed-news parent and equal-risk alternatives on the archived SIP sessions."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

import numpy as np

from research_participation_sizing import SESSION_DIRS, WINDOWS
from research_relative_strength_sizing import ROOT, allocate_fills, base_book, inputs
from research_intraday_pnl_guard import digest, read, write
from participation_history import historical_activity_medians, prior_full_sessions
from participation_news import build_participation_news
from app.research.relative_strength_sizing import BASE, compare_issuer_capped_fills


EQUITY = 50_000
PRIVATE = ROOT / ".local_backups/quant-completion-review/issuer_capped_daily.json.gz"
PUBLIC = ROOT / "reports/strategy_completion_review/issuer_capped_replay.json"
BASELINE = "relative_strength"
EPS = 1e-6


def compact(book, *, final=True):
    fills = book["fills"]
    if (final and book["positions"]) or (not book["positions"] and not isclose(
        sum(-f["signed_shares"] * f["price"] - f["cost"] for f in fills),
        book["net_pnl"], abs_tol=EPS, rel_tol=0,
    )):
        raise ValueError("Daily P&L fails signed cash-flow reconciliation")
    marks = np.array([EQUITY, *(m["equity"] for m in book["marks"])])
    if not isclose(marks[-1] - EQUITY, book["net_pnl"], abs_tol=EPS, rel_tol=0):
        raise ValueError("Final mark differs from book equity")
    return dict(
        net=book["net_pnl"], fees=book["cost"], fills=len(fills),
        entries=sum(f["action"] == "entry" for f in fills),
        largest_intraday_drawdown_usd=float((np.maximum.accumulate(marks) - marks).max()),
        turnover_usd=sum(abs(f["signed_shares"] * f["price"]) for f in fills),
    )


def summarize(rows, arm, baseline_arm=BASELINE):
    pnl = np.array([r["books"][arm]["net"] for r in rows])
    filled = np.array([r["books"][arm]["fills"] > 0 for r in rows])
    baseline = np.array([r["books"][baseline_arm]["net"] for r in rows])
    delta = pnl - baseline
    n = len(pnl)
    # Identical sampled dates for each arm within a window. Five-session moving blocks.
    rng = np.random.default_rng(6101130)
    samples = np.zeros(5000)
    for window in dict.fromkeys(r["window"] for r in rows):
        local = delta[[r["window"] == window for r in rows]]
        size = len(local)
        starts = rng.integers(size - 4, size=(5000, (size + 4) // 5))
        indices = (starts[:, :, None] + np.arange(5)).reshape(5000, -1)[:, :size]
        samples += local[indices].sum(axis=1)
    ci = np.quantile(samples / n, [0.025, 0.975])
    cumulative = np.r_[0, pnl.cumsum()]
    positive, negative = pnl[pnl > EPS], pnl[pnl < -EPS]
    return dict(
        days=n, mean=float(pnl.mean()), median=float(np.median(pnl)), total=float(pnl.sum()),
        winning_days=len(positive), losing_days=len(negative), no_trade_days=int((~filled).sum()),
        traded_flat_days=int((filled & (abs(pnl) <= EPS)).sum()),
        win_rate_all_days=len(positive) / n,
        win_rate_traded_days=len(positive) / int(filled.sum()) if filled.any() else None,
        gain_days={d: int((pnl >= d).sum()) for d in (550, 2000, 3000, 10000)},
        loss_days={d: int((pnl <= -d).sum()) for d in (2000, 3000, 10000)},
        best_usd=float(pnl.max()), worst_usd=float(pnl.min()),
        best_date=rows[pnl.argmax()]["date"] if np.ptp(pnl) > EPS else None,
        worst_date=rows[pnl.argmin()]["date"] if np.ptp(pnl) > EPS else None,
        profit_factor=float(positive.sum() / -negative.sum()) if len(negative) else None,
        max_drawdown_cumulative_fixed_size_usd=float((np.maximum.accumulate(cumulative)-cumulative).max()),
        worst_within_day_drawdown_usd=max(r["books"][arm]["largest_intraday_drawdown_usd"] for r in rows),
        fees_usd=sum(r["books"][arm]["fees"] for r in rows),
        **{f"paired_vs_{baseline_arm}": dict(mean=float(delta.mean()), total=float(delta.sum()),
                                            better=int((delta > EPS).sum()), worse=int((delta < -EPS).sum()),
                                            tied=int((abs(delta) <= EPS).sum()),
                                            block_bootstrap_mean_ci95=ci.tolist())},
    )


def run():
    tapes, spies, proxy_events, windows, inputs_receipt = inputs()
    sessions = [(d, w) for w in WINDOWS for d in sorted(tapes)
                if windows[w][0] <= d <= windows[w][1]]
    days = [d for d, _ in sessions]
    if days != sorted(set(days)) or [sum(v == w for _, v in sessions) for w in WINDOWS] != [167, 106, 65, 78]:
        raise ValueError("Unexpected archive coverage")
    evidence, news_receipt = build_participation_news(days)
    rows, counts = [], Counter()
    for day, window in sessions:
        bars, opening = tapes[day]
        spy = spies[day]
        medians, history = historical_activity_medians(day, prior_full_sessions(day), SESSION_DIRS)
        for bps in (5, 15):
            opts = dict(equity=EQUITY, cost_bps=bps)
            # inputs() verifies that the archived strict event clock has zero eligible releases.
            parent = base_book("sentiment", bars, opening, spy, (), equity=EQUITY, bps=bps)
            if parent["state"] != "complete" or parent["positions"]:
                raise ValueError(f"Incomplete parent session {day}")
            fills = parent["events"]
            keys = sorted({(e["symbol"], e["signal_slot"]) for e in fills
                           if e["sleeve"] in BASE and e["action"] == "entry"})
            cards = {(s, i): evidence("observed", day, s, i) for s, i in keys}
            if bps == 5:
                counts.update(c["state"] for c in cards.values())
            policies = compare_issuer_capped_fills(fills, bars, spy, **opts,
                                                   activity_medians=medians, headline_evidence=cards)
            books = {arm: compact(book) for arm, book in policies.items()}
            no_issuer_cap = allocate_fills(fills, bars, spy, mode="selective", **opts)
            books["old_limit_observed_parent"] = compact(no_issuer_cap)
            # Reconcile separately with the published 95%-only study. Provider timestamps
            # enter this diagnostic book only, never the six candidate books.
            original = base_book("sentiment", bars, opening, spy, proxy_events[day], equity=EQUITY,
                                 bps=bps)["events"] if proxy_events.get(day) else fills
            legacy = no_issuer_cap if original is fills else allocate_fills(original, bars, spy, mode="selective", **opts)
            books["old_limit_vendor_parent"] = compact(legacy)
            rows.append(dict(date=day, window=window, cost_bps_per_side=bps, books=books,
                             prior_activity_complete=not history["missing_sessions"],
                             observed_cards={f"{s}:{i}": c["state"] for (s, i), c in cards.items()}))
    PRIVATE.parent.mkdir(parents=True, exist_ok=True)
    # Preserve the sealed original bytes when the complete key/value content agrees.
    if not PRIVATE.exists() or read(PRIVATE) != rows:
        write(PRIVATE, rows)
    summarize_archive(days, rows, counts, inputs_receipt, news_receipt["observed_pipeline_receipt_sha256"])


def summarize_archive(days, rows, counts, inputs_receipt, news_receipt_sha256):
    archives = ROOT / "reports/strategy_research_20261122/replay"
    receipt = read(archives / "receipt.json")
    for bps in (5, 15):
        old = archives / f"daily_{bps}bp.json.gz"
        if digest(old) != receipt["output_sha256"][old.name]:
            raise ValueError("Existing comparator checksum mismatch")
        old_net = {r["day"]: r["policies"]["selective"]["net"] for r in read(old)}
        for row in rows:
            if row["cost_bps_per_side"] == bps and not isclose(
                row["books"]["old_limit_vendor_parent"]["net"], old_net[row["date"]],
                rel_tol=0, abs_tol=EPS,
            ):
                raise ValueError(f"Existing comparator P&L mismatch on {row['date']}")
    report = dict(
        status="research_only", equity_reset_each_session=EQUITY, gross_limit=0.95, symbol_limit=0.70,
        universe=["NVDA", "SNDK", "TSLA"], costs_bps_per_side=[5, 15],
        execution="Parent opening signals and next-open fills, original lifecycle exits, whole shares, shared cash. Exposure tested on post-fee equity. No minimum deployment.",
        coverage=dict(first=days[0], last=days[-1], recent_first=days[-78],
                      observed_issuer_slot_cards_at_5bp=dict(counts)),
        strict_news="Requires signed, unopposed fresh receipt available at signal close, same-side relative strength and current turnover at least its 14-session same-clock median.",
        limitations="Previously studied historical sessions. Strict headline coverage can be unknown. Price drift between entries is marked, with no forced rebalance. No borrowing fees, queue/impact model, or real fills.",
        private_daily_sha256=digest(PRIVATE), source_hashes=inputs_receipt,
        canonical_daily_sha256=sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"),
                                                allow_nan=False).encode()).hexdigest(),
        strict_news_receipt=news_receipt_sha256,
        previous_public_control_reconciled_sessions_per_cost=len(days),
        statistics={},
    )
    for bps in (5, 15):
        cost_rows = [r for r in rows if r["cost_bps_per_side"] == bps]
        report["statistics"][bps] = {}
        for group in ("all", *WINDOWS):
            sample = [r for r in cost_rows if group == "all" or r["window"] == group]
            report["statistics"][bps][group] = {a: summarize(sample, a) for a in sample[0]["books"]}
    PUBLIC.parent.mkdir(parents=True, exist_ok=True)
    write(PUBLIC, report)
    print(f"{len(days)} sessions, {len(rows)} cost/session rows. {PUBLIC}")


def observed_day(cutoff, scores, *, range_candidate=False):
    import requests
    from observe_opening_activity import DEFAULT_NEWS_ARCHIVE, SOURCE, observe, rule

    if cutoff.tzinfo is None:
        raise ValueError("A dated check requires a timezone offset")
    cutoff = cutoff.astimezone(rule.NY)
    rows = []
    report = {"sources": []}
    try:
        observe(cutoff.date(), cutoff, SOURCE, EQUITY, 5, report, sentiment_scores=scores,
                catalyst_archive=DEFAULT_NEWS_ARCHIVE, compare_concentration=True,
                compare_participation=True)
    except (requests.RequestException, KeyError, ValueError, OSError) as exc:
        report["reason"] = str(exc)
    for bps, field in ((5, "issuer_capped_comparison"), (15, "issuer_capped_15bps")):
        row = dict(date=cutoff.date().isoformat(), cost_bps_per_side=bps,
                   requested_cutoff=cutoff.isoformat(), state="unavailable", books=None)
        try:
            parent = report.get("catalyst_intraday", {})
            part = parent.get("participation_concentration", {})
            books = part.get(field)
            if books is None:
                raise ValueError(part.get("reason") or report.get("reason") or parent.get("reason") or "No common books")
            if range_candidate:
                books = {**books, "range_budgeted_strength_entries": part[field + "_range_budget"]}
            row.update(state=parent["state"], effective_cutoff=report["effective_mark_at"],
                       parent_news_coverage=parent["coverage"],
                       books={a: {**compact(b, final=parent["state"] == "complete"),
                                  "positions": b["positions"], "offers": b["offers"]}
                              for a, b in books.items()})
        except (requests.RequestException, KeyError, ValueError, OSError) as exc:
            row["reason"] = str(exc)
        row["price_receipts"] = [r["response_sha256"] for r in report["sources"]
                                 if r.get("http_status") == 200 and "response_sha256" in r]
        rows.append(row)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", nargs="+", type=datetime.fromisoformat,
                        help="Run dated market-data checks for explicit timezone-aware cutoffs")
    parser.add_argument("--scores", type=Path, help="Locally received 610 scoring pipeline")
    args = parser.parse_args()
    if args.observations:
        if args.scores is None or not args.scores.is_dir():
            parser.error("Dated checks require an existing --scores directory")
        with ThreadPoolExecutor(max_workers=2) as pool:
            blocks = list(pool.map(observed_day, args.observations, [args.scores] * len(args.observations)))
        path = PRIVATE.with_name("issuer_capped_november.json.gz")
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, [row for group in blocks for row in group])
        print(path)
    else:
        run()
