"""Evaluate the preregistered one-trade panic/recovery rule on the archived 416 SIP sessions."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from math import floor, isclose, isfinite
from statistics import median

from participation_news import _observed_timeline
from research_intraday_pnl_guard import digest, read, write
from research_issuer_capped_replay import EQUITY, PRIVATE, PUBLIC, WINDOWS, inputs
from research_opening_activity import slots
from research_opening_sentiment import market_open
from research_relative_strength_sizing import ROOT

SYMBOLS = ("NVDA", "SNDK", "TSLA")
COSTS = (5, 15)
FINAL_SLOT = 77
PROTOCOL = PUBLIC.with_name("panic_reclaim_protocol.json")
PROTOCOL_SHA = "e5ae292d946c67b9bb7751974e3b3041a567e04fa8a18999a9c6fe853bb1b5b4"
TONE = "7e8f659c5180ac76d8b2ca835b4ddaeab8188f164daba906b5177950ad780dd8"
NEWS = ROOT / ".local_backups/opening-sentiment-forward"
DAILY = PRIVATE.with_name("panic_reclaim_daily.json.gz")


def valid_bar(row):
    return bool(
        row
        and len(row) == 5
        and all(isfinite(v) for v in row)
        and 0 < row[2] <= min(row[0], row[3]) <= max(row[0], row[3]) <= row[1]
        and row[4] >= 0
    )


def signal(stocks, spy, *, session_exit_slot=FINAL_SLOT, as_of_slot=FINAL_SLOT):
    tapes = {**{s: stocks.get(s, {}) for s in SYMBOLS}, "SPY": spy}
    missing = {
        s: [i for i in range(as_of_slot + 1) if not valid_bar(t.get(i))]
        for s, t in tapes.items()
    }
    if any(missing.values()):
        return {
            "state": "incomplete_prices",
            "missing_slots": {s: v for s, v in missing.items() if v},
        }
    lows = {s: t[0][0] for s, t in tapes.items()}
    ever_panicked = set()
    for i in range(1, min(as_of_slot + 1, session_exit_slot)):
        for s, t in tapes.items():
            lows[s] = min(lows[s], t[i - 1][2])
        if lows["SPY"] > 0.99 * spy[0][0]:
            continue
        panic = [s for s in SYMBOLS if lows[s] <= 0.98 * stocks[s][0][0]]
        ever_panicked.update(panic)
        if (
            i < 5
            or i + 1 >= session_exit_slot
            or spy[i][3] <= max(spy[i - 1][1], spy[i - 2][1])
        ):
            continue
        spy_move = spy[i][3] / spy[i - 2][3] - 1
        candidates = []
        for s in panic:
            t = stocks[s]
            excess = t[i][3] / t[i - 2][3] - 1 - spy_move
            if excess > 0 and t[i][3] > max(t[i - 2][1], t[i - 1][1]):
                candidates.append((s, excess))
        if candidates:
            symbol, excess = min(candidates, key=lambda row: (-row[1], row[0]))
            t = stocks[symbol]
            return {
                "state": "signal",
                "symbol": symbol,
                "slot": i,
                "decision_close": t[i][3],
                "excess": excess,
                "gate_names": sorted(ever_panicked),
                "spy_prior_low_return": lows["SPY"] / spy[0][0] - 1,
                "stock_prior_low_return": lows[symbol] / t[0][0] - 1,
                "stop": min(t[i - 2][2], t[i - 1][2]),
            }
    return {"state": "no_signal", "gate_names": sorted(ever_panicked)}


def trade(tape, choice, cost, *, session_exit_slot=FINAL_SLOT, as_of_slot=FINAL_SLOT):
    fee = cost / 10000
    entry_slot = choice["slot"] + 1
    if entry_slot > as_of_slot:
        return {
            "net": 0.0,
            "fees": 0.0,
            "filled": False,
            "reason": "awaiting_next_open",
        }
    entry = tape[entry_slot][0]
    stop = choice["stop"]
    if entry <= stop:
        return {
            "net": 0.0,
            "fees": 0.0,
            "filled": False,
            "reason": "entry_gap_below_stop",
        }
    shares = floor(
        min(
            0.70 * EQUITY / choice["decision_close"],
            0.70 * EQUITY / (entry * (1 + fee)),
        )
    )
    if not shares:
        return {
            "net": 0.0,
            "fees": 0.0,
            "filled": False,
            "reason": "size_below_one_share",
        }
    exit_slot, reason = session_exit_slot, "scheduled_close"
    for i in range(entry_slot, min(as_of_slot + 1, session_exit_slot)):
        if i >= entry_slot + 1:
            pivot = tape[i - 1][2]
            if pivot < tape[i - 2][2] and pivot < tape[i][2]:
                stop = max(stop, pivot)
        if tape[i][3] < stop:
            exit_slot, reason = i + 1, "confirmed_stop"
            break
    if exit_slot > as_of_slot:
        mark = tape[as_of_slot][3]
        paid = shares * entry * fee
        return {
            "filled": True,
            "shares": shares,
            "entry": entry,
            "entry_slot": entry_slot,
            "mark": mark,
            "as_of_slot": as_of_slot,
            "final_stop": stop,
            "fees": paid,
            "net": shares * (mark - entry) - paid,
            "open_shares": shares,
            "reason": "stop_waiting_for_next_open"
            if reason == "confirmed_stop"
            else "open_mark",
        }
    exit_price = tape[exit_slot][0]
    fees = shares * (entry + exit_price) * fee
    net = shares * (exit_price - entry) - fees
    if shares * entry * (1 + fee) > EQUITY * 0.7 + 1e-8 or not isclose(
        net,
        shares * exit_price * (1 - fee) - shares * entry * (1 + fee),
        abs_tol=1e-6,
    ):
        raise ValueError("Position size or cash reconciliation failed")
    return {
        "filled": True,
        "shares": shares,
        "entry_slot": entry_slot,
        "exit_slot": exit_slot,
        "entry": entry,
        "exit": exit_price,
        "final_stop": stop,
        "reason": reason,
        "fees": fees,
        "net": net,
    }


def news_archive(first_day, last_day):
    timeline, _ = _observed_timeline(NEWS / "scores" / TONE)
    runs = defaultdict(list)
    earliest = None
    for path in sorted((NEWS / "runs").glob("*/complete.json")):
        result = read(path)
        if result["pipeline_sha256"] != TONE or not result["pagination_complete"]:
            continue
        finished = datetime.fromisoformat(result["completed_at"])
        earliest = min(earliest, finished) if earliest else finished
        day = finished.astimezone(market_open(last_day).tzinfo).date().isoformat()
        if not first_day <= day <= last_day:
            continue
        for page in range(1, result["pages"] + 1):
            prefix = f"page-{page:04d}"
            receipt = read(path.parent / (prefix + "-receipt.json"))
            if (
                receipt["http_status"] != 200
                or digest(path.parent / (prefix + ".json"))
                != receipt["response_sha256"]
            ):
                raise ValueError("News raw response receipt mismatch")
        runs[day].append(finished)
    return timeline, runs, earliest


def full_spy_tapes(days, receipts):
    # The original participation model needed only open/close and its recent
    # SPY tape synthesizes the high/low from those values. This study tests
    # actual lows and breakouts, so require raw SIP OHLCV for every session.
    previous = (
        ROOT
        / ".local_backups/quant-catalyst-intraday-20261120/older_price_check/spy.json.gz"
    )
    later = (
        ROOT
        / ".local_backups/quant-opportunity-20261120/universe/fetch/spy_later.json.gz"
    )
    expected = {
        previous: receipts["older_spy"],
        later: read(later.with_name("spy_later_receipt.json"))["sha256"],
    }
    spy = {}
    for path, expected_hash in expected.items():
        if digest(path) != expected_hash:
            raise ValueError("Full SPY source no longer matches receipt")
        for day, bars in read(path).items():
            if day in spy:
                raise ValueError("Duplicate SPY source day")
            spy[day] = slots(bars, day)
    if any(
        day not in spy or not any(row[4] > 0 for row in spy[day].values())
        for day in days
    ):
        raise ValueError("Missing genuine SPY OHLCV session")
    return spy, {str(p.relative_to(ROOT)): h for p, h in expected.items()}


def strict_news(day, choice, timeline, runs):
    completed = runs.get(day, [])
    if choice["state"] != "signal":
        return {
            "state": "no_price_signal" if completed else "unknown_coverage",
            "same_day_polls": len(completed),
        }
    cutoff = market_open(day) + timedelta(minutes=5 * (choice["slot"] + 1))
    prior_polls = sum(t <= cutoff for t in completed)
    if not prior_polls:
        return {
            "state": "unknown_coverage",
            "same_day_polls": len(completed),
            "polls_before_signal": 0,
        }
    negatives = [
        v.version
        for v in timeline.by_symbol.get(choice["symbol"], ())
        if cutoff - timedelta(hours=4) <= v.published <= v.received <= cutoff
        and v.published.astimezone(cutoff.tzinfo).date() == cutoff.date()
        and v.scored
        and v.scored <= cutoff
        and v.sign < 0
        and (v.retired is None or cutoff < v.retired)
    ]
    return {
        "state": "observed_negative" if negatives else "no_negative_in_observed_polls",
        "same_day_polls": len(completed),
        "polls_before_signal": prior_polls,
        "negative_versions": negatives,
    }


def statistics(rows, key, cost):
    covered = [r for r in rows if r["signal"]["state"] != "incomplete_prices"]
    values = [r[key][str(cost)]["net"] for r in covered]
    if not values:
        return {"calendar_days": len(rows), "covered_days": 0}
    equity = peak = EQUITY
    drawdown = 0.0
    for pnl in values:
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return {
        "calendar_days": len(rows),
        "covered_days": len(values),
        "trading_days": sum(r[key][str(cost)]["filled"] for r in covered),
        "wins": sum(x > 1e-7 for x in values),
        "losses": sum(x < -1e-7 for x in values),
        "flat": sum(abs(x) <= 1e-7 for x in values),
        "total": round(sum(values), 2),
        "mean": round(sum(values) / len(values), 2),
        "median": round(median(values), 2),
        "best": round(max(values), 2),
        "worst": round(min(values), 2),
        "close_drawdown": round(drawdown, 2),
        "gain_days": {
            str(t): sum(x >= t for x in values) for t in (550, 2000, 3000, 10000)
        },
        "loss_2k": sum(x <= -2000 for x in values),
        "fees": round(sum(r[key][str(cost)]["fees"] for r in covered), 2),
    }


def run():
    if digest(PROTOCOL) != PROTOCOL_SHA:
        raise ValueError("Preregistered rule differs")
    tapes, _, _, windows, receipt = inputs()
    base = read(PRIVATE)
    index = {(r["date"], r["cost_bps_per_side"]): r for r in base}
    days = [
        d
        for window in WINDOWS
        for d in sorted(tapes)
        if windows[window][0] <= d <= windows[window][1]
    ]
    if (
        len(days) != 416
        or days != sorted(set(days))
        or len(index) != 832
        or set(index) != {(d, c) for d in days for c in COSTS}
    ):
        raise ValueError("Common-session dates do not match the frozen comparison")
    spies, spy_receipt = full_spy_tapes(days, receipt)
    timeline, polls, first_obs = news_archive(days[0], days[-1])
    rows = []
    for day in days:
        stocks, _ = tapes[day]
        choice = signal(stocks, spies[day])
        outcome = {}
        control = {}
        for cost in COSTS:
            book = index[day, cost]["books"]["base"]
            control[str(cost)] = {
                "net": book["net"],
                "fees": book["fees"],
                "filled": bool(book["fills"]),
            }
            if choice["state"] == "signal":
                outcome[str(cost)] = trade(stocks[choice["symbol"]], choice, cost)
            elif choice["state"] == "no_signal":
                outcome[str(cost)] = {"net": 0.0, "fees": 0.0, "filled": False}
        rows.append(
            {
                "date": day,
                "signal": choice,
                "news": strict_news(day, choice, timeline, polls),
                "panic": outcome,
                "base": control,
            }
        )
    write(DAILY, rows)
    DAILY.chmod(0o600)
    groups = {}
    for name, sub in [
        ("all", rows),
        ("training", rows[:338]),
        ("evaluation", rows[338:]),
    ]:
        groups[name] = {
            "first": sub[0]["date"],
            "last": sub[-1]["date"],
            "systemic_panic_days": sum(
                bool(r["signal"].get("gate_names")) for r in sub
            ),
            "signal_states": dict(Counter(r["signal"]["state"] for r in sub)),
            "strict_news_signal_states": dict(
                Counter(
                    r["news"]["state"] for r in sub if r["signal"]["state"] == "signal"
                )
            ),
            "news_days_with_a_same_day_capture": sum(
                bool(r["news"]["same_day_polls"]) for r in sub
            ),
            "comparison": {
                str(bps): {arm: statistics(sub, arm, bps) for arm in ("base", "panic")}
                for bps in COSTS
            },
        }
    write(
        PUBLIC.with_name("panic_reclaim_replay.json"),
        {
            "protocol_sha256": PROTOCOL_SHA,
            "rule": "long_panic_reclaim",
            "source_receipts": receipt,
            "full_spy_ohlcv_sha256": spy_receipt,
            "frozen_baseline_sha256": digest(PRIVATE),
            "daily_sha256": digest(DAILY),
            "first_archived_complete_pinned_news_capture": first_obs.isoformat()
            if first_obs
            else None,
            "news_scope": "Pinned 610 issuer and actual receipt/scoring only. Query-coverage gaps remain unknown.",
            "cash_baseline_daily_usd": 0,
            "splits": groups,
        },
    )
    print(json.dumps(groups, indent=2))


def dated_prices(day, opening, as_of, private):
    """Prefer an already sealed consolidated tape, then the verified archives, then a data-only GET."""
    import gzip
    from hashlib import sha256

    import requests
    from capture_opening_sentiment import encoded, write_new
    from observe_opening_activity import ENDPOINT
    from scheduled_610_capture import credential_pair

    sealed = private / "close_shadow/sealed" / (day + ".json.gz")
    if sealed.exists():
        doc = read(sealed)
        if doc.get("state") == "complete" and day in doc.get(
            "normalized_sip_ohlcv", {}
        ):
            normalized = doc["normalized_sip_ohlcv"][day]
            return {
                s: {int(k): v for k, v in normalized[s].items() if int(k) <= as_of}
                for s in (*SYMBOLS, "SPY")
            }, {"source": "sealed_close_ledger", "sha256": digest(sealed)}
    if day == "2026-11-20":
        path = (
            ROOT
            / ".local_backups/quant-opportunity-20261120/universe/fetch/sessions"
            / (day + ".json.gz")
        )
        doc = read(path)
        if (doc["day"], doc["feed"], doc["adjustment"]) != (day, "sip", "raw"):
            raise ValueError("Wrong November consolidated source")
        return {s: slots(doc["bars"][s], day) for s in (*SYMBOLS, "SPY")}, {
            "source": "archived_raw_sip_session",
            "sha256": digest(path),
            "receipt": doc["receipt"],
        }
    vendor = {}
    if day == "2026-11-27":
        checks = read(private / "early_close_20261127_sip_receipt.json")
        for rec in checks.values():
            blob = gzip.decompress((private / rec["file"]).read_bytes())
            if sha256(blob).hexdigest() != rec["response_sha256"]:
                raise ValueError("Early-close source digest mismatch")
            vendor.update(json.loads(blob)["bars"])
        receipt = {
            "source": "archived_early_close_sip",
            "raw_sha256": [r["response_sha256"] for r in checks.values()],
        }
    else:
        folder = private / "panic_reclaim_sip"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"{day}_through_{as_of:02d}.json.gz"
        if not path.exists():
            key, secret = credential_pair()
            query = {
                "symbols": ",".join((*SYMBOLS, "SPY")),
                "timeframe": "5Min",
                "feed": "sip",
                "adjustment": "raw",
                "asof": "-",
                "sort": "asc",
                "limit": 10000,
                "start": opening.isoformat(),
                "end": (opening + timedelta(minutes=5 * as_of)).isoformat(),
            }
            with requests.get(
                ENDPOINT,
                params=query,
                headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
                allow_redirects=False,
                timeout=30,
            ) as response:
                if response.status_code != 200:
                    raise ValueError(
                        f"Historical SIP data request returned {response.status_code}"
                    )
                raw = response.content
                obtained = datetime.now(UTC).isoformat()
            receipt = {
                "source": "direct_readonly_sip",
                "raw_sha256": sha256(raw).hexdigest(),
                "received_at": obtained,
                "query": query,
            }
            try:
                write_new(
                    path,
                    gzip.compress(
                        encoded({"raw_utf8": raw.decode(), "receipt": receipt}), mtime=0
                    ),
                )
            except FileExistsError:
                pass
        doc = read(path)
        raw = doc["raw_utf8"].encode()
        receipt = doc["receipt"]
        if sha256(raw).hexdigest() != receipt["raw_sha256"]:
            raise ValueError("Archived SIP response changed")
        payload = json.loads(raw)
        if payload.get("next_page_token"):
            raise ValueError("Incomplete consolidated SIP page")
        vendor = payload["bars"]
    return {
        s: slots(
            [[r[k] for k in ("t", "o", "h", "l", "c", "v")] for r in vendor.get(s, [])],
            day,
        )
        for s in (*SYMBOLS, "SPY")
    }, receipt


def november(cutoff):
    import fcntl

    from app.research.session_clock import session_bounds
    from requests import RequestException
    from scheduled_610_capture import atomic_json

    if cutoff.tzinfo is None or cutoff > datetime.now(UTC):
        raise ValueError("Dated cutoff must be aware and already reached")
    dates = [
        "2026-11-20",
        "2026-11-23",
        "2026-11-24",
        "2026-11-25",
        "2026-11-27",
        "2026-11-30",
    ]
    timeline, polls, _ = news_archive(dates[0], dates[-1])
    rows, previous = [], None
    for day in dates:
        op, cl, end = session_bounds(date.fromisoformat(day))
        # The account has a delayed SIP entitlement: never request a bar until it has closed and aged.
        observed_end = min(cl, cutoff - timedelta(minutes=16))
        as_of = min(end, int((observed_end - op) // timedelta(minutes=5)) - 1)
        if as_of < 0:
            rows.append({"date": day, "state": "before_available_SIP", "panic": None})
            previous = None
            continue
        through = op + timedelta(minutes=5 * (as_of + 1))
        try:
            tapes, proof = dated_prices(day, op, as_of, PRIVATE.parent)
        except (OSError, RequestException, KeyError, TypeError, ValueError) as exc:
            rows.append(
                {
                    "date": day,
                    "state": "unavailable_prices",
                    "panic": None,
                    "requested_through": through.isoformat(),
                    "error_type": type(exc).__name__,
                }
            )
            previous = None
            continue
        choice = signal(tapes, tapes["SPY"], session_exit_slot=end, as_of_slot=as_of)
        news = strict_news(day, choice, timeline, polls)
        pnl = {}
        if choice["state"] != "incomplete_prices":
            for cost in COSTS:
                pnl[str(cost)] = (
                    trade(
                        tapes[choice["symbol"]],
                        choice,
                        cost,
                        session_exit_slot=end,
                        as_of_slot=as_of,
                    )
                    if choice["state"] == "signal"
                    else {"filled": False, "net": 0.0, "fees": 0.0}
                )
        if not pnl:
            state = "incomplete_prices"
        else:
            state = "complete" if as_of == end else "partial_mark"
        nvda_gap = (
            tapes["NVDA"][0][0] / previous - 1
            if previous and 0 in tapes["NVDA"]
            else None
        )
        available_polls = sum(t <= through for t in polls.get(day, []))
        rows.append(
            {
                "date": day,
                "state": state,
                "effective_cutoff": through.isoformat(),
                "requested_as_of": cutoff.isoformat(),
                "evaluated_at": datetime.now(UTC).isoformat(),
                "session_close": cl.isoformat(),
                "price_source": proof,
                "signal": choice,
                "news": news,
                "same_day_polls_by_market_cutoff": available_polls,
                "panic": pnl or None,
                "nvda_open_gap_vs_previous_close": nvda_gap,
            }
        )
        previous = (
            tapes["NVDA"][end][3] if as_of == end and end in tapes["NVDA"] else None
        )
    destination = PRIVATE.with_name("panic_reclaim_november.json")
    # An earlier as-of or failed retry cannot erase a later successful mark.
    with destination.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = (
            {r["date"]: r for r in read(destination)["rows"]}
            if destination.exists()
            else {}
        )
        for i, row in enumerate(rows):
            old = prior.get(row["date"])
            if (
                old
                and old.get("panic") is not None
                and (
                    row.get("panic") is None
                    or old["effective_cutoff"] > row["effective_cutoff"]
                )
            ):
                rows[i] = old
        atomic_json(destination, {"protocol_sha256": digest(PROTOCOL), "rows": rows})
    print(
        json.dumps(
            [
                {
                    "date": r["date"],
                    "state": r["state"],
                    "through": r.get("effective_cutoff"),
                    "choice": r.get("signal"),
                    "pnl": r["panic"],
                    "news": r.get("news"),
                    "nvda_gap": r.get("nvda_open_gap_vs_previous_close"),
                }
                for r in rows
            ]
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--november",
        action="store_true",
        help="Evaluate six separate post-study November sessions",
    )
    parser.add_argument(
        "--cutoff",
        type=datetime.fromisoformat,
        help="Latest real time for the dated SIP observation",
    )
    args = parser.parse_args()
    if digest(PROTOCOL) != PROTOCOL_SHA:
        raise ValueError("Preregistered rule differs")
    if args.november:
        november(args.cutoff or datetime.now(UTC))
    else:
        run()
