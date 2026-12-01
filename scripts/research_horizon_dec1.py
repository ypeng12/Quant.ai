"""Compare identical prior-close selections under intraday and short-term holding periods."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from math import isclose, isfinite
from pathlib import Path
from statistics import fmean, median
import sys

import exchange_calendars as xcals
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.market_data.history import credentials

PUBLIC = ROOT / "reports/strategy_flex_20261201"
PROTOCOL = PUBLIC / "horizon_protocol.json"
PRIVATE = ROOT / ".local_backups/strategy-flex-20261201/horizon"
DATA_URL = "https://data.alpaca.markets/v2/stocks/bars"
START = "2023-11-01"
END = "2026-11-30"


def write(path, data):
    content = (
        json.dumps(data, indent=None if path.suffix == ".gz" else 2, allow_nan=False)
        + "\n"
    ).encode()
    if path.suffix == ".gz":
        content = gzip.compress(content, mtime=0)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(content)
    temp.replace(path)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def download(symbols, adjustment, destination):
    if destination.exists():
        return
    key, secret = credentials()
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    params = dict(
        symbols=",".join(symbols),
        start=START,
        end=END + "T23:59:59Z",
        limit=10000,
        feed="sip",
        timeframe="1Day",
        adjustment=adjustment,
        asof="-",
        sort="asc",
    )
    by_symbol = {s: {} for s in symbols}
    tokens = set()
    pages = 0
    zero_volume_rows = {s: 0 for s in symbols}
    while True:
        result = requests.get(
            DATA_URL,
            params=params,
            headers=headers,
            timeout=(5, 45),
            allow_redirects=False,
        )
        result.raise_for_status()
        body = result.json()
        for symbol, bars in body["bars"].items():
            for row in bars:
                day = row["t"][:10]
                if row["v"] == 0 and row.get("n") == 0:
                    zero_volume_rows[symbol] += 1
                    continue
                if day in by_symbol[symbol] or not all(
                    isfinite(row[k]) and row[k] > 0 for k in ("o", "c", "v")
                ):
                    raise ValueError(f"Invalid or duplicate {symbol} bar {day}")
                by_symbol[symbol][day] = [row["o"], row["c"], row["v"]]
        pages += 1
        token = body.get("next_page_token")
        if not token:
            break
        if token in tokens:
            raise ValueError("Repeated Alpaca page token")
        tokens.add(token)
        params["page_token"] = token
    write(
        destination,
        dict(
            endpoint=DATA_URL,
            adjustment=adjustment,
            pages=pages,
            start=START,
            end=END,
            zero_trade_placeholders=zero_volume_rows,
            captured_at_utc=datetime.now(timezone.utc).isoformat(),
            bars=by_symbol,
        ),
    )


def selections(days, raw, adjusted, universe):
    """Signal for day t reads only the previous 21 scheduled sessions through t-1."""
    out = {}
    for i, day in enumerate(days):
        hist = days[max(0, i - 21) : i]
        if len(hist) < 21:
            out[day] = None
            continue
        first, last = hist[-6], hist[-1]
        spy = adjusted["SPY"][last][1] / adjusted["SPY"][first][1] - 1
        candidates = []
        for symbol in universe:
            r, adj = raw[symbol], adjusted[symbol]
            if any(d not in r or d not in adj for d in hist) or r[last][1] < 10:
                continue
            if fmean(r[d][1] * r[d][2] for d in hist[-20:]) < 100_000_000:
                continue
            stock = adj[last][1] / adj[first][1] - 1
            if stock > max(0.0, spy):
                candidates.append((-(stock - spy), symbol))
        out[day] = min(candidates)[1] if candidates else None
    return out


def simulate(
    days, picks, adjusted, *, horizon, bps, start, mode="matched_four", benchmark=None
):
    fee = bps / 10_000
    count = {"matched_four": 4, "first_free": 1}[mode]
    cash = [start / count] * count
    positions = [None] * count
    previous_equity = start
    ledger = []
    trades = []
    for i, day in enumerate(days):
        gap = intraday = fees = open_gross = closed_gross = 0.0
        symbol = picks[day]
        sleeve = i % count
        # The three-session block leaves every horizon enough time to exit by phase end.
        can_buy = symbol and i + 3 < len(days) and positions[sleeve] is None
        if can_buy:
            symbol = benchmark or symbol
            opening = adjusted[symbol][day][0]
            notional = cash[sleeve] / (1 + fee)
            fees += notional * fee
            cash[sleeve] = 0.0
            positions[sleeve] = dict(
                symbol=symbol, units=notional / opening, entry=i, exit=i + horizon
            )
            trades.append(
                dict(
                    date=day,
                    symbol=symbol,
                    sleeve=sleeve,
                    notional=notional,
                    exit=days[i + horizon],
                )
            )
        for j, pos in enumerate(positions):
            if pos is None:
                continue
            name = pos["symbol"]
            if day not in adjusted[name]:
                raise ValueError(
                    f"Missing held ticker bar {name} {day}; simulation cannot mark the account."
                )
            units = pos["units"]
            opening, close, _ = adjusted[name][day]
            if pos["entry"] < i:
                gap += units * (opening - adjusted[name][days[i - 1]][1])
            intraday += units * (close - opening)
            open_gross += units * opening
            closing_value = units * close
            if i == pos["exit"]:
                cash[j] += closing_value * (1 - fee)
                fees += closing_value * fee
                positions[j] = None
            else:
                closed_gross += closing_value
        equity = sum(cash) + closed_gross
        pnl = equity - previous_equity
        if not isclose(pnl, gap + intraday - fees, abs_tol=1e-7):
            raise ArithmeticError("Daily NAV change does not reconcile")
        ledger.append(
            dict(
                day=day,
                equity=equity,
                net=pnl,
                pct=100 * pnl / previous_equity,
                overnight=gap,
                day_move=intraday,
                fees=fees,
                invested_open_pct=100 * open_gross / (previous_equity + gap),
                invested_close_pct=100 * closed_gross / equity,
                pick=picks[day],
                entered=bool(can_buy),
            )
        )
        previous_equity = equity
    if any(positions):
        raise ArithmeticError("Portfolio not flat at phase end")
    return ledger, trades


def summarize(ledger, trades, start):
    peak = start
    drawdown = 0
    for row in ledger:
        peak = max(peak, row["equity"])
        drawdown = min(drawdown, row["equity"] / peak - 1)
    daily = lambda r: dict(
        day=r["day"], net_usd=round(r["net"], 2), pct=round(r["pct"], 4)
    )
    gapday = min(ledger, key=lambda r: r["overnight"])
    pct = [r["pct"] for r in ledger]
    pnls = [r["net"] for r in ledger]
    wins = sum(x > 0.00001 for x in pnls)
    losses = sum(x < -0.00001 for x in pnls)
    return dict(
        sessions=len(ledger),
        entries=len(trades),
        net_usd=round(sum(pnls), 2),
        total_pct=round(100 * sum(pnls) / start, 4),
        wins=wins,
        losses=losses,
        flat=len(ledger) - wins - losses,
        winning_session_pct=round(100 * wins / len(ledger), 2),
        mean_daily_usd=round(fmean(pnls), 2),
        mean_daily_pct=round(fmean(pct), 4),
        median_daily_usd=round(median(pnls), 2),
        max_drawdown_pct=round(100 * drawdown, 4),
        best_day=daily(max(ledger, key=lambda r: r["pct"])),
        worst_day=daily(min(ledger, key=lambda r: r["pct"])),
        largest_dollar_gain=daily(max(ledger, key=lambda r: r["net"])),
        largest_dollar_loss=daily(min(ledger, key=lambda r: r["net"])),
        days_ge_2000=sum(p >= 2000 for p in pnls),
        days_ge_3000=sum(p >= 3000 for p in pnls),
        days_ge_10000=sum(p >= 10000 for p in pnls),
        days_le_minus_2000=sum(p <= -2000 for p in pnls),
        days_le_minus_10000=sum(p <= -10000 for p in pnls),
        overnight_usd=round(sum(r["overnight"] for r in ledger), 2),
        regular_hours_usd=round(sum(r["day_move"] for r in ledger), 2),
        costs_usd=round(sum(r["fees"] for r in ledger), 2),
        worst_overnight=dict(day=gapday["day"], usd=round(gapday["overnight"], 2))
        if gapday["overnight"]
        else None,
        mean_open_exposure_pct=round(fmean(r["invested_open_pct"] for r in ledger), 2),
        mean_close_exposure_pct=round(
            fmean(r["invested_close_pct"] for r in ledger), 2
        ),
    )


def run():
    protocol = json.loads(PROTOCOL.read_text())
    PRIVATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    panel = protocol["universe"]
    sources = {}
    bars = {}
    for adj in ("raw", "all"):
        path = PRIVATE / (adj + ".json.gz")
        download(panel + ["SPY"], adj, path)
        snapshot = json.loads(gzip.decompress(path.read_bytes()))
        bars[adj] = snapshot["bars"]
        if (
            set(bars[adj]) != set(panel + ["SPY"])
            or snapshot["start"] != START
            or snapshot["end"] != END
            or snapshot["adjustment"] != adj
        ):
            raise ValueError("Unexpected bar cache")
        sources[adj] = dict(
            sha256=digest(path),
            pages=snapshot["pages"],
            received_at=snapshot["captured_at_utc"],
            zero_trade_placeholders={
                k: v for k, v in snapshot["zero_trade_placeholders"].items() if v
            },
        )
    calendar = xcals.get_calendar("XNYS")
    days = [d.strftime("%Y-%m-%d") for d in calendar.sessions_in_range(START, END)]
    if any(d not in bars["all"]["SPY"] for d in days):
        raise ValueError("Incomplete XNYS benchmark")
    coverage = {}
    for symbol in panel + ["SPY"]:
        raw = bars["raw"][symbol]
        adj = bars["all"][symbol]
        if raw.keys() != adj.keys():
            raise ValueError(f"Raw and adjusted coverage differ for {symbol}")
        covered = [d for d in days if d in raw]
        coverage[symbol] = dict(
            sessions=len(covered), from_day=covered[0], to_day=covered[-1]
        )
    picks = selections(days, bars["raw"], bars["all"], panel)
    base = protocol["account_base_usd_each_phase"]
    result = dict(
        protocol_sha256=digest(PROTOCOL),
        market_data=sources,
        coverage=coverage,
        account_base_usd=base,
        computed_at_utc=datetime.now(timezone.utc).isoformat(),
        scope="Historical, single fixed candidate panel, previously examined market periods. No cross-sectional index membership history. No actual fills, verified sentiment alpha, or live P&L. Later period is retrospective and chronologically separate.",
        price_model="SIP daily open/close proxies, not auction confirmations. Fractional notional and historical total-return adjustments approximate splits, dividends and spin-offs; no implementation of event payment lags. No interest or taxes.",
        phases={},
    )
    all_ledgers = {}
    for phase in ("development", "later"):
        first, last = protocol[phase]
        sample = [d for d in days if first <= d <= last]
        if sample[0] != first or sample[-1] != last:
            raise ValueError("Unexpected phase dates")
        phase_results = dict(
            first=first, last=last, sessions=len(sample), strategies={}
        )
        for mode, ref in (
            ("matched_four", None),
            ("matched_four", "SPY"),
            ("first_free", None),
        ):
            key = mode + ("_spy" if ref else "_stock")
            phase_results["strategies"][key] = {}
            for bps in protocol["bps_each_side"]:
                out = {}
                matched_dates = None
                for h in protocol["horizons_overnights"]:
                    ledger, trades = simulate(
                        sample,
                        picks,
                        bars["all"],
                        horizon=h,
                        bps=bps,
                        start=base,
                        mode=mode,
                        benchmark=ref,
                    )
                    if mode == "matched_four":
                        entry_dates = [(r["date"], r["symbol"]) for r in trades]
                        if matched_dates is not None and entry_dates != matched_dates:
                            raise ValueError("Matched portfolio changed entry set")
                        matched_dates = entry_dates
                    out[str(h)] = summarize(ledger, trades, base)
                    all_ledgers[f"{phase}/{key}/{bps}/{h}"] = dict(
                        daily=ledger, trades=trades
                    )
                phase_results["strategies"][key][str(bps)] = out
        result["phases"][phase] = phase_results
    ledger_file = PRIVATE / "ledgers.json.gz"
    write(ledger_file, all_ledgers)
    result["private_ledger_sha256"] = digest(ledger_file)
    write(PUBLIC / "horizon_summary.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    run()
