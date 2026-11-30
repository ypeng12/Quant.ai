#!/usr/bin/env python3
"""Replay both frozen intraday rules on the archived explorer or an OHLCV CSV."""

import argparse
import csv
from datetime import datetime, time, timedelta
import gzip
import hashlib
import json
import math
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.research.active_intraday_system import (  # noqa: E402 (local backend bootstrap)
    Bar,
    Setup,
    SYMBOLS,
    VARIANTS,
    allocate,
    decide,
    fill_controls,
)

NY = ZoneInfo("America/New_York")
FIVE = timedelta(minutes=5)
ARCHIVE_HASH = "8562c70c5aaa95a7ed8714322acaef70b7587ebc547245db5560d8c0f06be646"
START = 50_000.0


def rows_from_archive(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != ARCHIVE_HASH:
        raise ValueError("Archived comparison source digest changed")
    with gzip.open(path, "rt") as handle:
        data = json.load(handle)
    if len(data["dates"]) != 32 or len(data["series"]) != 32 * 3:
        raise ValueError("Unexpected historical panel")
    for series in data["series"]:
        for point in series["points"]:
            bar = datetime.fromisoformat(point["bar_start"])
            if datetime.fromisoformat(point["timestamp"]) != bar + FIVE:
                raise ValueError("Incomplete or shifted source bar")
            yield series["symbol"], bar, point["price"]


def rows_from_csv(path):
    with path.open() as handle:
        for row in csv.DictReader(handle):
            yield (
                row["symbol"],
                datetime.fromisoformat(row["bar_open_utc"].replace("Z", "+00:00")),
                row,
            )


def panel(path):
    data = {}
    rows = rows_from_csv(path) if path.suffix == ".csv" else rows_from_archive(path)
    for symbol, at, price in rows:
        if symbol not in SYMBOLS:
            continue
        if at.tzinfo is None:
            raise ValueError("Ambiguous timezone")
        at = at.astimezone(NY)
        open_price, high, low, close, volume = (
            float(price[k]) for k in ("open", "high", "low", "close", "volume")
        )
        if not all(
            math.isfinite(x) for x in (open_price, high, low, close, volume)
        ) or not (
            0 < low <= min(open_price, close) <= max(open_price, close) <= high
            and volume >= 0
        ):
            raise ValueError("Invalid OHLCV")
        data.setdefault(str(at.date()), {}).setdefault(symbol, []).append(
            Bar(at, open_price, high, low, close, volume)
        )
    for day, series in data.items():
        first = datetime.combine(datetime.fromisoformat(day).date(), time(9, 30), NY)
        grid = [first + bar_index * FIVE for bar_index in range(78)]
        if set(series) != set(SYMBOLS):
            raise ValueError(f"Missing symbol on {day}")
        for bars in series.values():
            bars.sort(key=lambda b: b.at)
            if [b.at for b in bars] != grid:
                raise ValueError(f"Incomplete bar grid on {day}")
    if not data:
        raise ValueError("Empty input")
    return data


def write_table(path, rows):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", newline="") as out:
        w = csv.DictWriter(out, fieldnames=rows[0])
        w.writeheader()
        w.writerows(rows)


def max_drawdown(equities):
    peak = START
    drawdown = 0.0
    for equity in equities:
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
    return drawdown


def replay(data, variant, bps, output):
    rate = bps / 10000
    capital = START
    fills, decisions, daily, stock_daily, marks = [], [], [], [], []
    for day, series in sorted(data.items()):
        cash = opening = capital
        holdings = dict.fromkeys(SYMBOLS, 0)
        current_targets = dict.fromkeys(SYMBOLS, 0.0)
        setups = {s: Setup() for s in SYMBOLS}
        histories = {s: [] for s in SYMBOLS}
        daily_fill_start = len(fills)
        for bar_index in range(78):
            now = series[SYMBOLS[0]][bar_index].at
            opens = {s: series[s][bar_index].open for s in SYMBOLS}
            open_equity = cash + sum(holdings[s] * opens[s] for s in SYMBOLS)
            if bar_index > 0:
                decision_prices = {s: histories[s][-1].close for s in SYMBOLS}
                decision_equity = cash + sum(
                    holdings[s] * decision_prices[s] for s in SYMBOLS
                )
                if bar_index == 77:
                    reasons = dict.fromkeys(SYMBOLS, "scheduled_1555")
                    targets = dict.fromkeys(SYMBOLS, 0.0)
                else:
                    reasons = decide(variant, histories, setups)
                    targets = allocate(setups)
                requested_shares = {
                    s: (
                        int(targets[s] * decision_equity / decision_prices[s])
                        if targets[s] != current_targets[s] or bar_index == 77
                        else holdings[s]
                    )
                    for s in SYMBOLS
                }
                approved_shares = (
                    fill_controls(requested_shares, holdings, opens, open_equity, rate)
                    if requested_shares != holdings
                    else requested_shares
                )
                made_fill = False
                for s in SYMBOLS:
                    fill_quantity = approved_shares[s] - holdings[s]
                    cost = abs(fill_quantity) * opens[s] * rate
                    decisions.append(
                        dict(
                            date=day,
                            symbol=s,
                            completed_bar_start=histories[s][-1].at.isoformat(),
                            decision_at=now.isoformat(),
                            decision_price=decision_prices[s],
                            reason=reasons[s],
                            desired_portfolio_weight=targets[s],
                            held_before=holdings[s],
                            requested_shares=requested_shares[s],
                            capped_shares=approved_shares[s],
                            signed_filled_quantity=fill_quantity,
                        )
                    )
                    if fill_quantity:
                        made_fill = True
                        fills.append(
                            dict(
                                date=day,
                                at=now.isoformat(),
                                symbol=s,
                                reason=reasons[s],
                                quantity=fill_quantity,
                                price=opens[s],
                                notional=abs(fill_quantity) * opens[s],
                                cost_usd=cost,
                                shares_after=approved_shares[s],
                            )
                        )
                        cash -= fill_quantity * opens[s] + cost
                        holdings[s] = approved_shares[s]
                current_targets = targets
                if made_fill:
                    post_fill_equity = cash + sum(
                        holdings[s] * opens[s] for s in SYMBOLS
                    )
                    weights = [
                        abs(holdings[s]) * opens[s] / post_fill_equity for s in SYMBOLS
                    ]
                    if sum(weights) > 0.9500000001 or max(weights) > 0.7000000001:
                        raise AssertionError("Immediate post-fill limits exceeded")
            asset_values = {
                s: holdings[s] * series[s][bar_index].close for s in SYMBOLS
            }
            equity = cash + sum(asset_values.values())
            marks.append(
                dict(
                    date=day,
                    at=(now + FIVE).isoformat(),
                    equity=equity,
                    gross_exposure=sum(abs(v) for v in asset_values.values()) / equity,
                    net_exposure=sum(asset_values.values()) / equity,
                    largest_name_weight=max(abs(v) for v in asset_values.values())
                    / equity,
                )
            )
            for s in SYMBOLS:
                histories[s].append(series[s][bar_index])
        if any(holdings.values()):
            raise AssertionError("Overnight inventory")
        capital = cash
        trades = fills[daily_fill_start:]
        attribution = []
        for s in SYMBOLS:
            orders = [f for f in trades if f["symbol"] == s]
            gross = -sum(f["quantity"] * f["price"] for f in orders)
            cost = sum(f["cost_usd"] for f in orders)
            assert sum(f["quantity"] for f in orders) == 0
            attribution.append(gross - cost)
            stock_daily.append(
                dict(
                    date=day,
                    symbol=s,
                    gross_usd=gross,
                    cost_usd=cost,
                    net_usd=gross - cost,
                    orders=len(orders),
                )
            )
        assert math.isclose(sum(attribution), capital - opening, abs_tol=1e-7)
        daily.append(
            dict(
                date=day,
                start=opening,
                end=capital,
                net_usd=capital - opening,
                orders=len(trades),
            )
        )
    cost = sum(f["cost_usd"] for f in fills)
    turnover = sum(f["notional"] for f in fills)
    assert math.isclose(cost, turnover * rate, abs_tol=1e-8)
    output.mkdir(parents=True, exist_ok=True)
    for name, records in [
        ("decisions.csv.gz", decisions),
        ("fills.csv", fills),
        ("daily.csv", daily),
        ("stock_daily.csv", stock_daily),
        ("marks.csv.gz", marks),
    ]:
        if records:
            write_table(output / name, records)
    result = dict(
        variant=variant,
        bps=bps,
        sessions=len(daily),
        start=daily[0]["date"],
        end=daily[-1]["date"],
        initial=START,
        ending=capital,
        gross=capital - START + cost,
        net=capital - START,
        friction=cost,
        notional=turnover,
        orders=len(fills),
        positive_days=sum(d["net_usd"] > 0 for d in daily),
        best=max(daily, key=lambda d: d["net_usd"]),
        worst=min(daily, key=lambda d: d["net_usd"]),
        close_drawdown=max_drawdown(d["end"] for d in daily),
        bar_close_drawdown=max_drawdown(m["equity"] for m in marks),
        avg_gross_exposure=sum(m["gross_exposure"] for m in marks) / len(marks),
        max_gross_marked=max(m["gross_exposure"] for m in marks),
        max_name_marked=max(m["largest_name_weight"] for m in marks),
        thresholds={
            str(t): {
                "gain": sum(d["net_usd"] >= t for d in daily),
                "loss": sum(d["net_usd"] <= -t for d in daily),
            }
            for t in (2000, 3000, 10000, 20000)
        },
        stock_net={
            s: sum(r["net_usd"] for r in stock_daily if r["symbol"] == s)
            for s in SYMBOLS
        },
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = panel(args.input)
    if args.output.exists():
        raise FileExistsError("Use a new result directory")
    results = []
    for variant in VARIANTS:
        for bps in (2, 5):
            result = replay(data, variant, bps, args.output / variant / f"{bps}bps")
            results.append(result)
            print(variant, bps, round(result["net"], 2), result["orders"], flush=True)
    bundle = {
        "source_sha256": hashlib.sha256(args.input.read_bytes()).hexdigest(),
        "symbols": SYMBOLS,
        "sessions": len(data),
        "bars_per_day_per_symbol": 78,
        "results": results,
    }
    (args.output / "summary.json").write_text(json.dumps(bundle, indent=2) + "\n")


if __name__ == "__main__":
    main()
