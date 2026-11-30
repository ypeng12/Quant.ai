"""Replay daily P&L exits against versioned fills and five-minute SIP bars."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
import gzip
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from statistics import mean, median, quantiles
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.research.intraday_pnl_guard import run_pnl_guard_day  # noqa: E402
from research_opening_activity import slots  # noqa: E402

ARCHIVE = ROOT / ".local_backups"
OPPORTUNITY = ARCHIVE / "quant-opportunity-20261120"
ORDERS = OPPORTUNITY / "leverage_stress"
OLD_PRICES = ARCHIVE / "quant-press-revision-20261120/untouched/sessions"
RECENT_PRICES = ARCHIVE / "quant-active-system-20261120/stocks_in_play/sessions"
FRIDAY_PRICES = OPPORTUNITY / "universe/fetch/sessions"
DESTINATION = ARCHIVE / "quant-pnl-guard-20261121"


def read(path):
    body = path.read_bytes()
    return json.loads(gzip.decompress(body) if path.suffix == ".gz" else body)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write(path, obj):
    packed = path.suffix == ".gz"
    raw = (json.dumps(obj, allow_nan=False, indent=None if packed else 2) + "\n").encode()
    path.write_bytes(gzip.compress(raw, mtime=0) if packed else raw)


@lru_cache(maxsize=512)
def prices(day, window):
    directory = OLD_PRICES if window == "older1" else RECENT_PRICES
    if window == "diagnostic":
        directory = FRIDAY_PRICES
    path = directory / f"{day}.json.gz"
    session = read(path)
    if session["day"] != day or session["feed"].lower() != "sip":
        raise ValueError(f"Unexpected market data for {day}")
    bars = {s: slots(session["bars"][s], day) for s in ("NVDA", "SNDK", "TSLA")}
    return bars, path


def summarize(rows, policy, protocol):
    data = [r["policies"][policy] for r in rows]
    gains = [d["net_pnl"] for d in data]
    targets = [r["equity"] * protocol["target_return"] for r in rows]
    losses = [-r["equity"] * protocol["loss_limit_return"] for r in rows]
    reached = [d["target_hit_slot"] is not None for d in data]
    baseline_hit = [r["policies"]["baseline"]["target_hit_slot"] is not None for r in rows]
    baseline_gains = [r["policies"]["baseline"]["net_pnl"] for r in rows]
    worst_count = max(1, (len(rows) + 19) // 20)
    return {
        "days": len(rows),
        "first": rows[0]["day"],
        "last": rows[-1]["day"],
        "mean": mean(gains),
        "median": median(gains),
        "total": sum(gains),
        "gross_wins": sum(max(0, g) for g in gains),
        "gross_losses": sum(min(0, g) for g in gains),
        "loss_days": sum(g < -1e-7 for g in gains),
        "flat_days": sum(abs(g) < 1e-7 for g in gains),
        "worst": min(gains),
        "best": max(gains),
        "worst_day": rows[gains.index(min(gains))]["day"],
        "best_day": rows[gains.index(max(gains))]["day"],
        "bottom_5pct_mean": mean(sorted(gains)[:worst_count]),
        "p05": quantiles(gains, n=20, method="inclusive")[0] if len(gains) > 1 else gains[0],
        "ever_target": sum(reached),
        "close_ge_target": sum(g >= t for g, t in zip(gains, targets)),
        "target_then_close_below": sum(h and g < t for h, g, t in zip(reached, gains, targets)),
        "target_then_loss": sum(h and g < -1e-7 for h, g in zip(reached, gains)),
        "loss_days_never_target": sum(not h and g < -1e-7 for h, g in zip(reached, gains)),
        "close_le_loss_limit": sum(g <= floor for g, floor in zip(gains, losses)),
        "usd_gains_at_least": {n: sum(g >= n for g in gains) for n in (550, 2000, 3000, 10000, 11000)},
        "usd_losses_at_least": {n: sum(g <= -n for g in gains) for n in (550, 2000, 3000)},
        "trigger_counts": dict(Counter(d["trigger_reason"] for d in data if d["trigger_reason"])),
        "loss_exit_below_loss_limit": sum(
            d["trigger_reason"] == "loss" and g < floor for d, g, floor in zip(data, gains, losses)
        ),
        "target_exit_below_target": sum(
            d["trigger_reason"] == "target" and g < t for d, g, t in zip(data, gains, targets)
        ),
        "baseline_target_then_negative_saved_to_nonnegative": sum(
            h and b < -1e-7 and g >= -1e-7 for h, b, g in zip(baseline_hit, baseline_gains, gains)
        ),
        "sacrificed_baseline_2000_days": sum(b >= 2000 and g < 2000 for b, g in zip(baseline_gains, gains)),
        "improved_days": sum(g > b + 1e-7 for g, b in zip(gains, baseline_gains)),
        "worsened_days": sum(g < b - 1e-7 for g, b in zip(gains, baseline_gains)),
    }


def replay_window(ledger, window, bps, protocol, mark_rows, input_hashes):
    rows = []
    previous_day = ""
    for row in ledger:
        day = row["day"]
        if previous_day >= day or row["window"] != window:
            raise ValueError(f"Misordered or incorrect ledger window on {day}")
        previous_day = day
        equity = row["start"]
        expected = protocol["diagnostic_equity_usd"] if window == "diagnostic" else protocol["initial_equity_usd"]
        if equity != expected:
            raise ValueError(f"Equity does not match the protocol on {day}")
        bars, price_path = prices(day, window)
        price_key = str(price_path.relative_to(ROOT))
        if price_key not in input_hashes:
            input_hashes[price_key] = digest(price_path)
        policies = {}
        marks = {}
        for policy in protocol["rules"]:
            result = run_pnl_guard_day(
                row["fills"], bars, mode=policy, equity=equity, cost_bps=bps,
                target_return=protocol["target_return"], loss_limit=protocol["loss_limit_return"],
                include_marks=True,
            )
            if policy == "baseline":
                if not isclose(result["net_pnl"], row["net"], rel_tol=0, abs_tol=1e-6):
                    raise ValueError(f"Original net P&L mismatch on {day}")
                if not isclose(result["fees"], row["fees"], rel_tol=0, abs_tol=1e-6):
                    raise ValueError(f"Original fee mismatch on {day}")
            marks[policy] = [[m["slot"], m["pnl"]] for m in result["marks"]]
            policies[policy] = {
                key: result[key] for key in (
                    "net_pnl", "peak_pnl", "min_pnl", "target_hit_slot", "trigger_slot",
                    "trigger_reason", "exit_slot", "fees",
                )
            }
        rows.append({"day": day, "window": window, "equity": equity, "policies": policies})
        mark_rows.append({"day": day, "window": window, "policies": marks})
    if len(rows) != protocol["windows"][window]:
        raise ValueError(f"Incorrect session count in {window}")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, default=DESTINATION / "protocol.json")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    protocol = read(args.protocol)
    if protocol["retained_fraction_of_peak_gains"] != 0.5:
        raise ValueError("The guard implements a fixed 50% share of peak gains")
    receipt = read(ORDERS / "receipt.json")["output"]
    hashes = {}
    summary = {}
    for bps in protocol["cost_bps_per_side"]:
        history, diagnostic, marks = [], [], []
        summary[bps] = {}
        for window in protocol["windows"]:
            file = ORDERS / f"{window}_{bps}bp_1x.json.gz"
            ledger_hash = digest(file)
            if ledger_hash != receipt[file.name]:
                raise ValueError(f"Archived order checksum mismatch for {file}")
            hashes[str(file.relative_to(ROOT))] = ledger_hash
            part = replay_window(read(file), window, bps, protocol, marks, hashes)
            if window == "diagnostic":
                diagnostic = part
                if diagnostic[0]["day"] != protocol["diagnostic_day"]:
                    raise ValueError("Incorrect diagnostic trading day")
            else:
                history.extend(part)
            summary[bps][window] = {mode: summarize(part, mode, protocol) for mode in protocol["rules"]}
        days = [r["day"] for r in history + diagnostic]
        if len(history) != 416 or days != sorted(set(days)):
            raise ValueError("Historical windows must be disjoint and precede the diagnostic session")
        summary[bps]["all"] = {mode: summarize(history, mode, protocol) for mode in protocol["rules"]}
        write(args.output / f"daily_{bps}bp.json.gz", history + diagnostic)
        write(args.output / f"marks_{bps}bp.json.gz", marks)
    write(args.output / "summary.json", summary)
    write(args.output / "receipt.json", {
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "protocol_sha256": digest(args.protocol),
        "script_sha256": digest(Path(__file__)),
        "engine_sha256": digest(ROOT / "backend/app/research/intraday_pnl_guard.py"),
        "inputs_sha256": hashes,
        "output_sha256": {
            name: digest(args.output / name)
            for bps in protocol["cost_bps_per_side"]
            for name in (f"daily_{bps}bp.json.gz", f"marks_{bps}bp.json.gz")
        },
        "summary_sha256": digest(args.output / "summary.json"),
        "absolute_original_fee_and_net_tolerance_usd": 1e-6,
    })


if __name__ == "__main__":
    main()
