"""Paired, read-only replay of a frozen breakout-retest overlay on existing positions."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
from math import floor, isclose
import os
from pathlib import Path
import sys

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts"),
                str(ROOT / "research/financial_sentiment_using_prices")]
from app.alpha.support_resistance import support_resistance_features
from app.broker.credentials import resolve_trading_credentials
from discover_issuer_events import Sources, bars as fetch_bars

OUT = ROOT / "reports/strategy_flex_20261201"
PROTOCOL = OUT / "retest_addon_protocol.json"
CACHE = ROOT / ".local_backups/retest-addon-20261201"
SYMBOLS = ("NVDA", "SNDK", "TSLA")
STEP = pd.Timedelta(minutes=5)
NY = "America/New_York"
CAL = xcals.get_calendar("XNYS")
CUTOFF = pd.Timestamp(json.loads(PROTOCOL.read_text())["information_cutoff_utc"])
COLS = ["open", "high", "low", "close", "volume"]


def write(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, allow_nan=False, indent=2) + "\n")
    temp.replace(path)


def paper_snapshot():
    """Pin a private point-in-time snapshot. GET endpoints only."""
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = CACHE / "paper_inputs.json"
    if path.exists():
        return json.loads(path.read_text())
    cred = resolve_trading_credentials({**dotenv_values(ROOT / "backend/.env"), **os.environ})
    if not cred or not cred.is_paper:
        raise ValueError("Paper environment required")
    headers = {"APCA-API-KEY-ID": cred.key, "APCA-API-SECRET-KEY": cred.secret}

    def get(route, **params):
        r = requests.get(cred.endpoint + "/v2/" + route, headers=headers, params=params,
                         timeout=25, allow_redirects=False)
        if r.status_code != 200:
            raise RuntimeError(f"Paper broker GET {route} returned HTTP {r.status_code}")
        return r.json()

    sessions = CAL.sessions_window(pd.Timestamp(CUTOFF.date()), -15)
    warm = CAL.previous_session(sessions[0])
    start = CAL.session_close(warm)
    # Positions are current. Obtain all fills through the snapshot, including fills after
    # the study cutoff, only to algebraically recover the starting inventory.
    upper = max(CUTOFF, pd.Timestamp.now(tz="UTC")) + pd.Timedelta(minutes=1)
    if upper - CUTOFF > pd.Timedelta(days=4):
        raise ValueError("Restore archived paper_inputs.json to reproduce the position anchor")
    route = "account/activities/FILL"

    def fetch_day(bounds):
        lo, hi = bounds
        params = dict(after=lo.isoformat(), until=hi.isoformat(), direction="asc", page_size=100)
        found = {}
        while True:
            rows = get("account/activities", **params)
            if not rows:
                break
            old = len(found)
            found.update({r["id"]: r for r in rows})
            if old == len(found):
                raise ValueError("Repeated fill page")
            if len(rows) < 100:
                break
            params["page_token"] = rows[-1]["id"]
        return list(found.values())

    latest = lambda: get(route, direction="desc", page_size=1)[0]["id"]
    anchor = latest()
    positions = get("positions")
    cuts = [start, *pd.date_range(start.normalize() + pd.Timedelta(days=1), upper.normalize(), freq="D"), upper]
    with ThreadPoolExecutor(5) as pool:
        rows = {r["id"]: r for page in pool.map(fetch_day, zip(cuts, cuts[1:])) for r in page}
    if latest() != anchor or anchor not in rows:
        raise RuntimeError("Snapshot raced a fill; retry")
    corporate = [r for r in rows.values() if r["activity_type"] != "FILL"
                 and r.get("symbol") in SYMBOLS and float(r.get("qty") or 0)]
    if corporate:
        raise ValueError("Original inventory requires an adjustment for " +
                         str(sorted(set(r["activity_type"] for r in corporate))))
    recent = sorted((r for r in rows.values() if r["activity_type"] == "FILL" and r["symbol"] in SYMBOLS
                     and pd.Timestamp(r["transaction_time"]) >= start),
                    key=lambda r: (pd.Timestamp(r["transaction_time"]), r["id"]))
    initial = {s: next((float(p["qty"]) for p in positions if p["symbol"] == s), 0.) for s in SYMBOLS}
    fills = []
    for r in recent:
        if r["side"] not in ("buy", "sell", "sell_short", "buy_to_cover"):
            raise ValueError("Unknown fill side")
        qty = float(r["qty"]) * (1 if r["side"] in ("buy", "buy_to_cover") else -1)
        initial[r["symbol"]] -= qty
        if pd.Timestamp(r["transaction_time"]) < CUTOFF:
            fills.append([r["transaction_time"], r["symbol"], qty, float(r["price"])])
    sources = Sources(cred.key, cred.secret, CACHE)
    tape = fetch_bars(sources, list(SYMBOLS), CAL.session_open(warm), CUTOFF - STEP, "5Min", "sip")
    obj = dict(sessions=[str(s.date()) for s in sessions], initial=initial, fills=fills,
               bars=tape, sip_receipts=sources.logs)
    write(path, obj)
    return obj


def frames_from_paper(paper):
    frames = {}
    for symbol, rows in paper["bars"].items():
        tape = pd.DataFrame(rows).rename(columns=dict(o="open", h="high", l="low",
                                                     c="close", v="volume"))
        tape.index = pd.to_datetime(tape.t, utc=True).dt.tz_convert(NY)
        frames[symbol] = tape[COLS]
    return frames


def history():
    from research_allocation_dec1 import LEGACY, REFERENCE, allocate_fills, base_book, digest, inputs, read
    tapes, spies, _, windows, receipts = inputs()
    lo, hi, count, _ = windows["evaluation"]
    sessions = sorted(d for d in tapes if lo <= d <= hi)
    if len(sessions) != count or list(CAL.sessions_in_range(lo, hi).strftime("%Y-%m-%d")) != sessions:
        raise ValueError("The evaluation window must include every scheduled session")
    warm = str(CAL.previous_session(pd.Timestamp(lo)).date())
    if digest(LEGACY) != read(ROOT / "reports/strategy_completion_review/issuer_capped_replay.json")["private_daily_sha256"]:
        raise ValueError("Published comparison control changed")
    reference = {(r["date"], r["cost_bps_per_side"]): r["books"]["relative_strength_entries"]["net"]
                 for r in read(LEGACY)}
    rows = defaultdict(list)
    fills = defaultdict(list)
    for day in [warm, *sessions]:
        tape, ratios = tapes[day]
        opening = CAL.session_open(pd.Timestamp(day))
        if set(tape) != set(SYMBOLS):
            raise ValueError("Unexpected historical universe")
        for stock, series in tape.items():
            rows[stock].extend((opening + k * STEP, *v) for k, v in sorted(series.items()))
        if day == warm:
            continue
        for bps in (5, 15):
            parent = base_book("sentiment", tape, ratios, spies[day], (), equity=REFERENCE, bps=bps)
            original = allocate_fills(parent["events"], tape, spies[day], equity=REFERENCE, cost_bps=bps,
                                      entry_filter="qualified", symbol_limit=.70)
            fills[bps].extend((opening + f["slot"] * STEP, f["symbol"], f["signed_shares"], f["price"])
                              for f in original["fills"])
    frames = {s: pd.DataFrame(r, columns=["at", *COLS]).set_index("at").tz_convert(NY) for s, r in rows.items()}
    return sessions, frames, fills, reference, receipts


def qualifies(side, age, wick_bps, close_bps):
    return 1 <= age <= 6 and abs(wick_bps) <= 10 and side * close_bps >= 5


def prepare(frames, days, through=None):
    grid = []
    for d in days:
        op, cl = CAL.session_open(d), CAL.session_close(d)
        end = min(cl, through) if through is not None else cl
        grid.extend((at, d, at == cl - STEP) for at in pd.date_range(op, end - STEP, freq=STEP))
    all_at = [at for at, _, _ in grid]
    data = {}
    for s in SYMBOLS:
        features = support_resistance_features(frames[s])
        stock = frames[s].loc[all_at]
        if not np.isfinite(stock[COLS].to_numpy()).all() or not stock.index.is_unique:
            raise ValueError("Missing or duplicated in-session bar")
        fields = ["sr_upbreak_age_bars", "sr_last_upbreak_low_distance_bps", "sr_last_upbreak_close_distance_bps",
                  "sr_downbreak_age_bars", "sr_last_downbreak_high_distance_bps", "sr_last_downbreak_close_distance_bps"]
        data[s] = stock[["open", "close"]].join(features[fields]).to_numpy()
    prior_close_at = CAL.session_close(CAL.previous_session(pd.Timestamp(days[0]))) - STEP
    prior_close = {s: frames[s].at[prior_close_at, "close"] for s in SYMBOLS}
    return grid, data, prior_close


@dataclass
class Position:
    qty: float = 0.
    cash: float = 0.
    episode: int = 0

    def apply(self, qty, price, rate):
        post = self.qty + qty
        if np.sign(self.qty) != np.sign(post):
            self.episode += 1
        self.qty = post
        self.cash -= qty * price + abs(qty) * price * rate


def replay(prepared, fills, initial, bps):
    grid, data, prior_close = prepared
    rate = bps / 10_000
    indexed = defaultdict(list)
    for at, symbol, qty, price in fills:
        indexed[symbol].append((pd.Timestamp(at), qty, price))
    parent_marks = np.zeros(len(grid))
    overlay_marks = np.zeros(len(grid))
    entries = []
    fees = 0.
    for symbol in SYMBOLS:
        parent = Position(initial.get(symbol, 0.), -initial.get(symbol, 0.) * prior_close[symbol])
        overlay = Position()
        tape = sorted(indexed[symbol], key=lambda row: row[0])
        cursor = 0
        used = owned = queued_episode = None
        queued_qty = 0
        crossing = {}
        last_at = None

        def apply_before(bound):
            nonlocal cursor
            while cursor < len(tape) and tape[cursor][0] < bound:
                _, qty, price = tape[cursor]
                parent.apply(qty, price, rate)
                cursor += 1

        for k, (at, day, final) in enumerate(grid):
            opening, close, *signal = data[symbol][k]
            apply_before(at)
            if last_at is None or at != last_at + STEP:
                crossing = {}
                queued_qty = 0
            if overlay.qty and (parent.episode != owned or final):
                fees += abs(overlay.qty) * opening * rate
                overlay.apply(-overlay.qty, opening, rate)
            if queued_qty and not final and parent.episode == queued_episode:
                fees += abs(queued_qty) * opening * rate
                overlay.apply(queued_qty, opening, rate)
                owned = used = parent.episode
                entries.append(dict(date=day, symbol=symbol, at=at.isoformat(), shares=queued_qty))
            queued_qty = 0
            apply_before(at + STEP)
            side = int(np.sign(parent.qty))
            if side:
                age, wick, clear = signal[:3] if side > 0 else signal[3:]
                if age == 0:
                    crossing[side] = (at, parent.episode)
                if qualifies(side, age, wick, clear) and crossing.get(side) == (at - int(age) * STEP, parent.episode):
                    if parent.episode != used and not overlay.qty and not final:
                        queued_qty = side * floor(abs(parent.qty) / 4)
                        queued_episode = parent.episode
            parent_marks[k] += parent.cash + parent.qty * close
            overlay_marks[k] += overlay.cash + overlay.qty * close
            if k == len(grid) - 1 and overlay.qty:
                fee = abs(overlay.qty) * close * rate
                overlay_marks[k] -= fee
                fees += fee
            last_at = at
        if cursor != len(tape):
            raise ValueError("Unprocessed fill before cutoff")
    return parent_marks, overlay_marks, entries, fees


def drawdown(marks):
    curve = np.r_[0., marks]
    return float(np.max(np.maximum.accumulate(curve) - curve))


def summarize(prepared, result):
    grid = prepared[0]
    base, overlay, entries, fees = result
    candidate = base + overlay
    rows = []
    prev = [0., 0.]
    counts = defaultdict(int)
    for e in entries:
        counts[e["date"]] += 1
    for k, (_, day, _) in enumerate(grid):
        if k == len(grid)-1 or grid[k+1][1] != day:
            p, a = base[k] - prev[0], overlay[k] - prev[1]
            rows.append(dict(date=day, control=round(p, 6), overlay=round(a, 6),
                             candidate=round(p+a, 6), entries=counts[day]))
            prev = [base[k], overlay[k]]
    pick = lambda key: [d[key] for d in rows]
    total = dict(start=rows[0]["date"], end=rows[-1]["date"], sessions=len(rows),
                 control_pnl=round(base[-1], 2), candidate_pnl=round(candidate[-1], 2),
                 incremental_pnl=round(overlay[-1], 2), entries=len(entries),
                 triggered_days=len({e["date"] for e in entries}),
                 incremental_winning_days=int(sum(x > 1e-5 for x in pick("overlay"))),
                 incremental_losing_days=int(sum(x < -1e-5 for x in pick("overlay"))),
                 control_drawdown=round(drawdown(base), 2), candidate_drawdown=round(drawdown(candidate), 2),
                 incremental_drawdown=round(drawdown(overlay), 2), worst_control_day=round(min(pick("control")), 2),
                 worst_candidate_day=round(min(pick("candidate")), 2), worst_incremental_day=round(min(pick("overlay")), 2),
                 incremental_cost=round(fees, 2))
    return rows, total


def run():
    import gzip
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    public = dict(protocol_sha256=sha256(PROTOCOL.read_bytes()).hexdigest(),
                  cutoff=CUTOFF.isoformat(), costs_bps_each_side=[5, 15], results={})
    detail = {}
    for name in ("paper_fill_replay", "historical_replay"):
        if name == "paper_fill_replay":
            paper = paper_snapshot()
            sessions = paper["sessions"]
            if len(sessions) != 15:
                raise ValueError("Expected 15 XNYS sessions including Dec 1")
            fill_sets = {bps: paper["fills"] for bps in (5, 15)}
            prepared = prepare(frames_from_paper(paper), sessions, through=CUTOFF)
            initial = paper["initial"]
            public["paper_coverage"] = dict(
                fills=len(paper["fills"]), five_minute_marks=len(prepared[0]),
                first_session=sessions[0], final_session=sessions[-1], final_session_partial=True,
                last_bar_closed_at=CUTOFF.isoformat(),
            )
        else:
            sessions, frames, fill_sets, reference, receipts = history()
            prepared = prepare(frames, sessions)
            initial = {}
            public["historical_input_sha256"] = receipts
        detail[name] = {}
        public["results"][name] = {}
        for bps in (5, 15):
            result = replay(prepared, fill_sets[bps], initial, bps)
            daily, total = summarize(prepared, result)
            if name == "historical_replay" and any(not isclose(r["control"], reference[r["date"],bps],
                                                               abs_tol=1e-5) for r in daily):
                raise ValueError("Original historical control differs from published daily archive")
            detail[name][bps] = dict(summary=total, daily=daily, entries=result[2])
            if name == "paper_fill_replay":
                total = {k:v for k,v in total.items() if not any(w in k for w in ("control","candidate"))}
                total["change_in_portfolio_drawdown"] = round(drawdown(result[0] + result[1]) - drawdown(result[0]), 2)
            public["results"][name][bps] = total
            print(name, bps, json.dumps(total), flush=True)
    private = CACHE / "retest_daily.json.gz"
    private.write_bytes(gzip.compress(json.dumps(detail, allow_nan=False).encode(), mtime=0))
    public.update(private_result_sha256=sha256(private.read_bytes()).hexdigest(),
                  paper_input_sha256=sha256((CACHE / "paper_inputs.json").read_bytes()).hexdigest(),
                  historical_comparison="Published original 70/95 control, 78 sessions at both costs; each daily net reconciled.",
                  paper_comparison="Replay of actual paper fills with hypothetical equal parent and overlay friction. Full SIP regular sessions, half day Nov 27, partial Dec 1. Account cash movements and other tickers excluded. Not official equity.",
                  exposure_assumptions="Overlay assumes borrow and incremental buying power at next bar open. Could exceed baseline issuer/gross limits. Intrabar market path and real fill queue are not modelled.")
    write(OUT / "retest_addon_summary.json", public)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", action="store_true", help="Cache private read-only paper and SIP inputs")
    args = parser.parse_args()
    if args.collect:
        result = paper_snapshot()
        print("Frozen sessions and fills:", len(result["sessions"]), len(result["fills"]))
    else:
        run()
