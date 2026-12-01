"""Compare frozen gross-exposure rules on one shared archive of signed trade intents."""

import argparse
from collections import defaultdict
from math import floor, isclose, isfinite
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts"),
                str(ROOT / "research/financial_sentiment_using_prices")]
from app.research.relative_strength_sizing import (  # noqa: E402
    BASE, allocate_fills, concentration_signal, range_risk_per_share,
)
from research_intraday_pnl_guard import digest, read, write  # noqa: E402
from research_relative_strength_sizing import base_book, inputs  # noqa: E402

OUT = ROOT / "reports/strategy_flex_20261201"
PRIVATE = ROOT / ".local_backups/quant-flex-20261201"
LEGACY = ROOT / ".local_backups/quant-completion-review/issuer_capped_daily.json.gz"
FIXED = {"fixed_50": 0.5, "fixed_80": 0.8, "fixed_100": 1.0}
ARMS = (*FIXED, "range_adaptive")
WINDOWS = ("older1", "older2", "development", "evaluation")
REFERENCE = 50_000
PUBLIC_SEED = 100_000
EPS = 1e-6


def intents(orders, bars, spy):
    scheduled = defaultdict(list)
    for order in orders:
        symbol, slot, signal = order["symbol"], order["slot"], order["signal_slot"]
        if signal + 1 != slot or abs(order["price"] - bars[symbol][slot][0]) > EPS:
            raise ValueError("Original lifecycle is not priced at the next open")
        event = dict(order)
        if order["action"] == "entry":
            side = 1 if order["signed_shares"] > 0 else -1
            direction = concentration_signal(bars[symbol], spy, signal, side)
            risk = range_risk_per_share(bars[symbol], signal)
            close = bars[symbol][signal][3]
            if risk is None or risk <= 0 or not isfinite(close) or close <= 0:
                raise ValueError("Invalid range or close on a pending order")
            event.update(side=side, allowed=order["sleeve"] not in BASE or
                         bool(direction and direction["qualified"]), close=close,
                         range_target=min(1.0, max(0.25, 0.02 * close / risk)))
        scheduled[slot].append(event)
    return scheduled


def day_summary(start, marks, fills):
    curve = np.r_[start, marks]
    highs = np.maximum.accumulate(curve)
    net = curve[-1] - start
    cash_delta = sum(-f["signed_shares"] * f["price"] - f["cost"] for f in fills)
    if not isclose(cash_delta, net, abs_tol=EPS, rel_tol=0):
        raise ValueError("Signed cash flows do not reconcile with the final mark")
    entries = [f for f in fills if f["action"] == "entry"]
    return dict(start=start, end=float(curve[-1]), net=float(net),
                return_fraction=float(net / start), fills=len(fills),
                long_entries=sum(f["signed_shares"] > 0 for f in entries),
                short_entries=sum(f["signed_shares"] < 0 for f in entries),
                fees=sum(f["cost"] for f in fills),
                turnover=sum(abs(f["signed_shares"] * f["price"]) for f in fills),
                min_mark=float(curve.min()), max_mark=float(curve.max()),
                within_day_drawdown_fraction=float((1 - curve / highs).max()),
                within_day_drawdown_usd=float((highs - curve).max()),
                max_gross_at_entry=max((f["gross_at_fill"] for f in entries), default=0))


def day_book(scheduled, bars, start, bps, arm, last=77):
    """Decide the ticket at the previous close. Only trim on the execution open."""
    custom_fixed = type(arm) in (int, float) and isfinite(arm) and arm > 0
    if ((arm not in ARMS and not custom_fixed)
            or not isfinite(start) or start <= 0 or not isfinite(bps) or bps < 0):
        raise ValueError("Invalid book parameters")
    rate = bps / 10_000
    gross_limit = arm if custom_fixed else FIXED.get(arm, 1.0)
    lots, fills, marks = {}, [], []
    cash = start
    peak_mark_gross = 0.0

    def exposures(slot, field):
        values = defaultdict(float)
        for (symbol, _), qty in lots.items():
            values[symbol] += qty * bars[symbol][slot][field]
        return values

    for slot in range(last + 1):
        for e in scheduled.get(slot, ()):
            symbol, sleeve = key = e["symbol"], e["sleeve"]
            price = bars[symbol][slot][0]
            if e["action"] == "exit":
                quantity = -lots.pop(key, 0)
            elif e["action"] == "entry":
                if not e["allowed"]:
                    continue
                base = "catalyst_base" if sleeve == "catalyst_press" else "base"
                if sleeve not in BASE and not lots.get((symbol, base)):
                    continue
                if key in lots or slot == 0:
                    raise ValueError("Overlapping lot or missing decision mark")
                target = e["range_target"] if arm == "range_adaptive" else gross_limit
                leg_weight = 0.75 if sleeve in BASE else 0.25
                sized = floor(marks[-1] * target * leg_weight / e["close"])
                values = exposures(slot, 0)
                wealth = cash + sum(values.values())
                issuer = values.get(symbol, 0.0)
                if issuer * e["side"] < 0:
                    raise ValueError("Opposing lots would hide gross exposure")
                gross = sum(map(abs, values.values()))
                gross_room = (gross_limit * wealth - gross) / (1 + gross_limit * rate)
                name_room = (target * wealth - abs(issuer)) / (1 + target * rate)
                # A gap cannot expand the planned sleeve fraction at its fill.
                leg_fraction = target * leg_weight
                leg_room = leg_fraction * wealth / (1 + leg_fraction * rate)
                funded = min(sized, floor(max(0, min(gross_room, name_room, leg_room)) / price))
                quantity = e["side"] * funded
                if quantity:
                    lots[key] = quantity
            else:
                raise ValueError("Unknown lifecycle action")
            if quantity:
                fee = abs(quantity) * price * rate
                cash -= quantity * price + fee
                values = exposures(slot, 0)
                wealth = cash + sum(values.values())
                gross = sum(map(abs, values.values())) / wealth
                if e["action"] == "entry" and (
                    gross > gross_limit + 1e-9 or abs(values[symbol]) / wealth > target + 1e-9
                ):
                    raise ValueError("New fill exceeds post-fee exposure limit")
                fills.append(dict(symbol=symbol, sleeve=sleeve, slot=slot, action=e["action"],
                                  signed_shares=quantity, price=price, cost=fee, gross_at_fill=gross))
        values = exposures(slot, 3)
        wealth = cash + sum(values.values())
        if wealth <= 0:
            raise ValueError("Insolvent replay")
        marks.append(wealth)
        peak_mark_gross = max(peak_mark_gross, sum(map(abs, values.values())) / wealth)
    if lots:
        raise ValueError("Unclosed lifecycle at end of session")
    return day_summary(start, marks, fills) | dict(peak_mark_gross=peak_mark_gross)


def summarize(rows, *, reset=False):
    start = rows[0]["start"]
    pnl = np.asarray([r["net"] for r in rows])
    pct = np.asarray([r["return_fraction"] for r in rows])
    wins, losses = pnl > EPS, pnl < -EPS
    traded = sum(r["fills"] > 0 for r in rows)
    mark_peak = close_peak = running = start
    max_dd = max_dd_usd = eod_dd = 0.0
    for r in rows:
        if not reset and abs(r["start"] - running) > EPS:
            raise ValueError("Discontinuity in compounding account")
        # Fixed-capital mode tracks an additive P&L curve, leaving trade sizes unchanged.
        shift = running - r["start"] if reset else 0
        minimum, maximum = r["min_mark"] + shift, r["max_mark"] + shift
        max_dd_usd = max(max_dd_usd, mark_peak - minimum, r["within_day_drawdown_usd"])
        if not reset:
            max_dd = max(max_dd, 1 - minimum / mark_peak, r["within_day_drawdown_fraction"])
        mark_peak = max(mark_peak, maximum)
        running += r["net"]
        close_peak = max(close_peak, running)
        eod_dd = max(eod_dd, 1 - running / close_peak)
    return dict(days=len(rows), starting_equity=start, total_net_usd=float(pnl.sum()),
                ending_equity=running, total_return_fraction=float(pnl.sum()) / start,
                mean_day_net_usd=float(pnl.mean()), median_day_net_usd=float(np.median(pnl)),
                positive_days=int(wins.sum()), negative_days=int(losses.sum()),
                no_trade_days=len(rows) - traded, flat_traded_days=traded - int(wins.sum()+losses.sum()),
                win_rate_all=float(wins.mean()), win_rate_traded=float(wins.sum()/traded) if traded else None,
                gain_days_at_least_usd={k:int((pnl >= k).sum()) for k in (550, 2000, 3000, 10000)},
                loss_days_at_least_usd={k:int((pnl <= -k).sum()) for k in (550, 2000, 3000, 10000)},
                gain_days_at_least_1_1pct=int((pct >= .011).sum()), loss_days_at_least_1_1pct=int((pct <= -.011).sum()),
                best_day_usd=float(pnl.max()), worst_day_usd=float(pnl.min()),
                best_day_fraction=float(pct.max()), worst_day_fraction=float(pct.min()),
                profit_factor=float(pnl[wins].sum()/-pnl[losses].sum()) if losses.any() else None,
                max_close_drawdown_fraction=eod_dd, max_mark_drawdown_fraction=None if reset else max_dd,
                max_mark_drawdown_usd=max_dd_usd, fees_usd=sum(r["fees"] for r in rows),
                turnover_usd=sum(r["turnover"] for r in rows), long_entries=sum(r["long_entries"] for r in rows),
                short_entries=sum(r["short_entries"] for r in rows),
                max_gross_at_entry=max(r["max_gross_at_entry"] for r in rows),
                max_gross_at_close_mark=max(r["peak_mark_gross"] for r in rows))


def choose(training):
    ranks = []
    for arm in ARMS:
        regular, stress = training[5][arm], training[15][arm]
        dd = regular["max_mark_drawdown_fraction"]
        if stress["total_net_usd"] > 0 and dd > 0:
            ranks.append((regular["total_return_fraction"] / dd,
                          -regular["max_gross_at_close_mark"], arm))
    return max(ranks)[2] if ranks else None


def run(additional_capital=None):
    tapes, spies, _, periods, receipts = inputs()
    sessions = [(d, w) for w in WINDOWS for d in sorted(tapes) if periods[w][0] <= d <= periods[w][1]]
    if [sum(w == k for _, w in sessions) for k in WINDOWS] != [167, 106, 65, 78]:
        raise ValueError("Unexpected archive coverage")
    days = [d for d, _ in sessions]
    if days != sorted(set(days)):
        raise ValueError("Sessions overlap or are out of order")
    legacy_receipt = read(ROOT / "reports/strategy_completion_review/issuer_capped_replay.json")
    if digest(LEGACY) != legacy_receipt["private_daily_sha256"]:
        raise ValueError("Previous baseline changed")
    prior = {(r["date"],r["cost_bps_per_side"]): r["books"]["relative_strength_entries"]["net"]
             for r in read(LEGACY)}
    books = defaultdict(list)
    capitals = [("reference", PUBLIC_SEED)]
    if additional_capital is not None:
        capitals.append(("additional", additional_capital))
    for day, window in sessions:
        bars, ratios = tapes[day]
        spy = spies[day]
        original = {}
        for bps in (5, 15):
            parent = base_book("sentiment", bars, ratios, spy, (), equity=REFERENCE, bps=bps)
            if parent["positions"] or parent["state"] != "complete":
                raise ValueError(f"Incomplete original parent on {day}")
            original[bps] = parent["events"]
            old = allocate_fills(parent["events"], bars, spy, equity=REFERENCE, cost_bps=bps,
                                 entry_filter="qualified", symbol_limit=.70)
            old_row = day_summary(REFERENCE, [m["equity"] for m in old["marks"]], old["fills"])
            if abs(old_row["net"] - prior[day,bps]) > EPS:
                raise ValueError(f"Published original control does not reconcile on {day}")
            books["fixed_reference", "all", bps, "original_70_95"].append(
                dict(date=day, **old_row, peak_mark_gross=max(m["gross"] for m in old["marks"])))
        same_intents = intents(original[5], bars, spy)
        for bps in (5, 15):
            for arm in ARMS:
                fixed = day_book(same_intents, bars, REFERENCE, bps, arm)
                books["fixed_reference", "all", bps, arm].append(dict(date=day, **fixed))
                for capital_name, seed in capitals:
                    periods_to_fill = ["all", "evaluation"] if window == "evaluation" else ["all"]
                    for group in periods_to_fill:
                        book = books[capital_name, group, bps, arm]
                        start = book[-1]["end"] if book else seed
                        row = day_book(same_intents, bars, start, bps, arm)
                        book.append(dict(date=day, **row))
    summaries = {}
    for (name, group, bps, arm), rows in list(books.items()):
        slices = {group: rows}
        if group == "all":
            slices["training"] = rows[:-78]
            if name == "fixed_reference":
                slices["evaluation"] = rows[-78:]
        for part, subset in slices.items():
            s = summarize(subset, reset=name=="fixed_reference")
            summaries.setdefault(name, {}).setdefault(part, {}).setdefault(bps, {})[arm] = s
    selected = choose(summaries["reference"]["training"])
    report = dict(status="offline_research_only", protocol_sha256=digest(OUT/"allocation_protocol.json"),
                  source_receipts=receipts, previous_control_daily_sha256=digest(LEGACY),
                  matched_legacy_sessions_per_cost=len(sessions),
                  coverage=dict(first=days[0], training_last=days[-79], evaluation_first=days[-78], last=days[-1]),
                  selected_on_first_338=selected, reference=summaries["reference"],
                  fixed_reference=summaries["fixed_reference"],
                  limitations="Three preselected names, previously studied outcome windows, qualifying price decisions, no contemporaneous issuer-news history in this stream. Five-minute close marks exclude within-bar drawdowns. No overnight alpha, borrow, financing, execution queues, margin calls or market impact.")
    write(OUT / "allocation_replay.json", report)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    write(PRIVATE/"allocation_daily.json.gz", [
        dict(capital_source=name, period=part, cost_bps_per_side=bps, arm=arm, daily=rows)
        for (name, part, bps, arm), rows in books.items()
    ])
    write(PRIVATE/"allocation_summary.json", dict(selected=selected, capital=summaries))
    print(f"Replayed {len(days)} sessions. Training selection: {selected}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--additional-capital", type=float, help="Optional private reference starting equity")
    run(parser.parse_args().additional_capital)
