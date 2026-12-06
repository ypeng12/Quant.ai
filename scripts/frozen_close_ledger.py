"""Seal one read-only, post-close replay per XNYS session under the frozen rule choice."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import fcntl
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.research.session_clock import session_bounds
from scheduled_610_capture import atomic_json, credential_pair

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
SUPPORT = Path.home() / "Library/Application Support/QuantAI/close-shadow"
NEWS = SUPPORT.parent / "financial-sentiment/archive"
LABEL = "com.quantai.close-shadow"
SYMBOLS = ("NVDA", "SNDK", "TSLA")
DELAY = timedelta(minutes=16)
TONE = "7e8f659c5180ac76d8b2ca835b4ddaeab8188f164daba906b5177950ad780dd8"
EVENT = "536548aef07631d83dca9d09231d807405df5806dd51c3efbf83fd7ab4519680"


def news_coverage(operations, day, closing):
    """Audit the minutes from the 04:00 ET start of collection up to the actual exchange close."""
    directory = operations / day.isoformat()
    minute = datetime.combine(day, datetime.min.time(), NY).replace(hour=4).astimezone(UTC)
    stop = closing.astimezone(UTC)
    sources = {k: dict(complete_minutes=0, failed_minutes=0, missing_minutes=0,
                       unverifiable_minutes=0, late_completions=0, gaps_utc=[])
               for k in ("alpaca", "issuer_rss")}
    hashes = sha256()
    result = dict(start_utc=minute.isoformat(), through_utc_exclusive=stop.isoformat(),
                  required_minutes=int((stop-minute).total_seconds() // 60), providers=sources)
    while minute < stop:
        end = minute + timedelta(minutes=1)
        path = directory / (minute.strftime("%H%M") + ".json")
        try:
            raw = path.read_bytes()
            hashes.update(path.name.encode() + sha256(raw).digest())
            record = json.loads(raw)
        except FileNotFoundError:
            record = None
        except (ValueError, OSError):
            record = {}
        for key, stats in sources.items():
            state = "missing" if record is None else "unverifiable"
            if isinstance(record, dict) and record.get("session") == day.isoformat():
                providers = record.get("providers")
                item = providers.get(key) if isinstance(providers, dict) else None
                item = item if isinstance(item, dict) else {}
                receipt = item.get("receipt", {})
                receipt = receipt if isinstance(receipt, dict) else {}
                if item.get("state") == "failed":
                    state = "failed"
                elif item.get("state") == "complete":
                    try:
                        started = datetime.fromisoformat(item["started_at"])
                        finished = datetime.fromisoformat(item["finished_at"])
                        valid_clock = minute <= started < end and started <= finished <= stop
                        valid_source = ((receipt.get("pagination_complete") is True
                                         and receipt.get("tone_pipeline") == TONE
                                         and receipt.get("event_pipeline") == EVENT)
                                        if key == "alpaca" else receipt.get("status") == "ok")
                        if valid_clock and valid_source:
                            state = "complete"
                            stats["late_completions"] += finished >= end
                    except (KeyError, ValueError, TypeError):
                        pass
            stats[state + "_minutes"] += 1
            if state != "complete":
                gaps = stats["gaps_utc"]
                if gaps and gaps[-1]["state"] == state and gaps[-1]["end"] == minute.isoformat():
                    gaps[-1]["end"] = end.isoformat()
                else:
                    gaps.append(dict(start=minute.isoformat(), end=end.isoformat(), state=state))
        minute = end
    for stats in sources.values():
        stats["state"] = ("unknown" if not directory.is_dir() else "complete"
                          if stats["complete_minutes"] == result["required_minutes"] else "incomplete")
    result["operations_sha256"] = hashes.hexdigest() if any(s["complete_minutes"] or s["failed_minutes"]
                                                             for s in sources.values()) else None
    return result


def classified_versions(archive, cutoff):
    """Read atomically published raw and classified records without acquiring the collectors' locks."""
    directory = archive / "catalyst_classifications" / EVENT
    if not (archive / "versions").is_dir():
        raise ValueError("Raw captured versions unavailable")
    if sha256((directory / "pipeline.json").read_bytes()).hexdigest() != EVENT:
        raise ValueError("Unknown event-classification pipeline")
    versions = []
    for file in sorted((archive / "versions").glob("*.json")):
        raw = file.read_bytes()
        packet = json.loads(raw)
        if datetime.fromisoformat(packet["actual_received_at"]) > cutoff:
            continue
        article = packet["article"]
        if packet["version_sha256"] != file.stem:
            raise ValueError("Unrecognized raw article version")
        sealed = directory / file.name
        if sealed.is_file():
            record = json.loads(sealed.read_bytes())
            if (record["raw_sha256"], record["version_sha256"], record["pipeline_sha256"]) != (
                sha256(raw).hexdigest(), file.stem, EVENT
            ):
                raise ValueError("Classified article source failed verification")
        else:
            # A received revision immediately retires its predecessor, even while scoring is pending.
            record = dict(id=str(article["id"]), version_sha256=file.stem,
                          actual_received_at=packet["actual_received_at"], created_at=article["created_at"],
                          updated_at=article["updated_at"], classified_at=None, assessments={},
                          headline_hash=sha256(article["headline"].encode()).hexdigest())
        versions.append(record)
    return versions


def verify_frozen_choice(config):
    manifest = config["source_sha256"]
    revision = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    if (revision != config["release"] or ROOT.name != revision or
            any(sha256((ROOT / name).read_bytes()).hexdigest() != expected for name, expected in manifest.items())):
        raise ValueError("Installed frozen source differs from the registered release")
    reports = ROOT / "reports/strategy_completion_review"
    selection = (reports / "strategy_selection.json").read_bytes()
    candidate = json.loads(selection)
    if (sha256(selection).hexdigest() != config["selection_sha256"]
            or sha256((reports / "selection_protocol.json").read_bytes()).hexdigest() != config["protocol_sha256"]
            or candidate["selected"] != config["selected_arm"] or candidate["assessed_at_utc"] != config["selected_at"]):
        raise ValueError("Frozen selection evidence differs from installation")


def snapshot(day, archive):
    import requests
    from app.research.catalyst_clock import session_catalysts
    from app.research.catalyst_reentry import run_catalyst_reentry_day
    from app.research.relative_strength_sizing import compare_issuer_capped_fills, range_budgeted_strength_entries
    from observe_opening_activity import five_minute_rows, opening_value
    from participation_history import historical_activity_medians, prior_full_sessions
    from participation_news import build_observed_participation_news

    opening, closing, terminal = session_bounds(day)
    receipts, history = [], {}
    prior = prior_full_sessions(day.isoformat())
    key, secret = credential_pair()
    with requests.Session() as client:
        client.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        for session in (*prior, day.isoformat()):
            start, end, last = session_bounds(date.fromisoformat(session))
            names = (*SYMBOLS, "SPY") if session == day.isoformat() else SYMBOLS
            tape = five_minute_rows(client, session, start, end - timedelta(minutes=5), receipts, names)
            if any(set(tape.get(s, {})) != set(range(last + 1)) for s in names):
                raise ValueError(f"Incomplete SIP OHLCV coverage for {session}")
            history[session] = tape
    current = history[day.isoformat()]
    medians, _ = historical_activity_medians(day, prior, [], fetch_missing=history.__getitem__)
    ratios = {s: opening_value(current[s]) / median(opening_value(history[d][s]) for d in prior)
              for s in SYMBOLS}
    coverage = news_coverage(archive.parent / "operations", day, closing)
    try:
        cards, receipt = build_observed_participation_news(archive / "scores" / TONE, day.isoformat(),
                                                           as_of_slot=terminal)
        if receipt.get("pipeline") != TONE:
            raise ValueError("Frozen tone pipeline unavailable")
        tone_ready = True
    except (KeyError, TypeError, ValueError, OSError) as exc:
        cards, receipt, tone_ready = {}, {"state": "unavailable", "reason": str(exc)}, False
    try:
        events = session_catalysts(classified_versions(archive, closing), day, terminal, terminal)
        event_status = dict(state="available", pipeline=EVENT)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        events, event_status = [], dict(state="unavailable", reason=str(exc))
    stocks, spy = {s: current[s] for s in SYMBOLS}, current["SPY"]
    results = {}
    for fee in (5, 15):
        options = dict(equity=50000, cost_bps=fee, as_of_slot=terminal, session_exit_slot=terminal)
        parent = run_catalyst_reentry_day(stocks, ratios, spy, events, **options)
        if parent["state"] != "complete" or parent["positions"] or parent["pending"]:
            raise ValueError("Incomplete parent session")
        books = compare_issuer_capped_fills(parent["events"], stocks, spy, activity_medians=medians,
                                            headline_evidence=cards, **options)
        books["range_budgeted_strength_entries"] = range_budgeted_strength_entries(
            parent["events"], stocks, spy, **options)
        results[str(fee)] = {}
        for arm, book in books.items():
            cashflow = sum(-f["signed_shares"] * f["price"] - f["cost"] for f in book["fills"])
            if book["positions"] or abs(cashflow - book["net_pnl"]) > 1e-6:
                raise ValueError(f"Unreconciled closing cash for {arm}")
            results[str(fee)][arm] = dict(net=book["net_pnl"], fees=book["cost"],
                                          fills=book["fills"], offers=book["offers"])
    signal_cards = {(o["symbol"], o["signal_slot"]) for o in results["5"]["activity_and_tone"]["offers"]}
    card_counts = Counter(cards.get(key, {}).get("state", "unknown_coverage") for key in signal_cards)
    text_observable = (tone_ready and event_status["state"] == "available"
                       and coverage["providers"]["alpaca"]["state"] == "complete")
    return dict(date=day.isoformat(), session_open=opening.isoformat(), session_close=closing.isoformat(),
                last_complete_slot=terminal, raw_sip_receipts=receipts, prior_full_sessions=list(prior),
                normalized_sip_ohlcv=history, price_coverage="complete", news_card_states=dict(card_counts),
                news_coverage=coverage, text_input_coverage_complete=text_observable,
                observed_tone_receipt=receipt, observed_event_pipeline=event_status, eligible_events=events,
                daily_reset_usd=50000, books_by_cost=results)


def observation_kind(day, clock, installed, selected_at, *, replay=False):
    opening, closing, _ = session_bounds(day)
    if replay:
        return "historical_replay"
    if clock.astimezone(NY).date() > day:
        return "late_catchup_replay"
    activation = max(installed, selected_at)
    if activation >= opening:
        return "freeze_during_session" if activation < closing else "historical_replay"
    return "prospective_frozen_postclose_replay"


def tick(support, now=None, *, replay=None, capture=snapshot):
    now = now or datetime.now(UTC)
    config = json.loads((support / "installation.json").read_bytes())
    installed = datetime.fromisoformat(config["installed_at"])
    selected = datetime.fromisoformat(config["selected_at"])
    today = now.astimezone(NY).date()
    first = replay or installed.astimezone(NY).date()
    last = replay or today
    if first > last:
        return
    # Idle polls need only the precomputed exchange calendar and file receipts.
    from scheduled_610_capture import calendar_window
    if not replay:
        calendar_window(support, today)
        cached = json.loads((support / "xnys_calendar.json").read_bytes())
        if cached["from"] <= first.isoformat() and not any(
            first.isoformat() <= d <= last.isoformat()
            and now >= datetime.fromisoformat(bounds[1]) - timedelta(hours=4) + DELAY
            and not (support / "sealed" / (d + ".json.gz")).exists()
            for d, bounds in cached["sessions"].items()
        ):
            return
    import exchange_calendars as xcals
    from capture_opening_sentiment import encoded, write_new
    cal = xcals.get_calendar("XNYS")
    with (support / "close.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        directory = support / ("replays" if replay else "sealed")
        directory.mkdir(mode=0o700, exist_ok=True)
        failure = None
        for stamp in reversed(cal.sessions_in_range(first.isoformat(), last.isoformat())):
            day = stamp.date()
            _, close, _ = session_bounds(day)
            target = directory / (day.isoformat() + ".json.gz")
            if now < close + DELAY or target.exists():
                continue
            status = (directory if replay else support) / ("status-" + day.isoformat() + ".json")
            try:
                previous = json.loads(status.read_bytes()) if status.exists() else {}
                if (not replay and previous.get("retry_after") and
                        now < datetime.fromisoformat(previous["retry_after"])):
                    continue
                if capture is snapshot:
                    verify_frozen_choice(config)
                result = capture(day, Path(config["archive"]))
                activated = datetime.fromisoformat(config.get("release_activated_at", config["installed_at"]))
                kind = observation_kind(day, now, activated, selected, replay=bool(replay))
                payload = dict(**result, state="complete", kind=kind, selected_arm=config["selected_arm"],
                               complete_prospective_610_session=(
                                   kind == "prospective_frozen_postclose_replay"
                                   and result.get("text_input_coverage_complete") is True),
                               selection_sha256=config["selection_sha256"], protocol_sha256=config["protocol_sha256"],
                               code_release=config["release"], sealed_at=datetime.now(UTC).isoformat())
                raw = gzip.compress(encoded(payload), mtime=0)
                write_new(target, raw)
                atomic_json(status, dict(state="complete", kind=kind, sha256=sha256(raw).hexdigest()))
            except Exception as exc:
                # The receipt remains unsealed. Reattempt periodically without blocking newer dates.
                atomic_json(status, dict(state="retry", day=day.isoformat(), reason=str(exc),
                                         attempted_at=now.isoformat(), retry_after=(now + timedelta(minutes=5)).isoformat()))
                failure = exc
                continue
            return
        if failure:
            raise failure


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--support", type=Path, default=SUPPORT)
    parser.add_argument("--replay", type=date.fromisoformat, help="Historical check, always outside prospective ledger")
    args = parser.parse_args()
    os.umask(0o077)
    tick(args.support, replay=args.replay)
    if args.replay is None:
        atomic_json(args.support / "last_successful_tick.json", dict(
            checked_at=datetime.now(UTC).isoformat(), worker=str(Path(__file__).resolve())))
