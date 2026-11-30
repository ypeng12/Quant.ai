"""Replay frozen 24-name checkpoint rotation and its same-rule three-name control."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from math import isclose
from pathlib import Path
from statistics import fmean, median
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__:
    sys.path.insert(0, str(ROOT / "scripts"))
from research_catalyst_intraday import read, write  # noqa: E402
from research_opening_activity import slots  # noqa: E402
from app.research.opportunity_rotation import PANEL, run_opportunity_day  # noqa: E402


def load_tapes(source, wide, previous):
    cache_paths = dict(
        (p.stem.removesuffix(".json"), p) for p in (wide / "sessions").glob("*.json.gz")
    )
    for p in (source / "fetch/sessions").glob("*.json.gz"):
        key = p.stem.removesuffix(".json")
        if key in cache_paths:
            raise ValueError("Unexpected duplicate full day")
        cache_paths[key] = p
    old_bench = read(previous / "older_price_check/spy.json.gz")
    later_bench = read(source / "fetch/spy_later.json.gz")

    def checked(path, receipt):
        if sha256(path.read_bytes()).hexdigest() != read(receipt)["sha256"]:
            raise ValueError("Benchmark checksum mismatch")

    checked(source / "fetch/spy_later.json.gz", source / "fetch/spy_later_receipt.json")
    checked(
        previous / "older_price_check/spy.json.gz",
        previous / "older_price_check/source.json",
    )
    bench = {**old_bench, **later_bench}
    return cache_paths, bench


def reference_rows(previous, window, first, last, bps):
    if window in ("older", "pre_news"):
        old = read(previous / "older_price_check/daily.json.gz")
        key = f"{first}_{last}_{bps}_opening"
        rows = [
            dict(day=r["d"], start=r["start"], end=r["end"], net=r["net"])
            for r in old[key]
        ]
        return rows, rows
    alias = "diagnostic" if window == "latest" else window
    key = f"{alias}_vendor_proxy_{bps}bps.json.gz"
    orig = read(previous / "verified_replay" / key)["original"]
    v2 = read(previous / "released_cash" / key)
    return orig, v2


def stats(daily):
    net = [d["net"] for d in daily]
    peak = daily[0]["start"]
    dd = dd_usd = 0
    for day in daily:
        peak = max(peak, day["end"])
        dd = min(dd, day["end"] / peak - 1)
        dd_usd = min(dd_usd, day["end"] - peak)
    fills = [e for d in daily for e in d.get("events", []) if e["action"] == "entry"]
    detailed = all("events" in d for d in daily)
    return dict(
        sessions=len(net),
        net=sum(net),
        mean=fmean(net),
        median=median(net),
        best=max(net),
        worst=min(net),
        drawdown=dd,
        drawdown_usd=dd_usd,
        up=sum(x > 0 for x in net),
        down=sum(x < 0 for x in net),
        flat=sum(x == 0 for x in net),
        above={n: sum(x >= n for x in net) for n in (2000, 3000, 10000)},
        below={n: sum(x <= -n for x in net) for n in (2000, 3000, 10000)},
        n_entries=len(fills) if detailed else None,
        names=dict(Counter(e["symbol"] for e in fills)) if detailed else None,
        pnl_by_scan={
            s: sum(x.get("pnl_by_scan", {}).get(s, 0) for x in daily)
            for s in ("10:00", "13:30")
        }
        if detailed
        else None,
    )


def simulation(days, books, benchmark, capital, bps, mode):
    for day in days:
        bars, spy = books[day], benchmark[day]
        result = run_opportunity_day(bars, spy, equity=capital, cost_bps=bps, mode=mode)
        if result["pending"] or result["positions"]:
            raise AssertionError("Unclosed session")
        net = result["net_pnl"]
        fills = result["events"]
        cashflow = sum(-e["signed_shares"] * e["price"] - e["cost"] for e in fills)
        assert isclose(net, cashflow, abs_tol=1e-7) and isclose(
            sum(result["realized_by_scan"].values()), net, abs_tol=1e-7
        )
        yield dict(
            day=day,
            start=capital,
            end=capital + net,
            net=net,
            cost=result["cost"],
            events=fills,
            decisions=result["decisions"],
            pnl_by_scan=result["realized_by_scan"],
        )
        capital += net


def run(source, wide, previous, out):
    p = read(source / "protocol.json")
    paths, bench = load_tapes(source, wide, previous)
    # A window has exactly the original comparison's sessions, including days with a missing signal bar.
    controls = {}
    dates = set()
    for w, (first, last, _) in p["windows"].items():
        for bps in (2, 5):
            controls[w, bps] = reference_rows(previous, w, first, last, bps)
        dates.update(x["day"] for x in controls[w, 2][0])
    out.mkdir(parents=True, exist_ok=False)
    books, benchmark, receipts = {}, {}, {}
    missing = Counter()
    for d in sorted(dates):
        path = paths[d]
        blob = path.read_bytes()
        day = read(path)
        if (day["day"], day["feed"], day["adjustment"]) != (d, "sip", "raw"):
            raise ValueError("Unexpected stock metadata")
        books[d] = {s: slots(day["bars"].get(s, []), d) for s in PANEL}
        benchmark[d] = slots(day["bars"].get("SPY") or bench[d], d)
        if len(benchmark[d]) != 78:
            raise ValueError("Incomplete benchmark")
        if "SPY" in day["bars"] and d in bench:
            if benchmark[d] != slots(bench[d], d):
                raise ValueError("SPY overlap mismatch")
        missing.update({s: 78 - len(b) for s, b in books[d].items()})
        receipts[d] = dict(
            source=str(path.relative_to(ROOT)),
            sha256=sha256(blob).hexdigest(),
            first_observed=day["receipt"],
            origin_sha256=day["response_sha256"],
        )
    # On every date compare full stored paths to genuinely truncated inputs at the two
    # controlling closes and their next executable open, for both investable panels.
    cutoff_checks = 0
    for day in sorted(dates):
        bars, spy = books[day], benchmark[day]
        for cutoff in (5, 6, 47, 48):
            known = {
                s: {i: r for i, r in tape.items() if i <= cutoff}
                for s, tape in bars.items()
            }
            market = {i: r for i, r in spy.items() if i <= cutoff}
            for mode in ("wide24", "original3"):
                kwargs = dict(as_of_slot=cutoff, mode=mode)
                assert run_opportunity_day(bars, spy, **kwargs) == run_opportunity_day(
                    known, market, **kwargs
                )
                cutoff_checks += 1
    summary = {}
    for w, (_, _, capital) in p["windows"].items():
        for bps in (2, 5):
            old, v2 = controls[w, bps]
            days = [x["day"] for x in old]
            arms = dict(opening=old, released_cash=v2)
            for mode in ("wide24", "original3"):
                arms[mode] = list(
                    simulation(days, books, benchmark, capital, bps, mode)
                )
            key = f"{w}_{bps}bps"
            summary[key] = {k: stats(v) for k, v in arms.items()}
            for k in ("wide24", "original3"):
                summary[key][k]["cost"] = sum(x["cost"] for x in arms[k])
                summary[key][k]["scan_reasons"] = dict(
                    Counter(d["reason"] for row in arms[k] for d in row["decisions"])
                )
                summary[key][k]["new_2k_vs_opening"] = sum(
                    a["net"] >= 2000 > b["net"] for a, b in zip(arms[k], old)
                )
                summary[key][k]["lost_2k_vs_opening"] = sum(
                    a["net"] < 2000 <= b["net"] for a, b in zip(arms[k], old)
                )
                summary[key][k]["new_loss_2k_vs_opening"] = sum(
                    a["net"] <= -2000 < b["net"] for a, b in zip(arms[k], old)
                )
            for name in ("opening", "released_cash"):
                arms[name] = [
                    {k: x[k] for k in ("day", "start", "end", "net")}
                    for x in arms[name]
                ]
            write(out / (key + ".json.gz"), arms)
            print(
                key,
                {k: round(v["net"], 2) for k, v in summary[key].items()},
                flush=True,
            )
    write(out / "summary.json", summary)
    write(
        out / "receipts.json",
        dict(
            completed=datetime.now(timezone.utc).isoformat(),
            inputs=receipts,
            missing_stock_slots=dict(missing),
            cutoff_checks=cutoff_checks,
            benchmark_inputs={
                str(f.relative_to(ROOT)): sha256(f.read_bytes()).hexdigest()
                for f in (
                    previous / "older_price_check/spy.json.gz",
                    source / "fetch/spy_later.json.gz",
                )
            },
            classifier="No text used. Pre-news v2 control equals opening by construction.",
            code_sha256={
                f.name: sha256(f.read_bytes()).hexdigest()
                for f in (
                    Path(__file__),
                    ROOT / "backend/app/research/opportunity_rotation.py",
                    source / "protocol.json",
                )
            },
            source_note="Full historical SIP bars acquired retrospectively; previously selected static panel, no survivorship-free claim. Only original reference archive complete sessions.",
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=ROOT / ".local_backups/quant-opportunity-20261120/universe",
    )
    parser.add_argument(
        "--wide",
        type=Path,
        default=ROOT / ".local_backups/quant-active-system-20261120/stocks_in_play",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        default=ROOT / ".local_backups/quant-catalyst-intraday-20261120",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.source, args.wide, args.previous, args.output)
