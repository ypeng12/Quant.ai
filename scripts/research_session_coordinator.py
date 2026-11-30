"""Post-hoc additive study on archived US equity bars, no broker connection."""

import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median, fmean

if __package__:
    from .research_opening_activity import COMMON, WINDOWS, slots
else:
    from research_opening_activity import COMMON, WINDOWS, slots

INITIAL = 50_000.0
CHECKPOINT = {36: ("12:30", 42), 72: ("15:30", 77)}


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def from_csv(p):
    with p.open() as f:
        return list(csv.DictReader(f))


def table(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def select_market_breadth_candidate(available, boundary):
    """Return the candidate, side, breadth count, two median returns and reason.

    Each symbol maps 5-minute bar-start slots (09:30 is 0) to an OHLCV tuple.
    Supply market observations strictly before the requested fill boundary.
    This pure selection function does not inspect broker state or future prices.
    """
    if boundary not in CHECKPOINT:
        raise ValueError("Expected the 12:30 or 15:30 decision boundary")
    if len(available) != 24 or not COMMON.issubset(available):
        return None, 0, 0, None, None, "missing_24_stock_input"
    if any(slot >= boundary for bars in available.values() for slot in bars):
        raise ValueError(
            "Input contains a bar that has not completed at the decision time"
        )
    session = {}
    recent = {}
    for s, bars in available.items():
        if 0 not in bars or any(i not in bars for i in range(boundary - 6, boundary)):
            return None, 0, 0, None, None, "missing_24_stock_input"
        end = bars[boundary - 1][3]
        session[s] = end / bars[0][0] - 1
        recent[s] = end / bars[boundary - 6][0] - 1
    a, b = median(session.values()), median(recent.values())
    side = 1 if a > 0 and b > 0 else -1 if a < 0 and b < 0 else 0
    aligned = sum(r * side > 0 for r in recent.values())
    if not side or aligned < 16:
        return None, side, aligned, a, b, "market_filter"
    candidates = [s for s in COMMON if recent[s] * side > 0 and session[s] * side > 0]
    if not candidates:
        return None, side, aligned, a, b, "no_aligned_common_stock"
    return (
        min(candidates, key=lambda s: (-recent[s] * side, s)),
        side,
        aligned,
        a,
        b,
        "eligible",
    )


def size(cash, held, prices, symbol, side, rate, max_qty=None):
    equity = cash + sum(q * prices[s] for s, q in held.items() if q)
    gross = sum(abs(q) * prices[s] for s, q in held.items() if q)
    # Additional leg applies exactly one fee when marked immediately at its entry price.
    gross_room = (0.95 * equity - gross) / (1 + 0.95 * rate)
    name_room = (0.70 * equity - abs(held[symbol]) * prices[symbol]) / (1 + 0.70 * rate)
    budget = min(
        gross_room,
        name_room,
        0.30 * equity if max_qty is None else max_qty * prices[symbol],
    )
    return side * max(0, math.floor(budget / prices[symbol]))


def drawdown(values):
    peak = INITIAL
    worst = 0.0
    for x in values:
        peak = max(peak, x)
        worst = min(worst, x / peak - 1)
    return worst


def simulate(window, bps, add, by_day, morning_rows):
    lo, hi = WINDOWS[window]
    days = sorted(d for d in by_day if lo <= d <= hi)
    capital = INITIAL
    rate = bps / 10000
    daily = []
    fills = []
    decisions = []
    marks = []
    exposures = []
    entry_caps = []
    for day in days:
        bars = by_day[day]
        start = cash = capital
        held = dict.fromkeys(sorted(COMMON), 0)
        opening_schedule = defaultdict(list)
        late_exits = {}
        prices = {}
        # These are previously frozen baseline events. Events are consumed only on their actual fill bar.
        for row in morning_rows.get(day, []):
            s = row["symbol"]
            q = int(row["side"]) * int(0.45 * start / float(row["signal_close"]))
            entry = int(row["entry_slot"])
            exit_slot = int(row["exit_slot"])
            assert bars[s][entry][0] == float(row["entry"]) and bars[s][exit_slot][
                0
            ] == float(row["exit"])
            opening_schedule[entry].append((s, q, "entry"))
            opening_schedule[exit_slot].append((s, -q, "exit"))
        begin = len(fills)

        def execute(s, q, label, slot, action):
            nonlocal cash
            if not q:
                return
            px = bars[s][slot][0]
            cost = abs(q) * px * rate
            cash -= q * px + cost
            held[s] += q
            fills.append(
                dict(
                    date=day,
                    slot=slot,
                    symbol=s,
                    qty=q,
                    price=px,
                    fee=cost,
                    sleeve=label,
                    action=action,
                )
            )

        for i in range(78):
            pending = None
            if add and i in CHECKPOINT:
                label, exit_at = CHECKPOINT[i]
                # select sees a physically truncated panel, excluding this fill bar and every future bar.
                prefix = {
                    s: {j: b for j, b in rows.items() if j < i}
                    for s, rows in bars.items()
                }
                s, side, count, median_day, median_recent, reason = (
                    select_market_breadth_candidate(prefix, i)
                )
                note = dict(
                    date=day,
                    clock=label,
                    median_since_open=median_day,
                    median_30m=median_recent,
                    breadth_votes=count,
                    candidate=s,
                    side=side,
                    reason=reason,
                    planned_qty=0,
                    filled_qty=0,
                )
                if s:
                    if held[s]:
                        note["reason"] = "selected_stock_held"
                    else:
                        q = size(cash, held, prices, s, side, rate)
                        note["planned_qty"] = q
                        if q:
                            pending = (s, q, label, exit_at, note)
                        else:
                            note["reason"] = "no_budget"
                decisions.append(note)
            for s, q, action in opening_schedule.get(i, []):
                execute(s, q, "morning", i, action)
            if i in late_exits:
                s, q, label = late_exits[i]
                execute(s, q, label, i, "exit")
            if pending:
                s, planned, label, exit_at, note = pending
                required = {s} | {k for k, q in held.items() if q}
                if any(i not in bars[k] for k in required):
                    note["reason"] = "no_current_open"
                else:
                    current = {k: bars[k][i][0] for k in required}
                    q = size(cash, held, current, s, side, rate, max_qty=abs(planned))
                    if q:
                        execute(s, q, label, i, "entry")
                        late_exits[exit_at] = (s, -q, label)
                        note["reason"] = "filled"
                        note["filled_qty"] = q
                        equity = cash + sum(
                            n * current[k] for k, n in held.items() if n
                        )
                        ws = [
                            abs(n) * current[k] / equity for k, n in held.items() if n
                        ]
                        assert sum(ws) <= 0.95 + 1e-10 and max(ws) <= 0.70 + 1e-10
                        entry_caps.append((sum(ws), max(ws)))
                    else:
                        note["reason"] = "open_budget_exhausted"
            for s in COMMON:
                if i in bars[s]:
                    prices[s] = bars[s][i][3]
            port = [q * prices[s] for s, q in held.items() if q]
            value = cash + sum(port)
            marks.append(value)
            exposures.append(sum(abs(v) for v in port) / value)
        assert all(q == 0 for q in held.values())
        cashflows = {}
        costs = {}
        day_fills = fills[begin:]
        for label in ("morning", "12:30", "15:30"):
            leg = [f for f in day_fills if f["sleeve"] == label]
            cashflows[label] = -sum(f["qty"] * f["price"] + f["fee"] for f in leg)
            costs[label] = sum(f["fee"] for f in leg)
            assert all(
                sum(f["qty"] for f in leg if f["symbol"] == s) == 0 for s in COMMON
            )
        capital = cash
        assert abs(sum(cashflows.values()) - (capital - start)) < 1e-7
        daily.append(
            dict(
                date=day,
                opening=start,
                closing=capital,
                net=capital - start,
                orders=len(day_fills),
                cost=sum(costs.values()),
                **cashflows,
            )
        )
    rows = [x["net"] for x in daily]
    summary = dict(
        window=window,
        bps=bps,
        arm="combined" if add else "morning_only",
        sessions=len(days),
        ending=capital,
        net=capital - INITIAL,
        fees=sum(r["cost"] for r in daily),
        orders=len(fills),
        positive_days=sum(n > 0 for n in rows),
        best=max(daily, key=lambda x: x["net"]),
        worst=min(daily, key=lambda x: x["net"]),
        avg_gross=fmean(exposures),
        max_gross_marked=max(exposures),
        close_drawdown=drawdown(x["closing"] for x in daily),
        bar_close_drawdown=drawdown(marks),
        thresholds={
            str(t): dict(
                gain=sum(round(x, 2) >= t for x in rows),
                loss=sum(round(x, 2) <= -t for x in rows),
            )
            for t in (2000, 3000, 10000, 20000)
        },
        sleeve_net={
            label: sum(d[label] for d in daily)
            for label in ("morning", "12:30", "15:30")
        },
        sleeve_fees={
            label: sum(f["fee"] for f in fills if f["sleeve"] == label)
            for label in ("morning", "12:30", "15:30")
        },
        decisions=dict(Counter(x["reason"] for x in decisions)),
        maximum_late_entry_gross=max((w[0] for w in entry_caps), default=0.0),
    )
    return summary, daily, fills, decisions


def run(source, opening_replay, output, protocol=None):
    original = json.loads((opening_replay / "summary.json").read_text())
    meta = json.loads((source / "calendar.json").read_text())
    universe = meta["symbols"]
    assert len(universe) == 24
    day_data = {}
    hashes = {}
    for d in meta["days"]:
        if not any(lo <= d <= hi for lo, hi in WINDOWS.values()):
            continue
        p = source / "sessions" / f"{d}.json.gz"
        raw = json.loads(gzip.decompress(p.read_bytes()))
        hashes[d] = digest(p)
        assert raw["day"] == d and raw["feed"] == "sip" and raw["adjustment"] == "raw"
        day_data[d] = {s: slots(raw["bars"].get(s, []), d) for s in universe}
    store = output
    store.mkdir(parents=True, exist_ok=False)
    results = []
    for window in WINDOWS:
        for bps in (2, 5):
            key = f"{window}_original3_{bps}bps"
            trades = from_csv(opening_replay / f"{key}_trades.csv")
            refs = from_csv(opening_replay / f"{key}_daily.csv")
            frozen = defaultdict(list)
            for t in trades:
                frozen[t["date"]].append(t)
            pair = []
            for add in (False, True):
                summary, daily, fills, decisions = simulate(
                    window, bps, add, day_data, frozen
                )
                prefix = f"{window}_{bps}bps_{summary['arm']}"
                table(store / f"{prefix}_daily.csv", daily)
                table(store / f"{prefix}_fills.csv", fills)
                if decisions:
                    table(store / f"{prefix}_decisions.csv", decisions)
                if not add:
                    assert abs(summary["net"] - original[key]["net"]) < 1e-6 and len(
                        refs
                    ) == len(daily)
                    assert all(
                        r["date"] == x["date"]
                        and abs(float(r["net"]) - x["net"]) < 1e-6
                        for r, x in zip(refs, daily)
                    )
                pair.append(summary)
            am, full = pair
            delta = full["net"] - am["net"]
            morning_feedback = full["sleeve_net"]["morning"] - am["net"]
            assert (
                abs(
                    delta
                    - sum(full["sleeve_net"][x] for x in ("12:30", "15:30"))
                    - morning_feedback
                )
                < 1e-6
            )
            result = {
                "morning_only": am,
                "combined": full,
                "incremental_net": delta,
                "morning_sizing_feedback": morning_feedback,
                "additional_orders": full["orders"] - am["orders"],
                "additional_fees": full["fees"] - am["fees"],
            }
            results.append(result)
            print(
                window,
                bps,
                round(am["net"], 2),
                round(full["net"], 2),
                round(delta, 2),
                flush=True,
            )
    (store / "report.json").write_text(json.dumps(results, indent=2) + "\n")
    (store / "receipt.json").write_text(
        json.dumps(
            dict(
                protocol_sha256=digest(protocol) if protocol is not None else None,
                script_sha256=digest(Path(__file__)),
                source_calendar_sha=digest(source / "calendar.json"),
                morning_reference_protocol_sha=digest(source / "protocol.json"),
                input_session_hashes=hashes,
                windows=WINDOWS,
                checks=[
                    "all morning-only daily nets matched archived frozen results at both fee levels",
                    "every sleeve returns to zero inventory daily",
                    "per-day and incremental sleeve cashflows reconciled",
                    "each new afternoon order respects post-fee 95% gross/70% name",
                    "physical bar truncation enforces signal cutoff",
                ],
                eligibility_clock="new orders sized at preceding complete close, filled next open where available",
            ),
            indent=2,
        )
        + "\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Frozen SIP capture directory with calendar.json and sessions/",
    )
    parser.add_argument(
        "--opening-replay",
        type=Path,
        help="Frozen morning results directory (default INPUT/replay)",
    )
    parser.add_argument(
        "--protocol",
        type=Path,
        help="Optional frozen coordination protocol to hash in the receipt",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New directory for the daily, fill, decision and summary records",
    )
    args = parser.parse_args()
    run(
        args.input,
        args.opening_replay or args.input / "replay",
        args.output,
        args.protocol,
    )


if __name__ == "__main__":
    main()
