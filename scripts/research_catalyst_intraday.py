"""Replay a single capital account with issuer catalysts, price controls and paired daily attribution."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
from math import ceil, floor, isclose
from pathlib import Path
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__:
    sys.path.insert(0, str(ROOT / "scripts"))
from research_opening_sentiment import (  # noqa: E402
    COMMON,
    NY,
    diagnostic,
    instant,
    load_history,
    market_open,
)
from app.research.catalyst_intraday import run_catalyst_day  # noqa: E402
from app.research.opening_press import run_opening_press_day  # noqa: E402

PUBLICATION_DELAY = timedelta(minutes=5)
MAX_AGE = timedelta(hours=4)
COSTS = (2, 5)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(
        gzip.decompress(path.read_bytes())
        if path.suffix == ".gz"
        else path.read_bytes()
    )


def write(path, value):
    body = (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            indent=None if path.suffix == ".gz" else 2,
        )
        + "\n"
    ).encode()
    path.write_bytes(gzip.compress(body, mtime=0) if path.suffix == ".gz" else body)


def facts_from_news(news, classify):
    reviewed = []
    identities = set()
    for article in news:
        ident = str(article["id"])
        stamp = instant(article["updated_at"])
        if (ident, stamp) in identities:
            raise ValueError("An article version appears twice")
        identities.add((ident, stamp))
        created = instant(article["created_at"])
        received = instant(article["actual_received_at"])
        if not created <= stamp <= received:
            raise ValueError("Invalid article clocks")
        for stock in sorted(set(article["symbols"]) & set(COMMON)):
            result = classify(article, stock)
            reviewed.append(
                dict(
                    id=ident,
                    symbol=stock,
                    headline_hash=sha256(
                        " ".join(article["headline"].casefold().split()).encode()
                    ).hexdigest(),
                    published=created.isoformat(),
                    updated=stamp.isoformat(),
                    received=received.isoformat(),
                    reviewed=datetime.now(timezone.utc).isoformat(),
                    **result,
                )
            )
    return reviewed


def align_events(rows, days, clock):
    """Map observed news to future decision boundaries, with inclusive expiry and exclusive cancellation."""
    if clock not in ("vendor_proxy", "observed"):
        raise ValueError("Unknown news clock")
    revisions = defaultdict(list)
    for row in rows:
        updated, received = instant(row["updated"]), instant(row["received"])
        observed = updated + PUBLICATION_DELAY if clock == "vendor_proxy" else received
        ready = (
            observed
            if clock == "vendor_proxy"
            else max(updated, received, instant(row["reviewed"]))
        )
        revisions[row["symbol"], row["id"]].append((updated, observed, ready, row))
    candidates = defaultdict(list)
    for (symbol, ident), versions in revisions.items():
        versions.sort(key=lambda version: version[:3])
        for index, (_, _, ready, row) in enumerate(versions):
            if not row["eligible"]:
                continue
            day = ready.astimezone(NY).date().isoformat()
            if day not in days:
                continue
            opening = market_open(day)
            expires = instant(row["published"]) + MAX_AGE
            available_slot = max(0, ceil((ready - opening).total_seconds() / 300))
            expires_slot = floor((expires - opening).total_seconds() / 300)
            if available_slot + 2 > min(76, expires_slot):
                continue
            event = dict(
                symbol=symbol,
                id=ident,
                direction=row["direction"],
                event_type=row["event_type"],
                available_slot=available_slot,
                expires_slot=expires_slot,
            )
            if index + 1 < len(versions):
                # A newly arrived revision disqualifies its predecessor before its own review finishes.
                unseen_after = min(v[1] for v in versions[index + 1 :])
                event["cancel_slot"] = ceil(
                    (unseen_after - opening).total_seconds() / 300
                )
                if available_slot + 2 >= event["cancel_slot"]:
                    continue
            candidates[day].append((ready, row["headline_hash"], event))
    result = {}
    for day in days:
        seen = set()
        events = []
        for _, title, event in sorted(
            candidates[day], key=lambda item: (item[0], item[2]["id"])
        ):
            key = event["symbol"], title
            if key in seen:
                continue
            seen.add(key)
            events.append(event)
        result[day] = events
    return result


def load_inputs(args):
    data = args.sources
    news = data / "news" / "news.jsonl.gz"
    news_sha = read(data / "news" / "coverage.json")["archive_sha256"]
    spy_open, spy_close = (
        data / "spy.json.gz",
        data / "news_reaction" / "spy_closes.json.gz",
    )
    spy_receipt = read(spy_close.with_name("spy_receipt.json"))
    if (digest(news), digest(spy_open), digest(spy_close)) != (
        news_sha,
        spy_receipt["opens_sha256"],
        spy_receipt["sha256"],
    ):
        raise ValueError(
            "Archived news or benchmark inputs do not match their receipts"
        )
    with gzip.open(news, "rt") as stream:
        articles = [json.loads(line) for line in stream]
    opens, closes = read(spy_open), read(spy_close)
    tapes, tape_receipts = load_history(args.history, "2026-04-29", "2026-11-19")
    day, tape = diagnostic(args.diagnostic_session, args.history)
    if day != "2026-11-20":
        raise ValueError("Wrong final diagnostic day")
    tapes[day] = tape
    spy = {}
    for day in tapes:
        if set(map(int, opens[day])) != set(range(78)) or set(opens[day]) != set(
            closes[day]
        ):
            raise ValueError(f"{day}: incomplete SPY prices")
        spy[day] = {}
        for slot in range(78):
            op, cl = opens[day][str(slot)], closes[day][str(slot)]
            spy[day][slot] = (op, max(op, cl), min(op, cl), cl, 0)
    inputs = {
        p.name: digest(p)
        for p in (news, spy_open, spy_close, args.diagnostic_session, args.protocol)
    }
    inputs["stock_archive_receipts"] = sha256(
        json.dumps(tape_receipts, sort_keys=True).encode()
    ).hexdigest()
    return tapes, spy, articles, inputs


def ledger(arm, dates, tapes, spy, catalysts, initial, cost):
    equity = initial
    daily = []
    for day in dates:
        bars, ratios = tapes[day]
        if arm == "original":
            result = run_opening_press_day(bars, ratios, equity=equity, cost_bps=cost)
        else:
            result = run_catalyst_day(
                bars,
                ratios,
                spy[day],
                catalysts[day],
                equity=equity,
                cost_bps=cost,
                mode=arm,
            )
        if result["state"] != "complete" or result["positions"] or result["pending"]:
            raise ValueError(f"{arm}/{day}: incomplete account")
        fills = result["events"]
        change = sum(-f["signed_shares"] * f["price"] - f["cost"] for f in fills)
        direct = sum(
            -f["signed_shares"] * f["price"] - f["cost"]
            for f in fills
            if f["sleeve"].startswith("catalyst_")
        )
        if not (
            isclose(result["net_pnl"], change, abs_tol=1e-5)
            and isclose(result.get("catalyst_net_pnl", 0.0), direct, abs_tol=1e-5)
        ):
            raise ValueError(f"{arm}/{day}: fills do not reconcile to cash")
        net = result["net_pnl"]
        daily.append(
            dict(
                day=day,
                start=equity,
                end=equity + net,
                net=net,
                cost=sum(f["cost"] for f in fills),
                fills=fills,
                decisions=result.get("decisions", []),
                selected=result.get("selected_catalyst"),
                event_net=direct,
            )
        )
        equity += net
    return daily


def metrics(daily, base, eligible):
    ns = [d["net"] for d in daily]
    high = daily[0]["start"]
    dd = dd_usd = 0.0
    for d in daily:
        high = max(high, d["end"])
        dd = min(dd, d["end"] / high - 1)
        dd_usd = min(dd_usd, d["end"] - high)
    delta = [d["net"] - b["net"] for d, b in zip(daily, base, strict=True)]
    event = [
        d for d in daily if any(f["sleeve"].startswith("catalyst_") for f in d["fills"])
    ]
    return dict(
        sessions=len(daily),
        net=sum(ns),
        mean=mean(ns),
        median=median(ns),
        best=max(ns),
        worst=min(ns),
        up_days=sum(x > 1e-6 for x in ns),
        down_days=sum(x < -1e-6 for x in ns),
        flat_days=sum(abs(x) <= 1e-6 for x in ns),
        cost=sum(d["cost"] for d in daily),
        drawdown=dd,
        drawdown_usd=dd_usd,
        increment_vs_original=sum(delta),
        total_fills=sum(len(d["fills"]) for d in daily),
        event_days=len(event),
        event_added_days=sum(
            any(
                f["sleeve"] == "catalyst_press" and f["action"] == "entry"
                for f in d["fills"]
            )
            for d in event
        ),
        event_pnl=sum(d["event_net"] for d in event),
        exposure_and_resizing_net=sum(delta) - sum(d["event_net"] for d in event),
        event_profitable_days=sum(d["event_net"] > 0 for d in event),
        eligible_facts=eligible,
        decision_counts=dict(
            Counter(x["reason"] for d in daily for x in d["decisions"])
        ),
        above={k: sum(n >= int(k) for n in ns) for k in ("2000", "3000", "10000")},
        below={k: sum(n <= -int(k) for n in ns) for k in ("2000", "3000", "10000")},
    )


def compare_reference(actual, reference):
    if [d["day"] for d in actual] != [d["day"] for d in reference]:
        raise ValueError("Original reference dates differ")
    for d, b in zip(actual, reference):
        if not isclose(d["net"], b["net"], abs_tol=1e-5) or not isclose(
            d["end"], b["end"], abs_tol=1e-5
        ):
            raise ValueError(f"{d['day']}: original independent ledger mismatch")


def verify_decision_prefixes(daily, tapes, spy, facts, cost):
    """Audit the event days around signal, entry, add and exit with future bars removed."""
    count = 0
    for d in daily:
        selected = d["selected"]
        if not selected:
            continue
        day = d["day"]
        bars, ratios = tapes[day]
        slots = {
            max(0, selected["slot"] - 1),
            selected["slot"],
            *(f["slot"] for f in d["fills"]),
        }
        for slot in sorted(slots):
            visible = {
                symbol: {i: b for i, b in tape.items() if i <= slot}
                for symbol, tape in bars.items()
            }
            visible_spy = {i: b for i, b in spy[day].items() if i <= slot}
            known = [
                {k: v for k, v in event.items() if k != "cancel_slot" or v <= slot + 1}
                for event in facts[day]
                if event["available_slot"] <= slot + 1
            ]
            partial = run_catalyst_day(
                visible,
                ratios if slot >= 2 else {},
                visible_spy,
                known,
                equity=d["start"],
                cost_bps=cost,
                as_of_slot=slot,
            )
            expected = [f for f in d["fills"] if f["slot"] <= slot]
            decisions = [
                decision for decision in d["decisions"] if decision["slot"] <= slot
            ]
            if partial["events"] != expected or partial["decisions"] != decisions:
                raise ValueError(
                    f"{day} at slot {slot}: prefix differs once future bars are removed"
                )
            count += 1
    return count


def event_examples(daily, base):
    rows = []
    for d, b in zip(daily, base, strict=True):
        if d["selected"]:
            rows.append(
                dict(
                    day=d["day"],
                    selected=d["selected"],
                    event_net=d["event_net"],
                    net=d["net"],
                    original_net=b["net"],
                    delta=d["net"] - b["net"],
                    fills=d["fills"],
                    original_fills=b["fills"],
                )
            )
    if not rows:
        return {}
    return {
        name: fn(rows, key=lambda r: r[field])
        for name, fn, field in [
            ("best_event", max, "event_net"),
            ("worst_event", min, "event_net"),
            ("largest_account_gain", max, "delta"),
            ("largest_account_loss", min, "delta"),
        ]
    }


def run(args):
    sys.path.insert(0, str(ROOT / "research" / "financial_sentiment_using_prices"))
    from intraday_catalyst import classify_catalyst

    kernels = [
        Path(__file__),
        ROOT / "backend/app/research/catalyst_intraday.py",
        ROOT / "backend/app/research/opening_press.py",
        ROOT / "research/financial_sentiment_using_prices/intraday_catalyst.py",
    ]
    fingerprints = {str(p.relative_to(ROOT)): digest(p) for p in kernels}
    protocol = read(args.protocol)
    tapes, spy, articles, inputs = load_inputs(args)
    args.output.mkdir(parents=True, mode=0o700, exist_ok=False)
    rows = facts_from_news(articles, classify_catalyst)
    write(args.output / "classification.json.gz", rows)
    clocks = {
        clock: align_events(rows, tapes, clock)
        for clock in ("vendor_proxy", "observed")
    }
    summary = {}
    examples = {}
    prefix_counts = {}
    paper = read(args.sources / "week" / "comparison.json")
    for label, (first, last, n, initial) in protocol["windows"].items():
        dates = sorted(d for d in tapes if first <= d <= last)
        if len(dates) != n:
            raise ValueError(f"Calendar does not match {label}")
        for cost in COSTS:
            base = ledger(
                "original", dates, tapes, spy, clocks["observed"], initial, cost
            )
            if label != "week":
                ref = read(
                    args.sources
                    / "single_inference"
                    / "reaction"
                    / f"{label}_vendor_{cost}bps.json.gz"
                )["original"]
                compare_reference(base, ref)
            elif cost == 2:
                compare_reference(
                    base, paper["simulation"]["single_inference"]["price"]["daily"]
                )
            price_control = ledger(
                "price_reaction", dates, tapes, spy, clocks["observed"], initial, cost
            )
            for name, events in clocks.items():
                books = dict(original=base, price_reaction=price_control)
                for arm in ("catalyst", "reverse"):
                    books[arm] = ledger(arm, dates, tapes, spy, events, initial, cost)
                    if not any(events[d] for d in dates):
                        compare_reference(books[arm], base)
                key = f"{label}_{name}_{cost}bps"
                summary[key] = {
                    arm: metrics(book, base, sum(len(events[d]) for d in dates))
                    for arm, book in books.items()
                }
                if name == "vendor_proxy":
                    examples[key] = event_examples(books["catalyst"], base)
                    prefix_counts[key] = verify_decision_prefixes(
                        books["catalyst"], tapes, spy, events, cost
                    )
                write(args.output / (key + ".json.gz"), books)
    write(args.output / "summary.json", summary)
    write(args.output / "event_examples.json", examples)
    if fingerprints != {str(p.relative_to(ROOT)): digest(p) for p in kernels}:
        raise ValueError("Source code changed during replay")
    write(
        args.output / "receipt.json",
        dict(
            completed=datetime.now(timezone.utc).isoformat(),
            input_sha256=inputs,
            reviewed_rows=len(rows),
            article_count=len(articles),
            paper_week=paper["paper_summary"],
            truncated_price_and_news_prefix_checks=prefix_counts,
            code_sha256=fingerprints,
            output_sha256={p.name: digest(p) for p in sorted(args.output.iterdir())},
            source="Archived raw SIP stock/market opens and closes, retrospectively collected issuer news. Observed clock includes real review time.",
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("sources", "history", "diagnostic-session", "protocol", "output"):
        p.add_argument("--" + k, type=Path, required=True)
    run(p.parse_args())
