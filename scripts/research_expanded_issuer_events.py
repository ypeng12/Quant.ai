"""Compare shared-account issuer-event opportunities on frozen 24-stock SIP sessions."""

import argparse
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, median
import sys

if __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from research_catalyst_intraday import align_events, read, write
from research_opening_activity import slots
from research_opening_press import load_history
from app.research.opening_press import COMMON
from app.research.opportunity_events import EQUITIES, run_expanded_event_day

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = ROOT / ".local_backups/quant-sentiment-overlay-20261120"
DATA = ROOT / ".local_backups/quant-opportunity-20261120"
STOCKS = ROOT / ".local_backups/quant-active-system-20261120/stocks_in_play"
PERIODS = {
    "development": ("2026-04-29", "2026-07-31", 50000, 65),
    "evaluation": ("2026-08-03", "2026-11-19", 50000, 78),
    "week": ("2026-11-16", "2026-11-20", 47600.98, 5),
    "diagnostic": ("2026-11-20", "2026-11-20", 46977.15, 1),
}


def load_inputs(source, receipt):
    meta = read(receipt)
    if sha256(source.read_bytes()).hexdigest() != meta["output_sha256"]:
        raise ValueError("Classification archive differs from its receipt")
    with gzip.open(source, "rt") as f:
        news = [json.loads(x) for x in f]
    reviews = [
        dict(
            row,
            published=row["created_at"],
            updated=row["updated_at"],
            received=row["actual_received_at"],
            reviewed=row["classified_at"],
        )
        for row in news
    ]
    prices, _ = load_history(STOCKS, "2026-04-29", "2026-11-19")
    later = read(DATA / "universe/fetch/spy_later.json.gz")
    sessions = {}
    stock_hashes = {}
    # The archived 14-session lookback also handles nonstandard earlier sessions.
    from research_opening_sentiment import diagnostic

    stock_source = ROOT / ".local_backups/quant-exit-review-20261120/close"
    index = read(stock_source / "full_sip_research_summary.json")
    intraday = Path(index["source_inputs"]["sip_full"])
    if not intraday.exists():
        intraday = stock_source / intraday.name
    last, day_tape = diagnostic(intraday, STOCKS)
    prices[last] = day_tape
    for d, (original, ratios) in prices.items():
        path = (
            DATA / "universe/fetch/sessions" if d == last else STOCKS / "sessions"
        ) / (d + ".json.gz")
        raw = path.read_bytes()
        stock_hashes[d] = sha256(raw).hexdigest()
        rows = json.loads(gzip.decompress(raw))["bars"]
        bars = {s: slots(rows[s], d) for s in EQUITIES}
        if any(bars[s] != original[s] for s in COMMON):
            raise ValueError(f"{d}: three-stock price control differs")
        spy = slots(rows["SPY"] if d == last else later[d], d)
        if any(set(t) != set(range(78)) for t in [spy, *bars.values()]):
            raise ValueError(f"{d}: incomplete five-minute session")
        sessions[d] = bars, ratios, spy
    return sessions, reviews, stock_hashes


def run_book(days, capital, fee, events, tapes, arm):
    daily = []
    for d in days:
        bars, ratios, spy = tapes[d]
        start = capital
        group = events[d]
        core = [x for x in group if x["symbol"] in COMMON]
        new = (
            []
            if arm in ("shared_base", "concentrated")
            else [x for x in group if x["symbol"] not in COMMON]
        )
        r = run_expanded_event_day(
            bars,
            ratios,
            spy,
            core,
            new,
            equity=start,
            cost_bps=fee,
            reverse=arm == "reverse",
            concentrate=arm in ("concentrated", "joint"),
        )
        fills = r["events"]
        gain = r["net_pnl"]
        if (
            r["positions"]
            or r["state"] != "complete"
            or abs(
                gain - sum(-f["signed_shares"] * f["price"] - f["cost"] for f in fills)
            )
            > 1e-6
        ):
            raise ValueError(f"{d}: shared cash ledger does not reconcile")
        additional = [f for f in fills if f["sleeve"].startswith("issuer_")]
        external_gain = sum(
            -f["signed_shares"] * f["price"] - f["cost"] for f in additional
        )
        gross_at_close = [m["gross_exposure"] for m in r["marks"]]
        capital += gain
        daily.append(
            dict(
                day=d,
                start=start,
                end=capital,
                net=gain,
                cost=r["cost"],
                external_net=external_gain,
                intraday_min_equity=min(m["equity"] for m in r["marks"]),
                max_entry_gross=r["max_gross_after_entry"],
                max_marked_gross=max(gross_at_close),
                eligible_external=len(new),
                fills=fills,
                decisions=r["decisions"],
            )
        )
    return daily


def summary(rows, base):
    net = [r["net"] for r in rows]
    peak = rows[0]["start"]
    draw = 0
    worst_dollars = 0
    for r in rows:
        peak = max(peak, r["end"])
        draw = min(draw, r["end"] / peak - 1)
        worst_dollars = min(worst_dollars, r["end"] - peak)
    trades = [
        f
        for r in rows
        for f in r["fills"]
        if f["sleeve"] == "issuer_base" and f["action"] == "entry"
    ]
    return dict(
        net=rows[-1]["end"] - rows[0]["start"],
        days=len(rows),
        mean=mean(net),
        median=median(net),
        best=max(net),
        worst=min(net),
        close_drawdown=draw,
        drawdown_dollars=worst_dollars,
        delta_vs_shared_base=sum(n - b["net"] for n, b in zip(net, base, strict=True)),
        external_pnl=sum(r["external_net"] for r in rows),
        external_entries=len(trades),
        external_days=len(
            {
                r["day"]
                for r in rows
                if any(f["sleeve"] == "issuer_base" for f in r["fills"])
            }
        ),
        above={str(v): sum(n >= v for n in net) for v in (2000, 3000, 10000)},
        below={str(v): sum(n <= -v for n in net) for v in (2000, 3000, 10000)},
        cost=sum(r["cost"] for r in rows),
        max_entry_gross=max(r["max_entry_gross"] for r in rows),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--news", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    tapes, rows, hashes = load_inputs(a.news, a.receipt)
    a.output.mkdir(parents=True, exist_ok=False)
    report = {}
    for clock in ("vendor_proxy", "observed"):
        info = align_events(rows, tapes, clock)
        for name, (first, last, initial, n) in PERIODS.items():
            days = sorted(d for d in tapes if first <= d <= last)
            assert len(days) == n
            for cost in (2, 5, 15):
                arms = (
                    ("shared_base", "concentrated", "expanded", "joint", "reverse")
                    if clock == "vendor_proxy"
                    else ("shared_base", "expanded", "joint")
                )
                books = {
                    arm: run_book(days, initial, cost, info, tapes, arm) for arm in arms
                }
                k = f"{name}_{clock}_{cost}bps"
                report[k] = {
                    arm: summary(book, books["shared_base"])
                    for arm, book in books.items()
                }
                if (
                    cost in (2, 5)
                    and name in ("development", "evaluation")
                    and clock == "vendor_proxy"
                ):
                    old = read(
                        ROOT
                        / ".local_backups/quant-catalyst-intraday-20261120/released_cash"
                        / f"{name}_{clock}_{cost}bps.json.gz"
                    )
                    report[k]["uncapped_v2_net"] = sum(x["net"] for x in old)
                write(a.output / (k + ".json.gz"), books)
    write(a.output / "summary.json", report)
    root_data = [
        Path(__file__),
        ROOT / "backend/app/research/opportunity_events.py",
        ROOT / "backend/app/research/relative_strength_sizing.py",
        a.news,
        a.receipt,
        DATA / "combined/protocol.json",
        DATA / "combined/hybrid_protocol.json",
        DATA / "universe/fetch/spy_later.json.gz",
    ]
    write(
        a.output / "receipt.json",
        dict(
            completed_at=datetime.now(timezone.utc).isoformat(),
            input_sha256={
                str(q): sha256(q.read_bytes()).hexdigest() for q in root_data
            },
            stock_source_hashes=hashes,
            outputs={
                q.name: sha256(q.read_bytes()).hexdigest()
                for q in sorted(a.output.iterdir())
            },
        ),
    )
    for k in (
        "development_vendor_proxy_5bps",
        "evaluation_vendor_proxy_5bps",
        "week_vendor_proxy_2bps",
        "diagnostic_vendor_proxy_2bps",
    ):
        print(
            k,
            {
                a: round(v["net"], 2)
                for a, v in report[k].items()
                if isinstance(v, dict)
            },
        )


if __name__ == "__main__":
    main()
