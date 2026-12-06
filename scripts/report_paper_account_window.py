"""Collect a rolling, cash-flow-adjusted P&L window from an Alpaca paper account."""

import argparse
from datetime import date, datetime, time, timedelta
from pathlib import Path
import os
import sys

from dotenv import dotenv_values
import requests

from audit_broker_fill_capture import NY, ZERO, audit_cashflows, decimal
from scheduled_610_capture import atomic_json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.broker.credentials import PAPER_ENDPOINT, resolve_trading_credentials


def nonfill_activities(get, start, end):
    params = dict(after=start.isoformat(), until=end.isoformat(), direction="asc", page_size=100)
    cursors, adjustments = set(), []
    while True:
        rows = get("account/activities", params)
        adjustments.extend(row for row in rows if row["activity_type"] != "FILL")
        if len(rows) < params["page_size"]:
            return adjustments
        cursor = rows[-1]["id"]
        if cursor in cursors:
            raise ValueError("Account activity cursor was repeated")
        cursors.add(cursor)
        params["page_token"] = cursor


def build_window(calendar, history, activities, now, current=None):
    stamps, equities, pnls = (history[k] for k in ("timestamp", "equity", "profit_loss"))
    if history["timeframe"] != "1D" or len({len(stamps), len(equities), len(pnls)}) != 1:
        raise ValueError("Invalid daily portfolio history")
    days = [datetime.fromtimestamp(t, NY).date().isoformat() for t in stamps]
    if len(set(days)) != len(days):
        raise ValueError("Duplicate daily equity marks")
    history_by_day = {d: (decimal(e), decimal(p)) for d, e, p in zip(days, equities, pnls)
                      if e is not None and p is not None}
    base_day = calendar[0]["date"]
    baseline = history_by_day[base_day][0]
    if baseline <= ZERO:
        raise ValueError("A positive baseline account equity is required")
    previous_day, previous_equity, cumulative = base_day, baseline, ZERO
    fees = flows = ZERO
    has_transfers = False
    rows = []
    for session in calendar[1:]:
        day = session["date"]
        if day <= previous_day:
            raise ValueError("Exchange calendar is not strictly ordered")
        ledger = audit_cashflows(activities, previous_day, day, unfiltered_complete=True)
        if not ledger["external_flow_adjustment_verified"]:
            raise ValueError(f"Unclassified account activities on or before {day}")
        flow = ledger["external_cashflow_net_in_recognized_types"]
        fee = ledger["fee_amount"]
        has_transfers |= bool(ledger["external_cashflow_activity_count"])
        partial = day == now.date().isoformat() and current is not None
        if partial:
            if current["currency"] != "USD" or decimal(current["last_equity"]) != previous_equity:
                raise ValueError("Current paper account does not reconcile to the previous close")
            equity = decimal(current["equity"])
        else:
            equity, broker_pnl = history_by_day[day]
            if abs(equity - previous_equity - flow - broker_pnl) > decimal("0.01"):
                raise ValueError(f"Broker and cash-flow-adjusted P&L disagree on {day}")
        pnl = equity - previous_equity - flow
        cumulative += pnl
        fees += fee
        flows += flow
        state = "final"
        if partial:
            state = "intraday" if now.time() < time.fromisoformat(session["close"]) else "after_close"
        rows.append(dict(date=day, equity=float(equity), pnl=float(pnl), cumulative=float(cumulative),
                         return_pct=(float(100*pnl/previous_equity) if previous_equity and not
                                     ledger["external_cashflow_activity_count"] else None),
                         flow=float(flow), partial=partial, mark_state=state, booked_fee=float(fee),
                         market_close_et=session["close"]))
        previous_equity, previous_day = equity, day
    return dict(source="Alpaca paper trading account, USD", as_of_et=now.isoformat(),
                baseline_date=base_day, baseline_equity=float(baseline), current_equity=float(previous_equity),
                total_pnl=float(cumulative), total_return_pct=None if has_transfers else float(100*cumulative/baseline),
                external_flows=float(flows), fees_booked_usd=float(fees), rows=rows)


def collect(end_day, sessions, client):
    def get(path, params=None):
        response = client.get(f"{PAPER_ENDPOINT}/v2/{path}", params=params, timeout=30, allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f"Paper account GET {path} returned HTTP {response.status_code}")
        return response.json()

    now = datetime.now(NY)
    if sessions < 1 or end_day > now.date():
        raise ValueError("Expected at least one session and a date no later than today in New York")
    earliest = end_day - timedelta(days=sessions * 2 + 14)
    calendar = get("calendar", dict(start=earliest.isoformat(), end=end_day.isoformat()))
    calendar = [s for s in calendar if
                s["date"] < now.date().isoformat() or now.time() >= time.fromisoformat(s["open"])]
    if len(calendar) < sessions + 1:
        raise ValueError("Requested window is missing a baseline session")
    calendar = calendar[-(sessions + 1):]
    start = datetime.combine(date.fromisoformat(calendar[0]["date"]), time.min, NY)
    last = date.fromisoformat(calendar[-1]["date"])
    end = datetime.combine(last, time(23, 59, 59), NY)
    history = get("account/portfolio/history", dict(start=start.isoformat(), end=end.isoformat(), timeframe="1D"))
    current = get("account") if last == now.date() else None
    observed = datetime.now(NY)
    if observed.date() != now.date():
        raise ValueError("Session date changed during collection")
    # Fees and journals may post after the requested window with an earlier effective date.
    # Use the retrieval clock for pagination and the effective date for attribution.
    adjustments = nonfill_activities(get, start, observed)
    return build_window(calendar, history, adjustments, observed, current)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--sessions", type=int, default=15)
    parser.add_argument("--date", type=date.fromisoformat, default=datetime.now(NY).date())
    args = parser.parse_args()
    credentials = resolve_trading_credentials({**dotenv_values(ROOT / "backend/.env"), **os.environ})
    if not credentials or not credentials.is_paper:
        parser.error("Configure the project's Alpaca paper account credentials")
    with requests.Session() as client:
        client.headers.update({"APCA-API-KEY-ID": credentials.key, "APCA-API-SECRET-KEY": credentials.secret})
        result = collect(args.date, args.sessions, client)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(args.output, result)
