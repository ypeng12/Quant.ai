"""Offline 610 issuer-news reaction books and flat-account overlay on archived SIP bars."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

if __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_opening_sentiment import (
    WINDOWS,
    NY,
    ToneHistory,
    diagnostic,
    label_events,
    load_history,
    market_open,
    run_opening_press_day,
)

CLOCKS = ("vendor", "received")
BOOKS = ("A", "B", "C", "original", "overlay")


def file_digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read_compressed(path):
    with gzip.open(path, "rt") as source:
        return json.load(source)


def event_buckets(history, days):
    """Same issuer / ready-open bucket: latest wins, even if neutral."""
    buckets = {}
    for symbol, articles in history.rows.items():
        seen_titles, seen_inputs = set(), set()
        for row in articles:
            day = row["ready"].astimezone(NY).date().isoformat()
            if day not in days:
                continue
            opening = market_open(day)
            slot = max(0, math.ceil((row["ready"] - opening).total_seconds() / 300))
            if slot + 6 > 77 or opening + timedelta(minutes=5 * slot) - row[
                "published"
            ] > timedelta(hours=4):
                continue
            title = day, row["headline_hash"]
            text = day, row["text_hash"]
            if title in seen_titles or text in seen_inputs:
                continue
            seen_titles.add(title)
            seen_inputs.add(text)
            buckets[day, slot, symbol] = row
    by_day = defaultdict(list)
    for (day, slot, symbol), row in sorted(buckets.items()):
        if row["sign"]:
            by_day[day].append(
                dict(slot=slot, symbol=symbol, sign=row["sign"], id=row["id"])
            )
    return by_day


def signals(events, stocks, spy_open, spy_close, *, confirm):
    result = []
    for event in events:
        s, i = event["symbol"], event["slot"]
        entry = i + int(confirm)
        if entry + 6 > 77:
            continue
        excess = None
        if confirm:
            bar = stocks[s][i]
            stock_move = bar[3] / bar[0] - 1
            spy_move = spy_close[str(i)] / spy_open[str(i)] - 1
            excess = stock_move - spy_move
            if event["sign"] * excess <= 0:
                continue
        result.append(
            dict(**event, entry=entry, exit=entry + 6, confirmation_excess=excess)
        )
    return result


def execute(candidates, bars, capital, cost, *, reverse=False, base_marks=None):
    free = defaultdict(int)
    fills = []
    flat = (
        {}
        if base_marks is None
        else {m["slot"]: m["gross_exposure"] == 0 for m in base_marks}
    )
    for event in candidates:
        symbol, entry, end = event["symbol"], event["entry"], event["exit"]
        if entry < free[symbol]:
            continue
        if base_marks is not None and (entry < 25 or not flat[entry - 1]):
            continue
        entry_price, exit_price = bars[symbol][entry][0], bars[symbol][end][0]
        qty = int(0.25 * capital / entry_price)
        if qty <= 0:
            continue
        side = -event["sign"] if reverse else event["sign"]
        gross = qty * side * (exit_price - entry_price)
        charge = qty * (entry_price + exit_price) * cost / 10000
        fills.append(
            dict(
                **event,
                side=side,
                qty=qty,
                entry_price=entry_price,
                exit_price=exit_price,
                gross=gross,
                cost=charge,
                net=gross - charge,
            )
        )
        free[symbol] = end
        if base_marks is not None:
            # The base strategy cannot reopen after its original-entry deadline.
            # This assertion audits the invariant only after the causal selection.
            if not all(flat[i] for i in range(entry, end)):
                raise ValueError("Overlay collided with a base position")
            break
    return fills


def summarize(daily, initial):
    peak, dd, drawdown_usd = initial, 0.0, 0.0
    fills = [t for d in daily for t in d["news_trades"]]
    for day in daily:
        peak = max(day["end"], peak)
        dd = min(dd, day["end"] / peak - 1)
        drawdown_usd = min(drawdown_usd, day["end"] - peak)
    return dict(
        sessions=len(daily),
        net=daily[-1]["end"] - initial,
        mean_daily=(daily[-1]["end"] - initial) / len(daily),
        worst=min(d["net"] for d in daily),
        best=max(d["net"] for d in daily),
        close_drawdown=dd,
        close_drawdown_usd=drawdown_usd,
        up_days=sum(d["net"] > 1e-8 for d in daily),
        down_days=sum(d["net"] < -1e-8 for d in daily),
        flat_days=sum(abs(d["net"]) <= 1e-8 for d in daily),
        news_days=sum(bool(d["news_trades"]) for d in daily),
        news_trades=len(fills),
        positive_trades=sum(t["net"] > 0 for t in fills),
        negative_trades=sum(t["net"] < 0 for t in fills),
        news_gross=sum(t["gross"] for t in fills),
        news_cost=sum(t["cost"] for t in fills),
        news_net=sum(t["net"] for t in fills),
        by_symbol=dict(Counter(t["symbol"] for t in fills)),
        original_fills=sum(d["original_fills"] for d in daily),
    )


def replay(days, tapes, spy_open, spy_close, buckets, cost, initial):
    capital = dict.fromkeys(BOOKS, initial)
    ledgers = {book: [] for book in BOOKS}
    for day in days:
        bars, ratios = tapes[day]
        args = buckets[day], bars, spy_open[day], spy_close[day]
        early = signals(*args, confirm=False)
        confirmed = signals(*args, confirm=True)
        for book in BOOKS:
            start = capital[book]
            events = []
            base_net = 0.0
            base_count = 0
            if book in {"original", "overlay"}:
                base = run_opening_press_day(
                    bars,
                    ratios,
                    equity=start,
                    cost_bps=cost,
                    press_mode="first_eligible",
                    exit_mode="midpoint",
                )
                if base["state"] != "complete" or base["positions"] or base["pending"]:
                    raise ValueError("Unsettled original book")
                base_net, base_count = base["net_pnl"], len(base["events"])
                if book == "overlay":
                    events = execute(
                        confirmed, bars, start, cost, base_marks=base["marks"]
                    )
            else:
                events = execute(
                    early if book == "A" else confirmed,
                    bars,
                    start,
                    cost,
                    reverse=book == "C",
                )
            gain = base_net + sum(t["net"] for t in events)
            capital[book] += gain
            ledgers[book].append(
                dict(
                    day=day,
                    start=start,
                    end=capital[book],
                    net=gain,
                    original_net=base_net,
                    original_fills=base_count,
                    news_trades=events,
                )
            )
    return ledgers


def run(args):
    protocol = json.loads(args.protocol.read_bytes())
    data = args.sources
    news = data / "news"
    score_receipt = json.loads((news / "score_receipt.json").read_bytes())
    if file_digest(news / "scored.jsonl.gz") != score_receipt["output_sha256"]:
        raise ValueError("Score archive hash mismatch")
    with gzip.open(news / "scored.jsonl.gz", "rt") as source:
        rows = [
            dict(json.loads(line), scored_at=score_receipt["scored_at"])
            for line in source
        ]
    spy_open, spy_close = (
        read_compressed(data / "spy.json.gz"),
        read_compressed(args.spy_closes),
    )
    spy_receipt = json.loads(args.spy_closes.with_name("spy_receipt.json").read_bytes())
    if spy_receipt["sha256"] != file_digest(args.spy_closes) or spy_receipt[
        "opens_sha256"
    ] != file_digest(data / "spy.json.gz"):
        raise ValueError("SPY archive hash mismatch")
    tapes, tape_receipts = load_history(
        args.history, WINDOWS["development"][0], WINDOWS["evaluation"][1]
    )
    today, tape = diagnostic(args.diagnostic_session, args.history)
    tapes[today] = tape
    windows = {**WINDOWS, "diagnostic": (today, today)}
    if any(list(dates) != protocol["windows"][name] for name, dates in windows.items()):
        raise ValueError("Window differs from research registration")
    for day in tapes:
        if set(map(int, spy_open[day])) != set(range(78)) or set(spy_open[day]) != set(
            spy_close[day]
        ):
            raise ValueError("Incomplete benchmark tape")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    summary = {}
    for clock in CLOCKS:
        hist = ToneHistory(rows, 5, clock)
        news_buckets = event_buckets(hist, tapes)
        reference = {
            (r["day"], r["symbol"], r["slot"], r["id"])
            for r in label_events(hist, tapes, spy_open)
        }
        for window, (first, last) in windows.items():
            days = sorted(d for d in tapes if first <= d <= last)
            initial = protocol["start_equity"][window]
            for cost in (2, 5):
                ledger = replay(
                    days, tapes, spy_open, spy_close, news_buckets, cost, initial
                )
                a = {
                    (d["day"], t["symbol"], t["slot"], t["id"])
                    for d in ledger["A"]
                    for t in d["news_trades"]
                }
                if a != {t for t in reference if first <= t[0] <= last}:
                    raise ValueError(
                        "A does not reconcile to frozen non-overlapping 610 labels"
                    )
                for x, y in zip(ledger["B"], ledger["C"]):
                    if [
                        (t["id"], t["entry"], t["exit"], t["side"])
                        for t in x["news_trades"]
                    ] != [
                        (t["id"], t["entry"], t["exit"], -t["side"])
                        for t in y["news_trades"]
                    ]:
                        raise ValueError("Reversed book time mismatch")
                name = f"{window}_{clock}_{cost}bps"
                summary[name] = {k: summarize(v, initial) for k, v in ledger.items()}
                paired = (
                    summary[name]["overlay"]["net"] - summary[name]["original"]["net"]
                )
                overlay = summary[name]["overlay"]
                overlay.update(
                    increment_vs_original=paired,
                    original_resizing_net=paired - overlay["news_net"],
                )
                with gzip.open(args.output / (name + ".json.gz"), "wt") as out:
                    json.dump(ledger, out, allow_nan=False, separators=(",", ":"))
    (args.output / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n"
    )
    receipt = dict(
        completed_at=datetime.now(timezone.utc).isoformat(),
        protocol_hash=file_digest(args.protocol),
        scores_hash=file_digest(news / "scored.jsonl.gz"),
        score_receipt_hash=file_digest(news / "score_receipt.json"),
        market_open_sha256=file_digest(data / "spy.json.gz"),
        market_close_sha256=file_digest(args.spy_closes),
        equity_tapes_sha256=sha256(
            json.dumps(tape_receipts, sort_keys=True).encode()
        ).hexdigest(),
        diagnostic_tape_sha256=file_digest(args.diagnostic_session),
        code_sha256={
            p.name: file_digest(p)
            for p in (
                Path(__file__),
                Path(__file__).with_name("research_opening_sentiment.py"),
                Path(__file__).resolve().parents[1]
                / "backend/app/research/opening_press.py",
            )
        },
        counts={
            k: len([d for d in tapes if v[0] <= d <= v[1]]) for k, v in windows.items()
        },
        source="Alpaca raw SIP 5m pricing. Both fee settings reconcile A to prior 610 label IDs, B/C use identical entries and exits.",
        output_sha256={
            p.name: file_digest(p) for p in sorted(args.output.iterdir()) if p.is_file()
        },
    )
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in (
        "protocol",
        "sources",
        "history",
        "diagnostic-session",
        "spy-closes",
        "output",
    ):
        p.add_argument("--" + k, required=True, type=Path)
    run(p.parse_args())
