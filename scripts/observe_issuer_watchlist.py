"""Print the 24-issuer news and price research watchlist. Use --refresh-news --save for forward capture."""

import argparse
import fcntl
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.research.issuer_watchlist import rank_issuers
from app.research.opportunity_rotation import PANEL
from app.research.session_clock import FIVE_MINUTES, NY, session_bounds
from capture_opening_sentiment import encoded, write_new
from capture_opportunity_news import _local_credentials
from observe_opening_activity import five_minute_rows
from watchlist_news import ARCHIVE, capture_panel_news, panel_news_at


def observation_clocks(at, forward, ready):
    if forward and ready < at:
        raise ValueError("Source receipt clock precedes the requested observation")
    return {
        "clock_schema_version": 2,
        "observation_mode": "forward" if forward else "historical_replay",
        "input_cutoff": at.isoformat(),
        "inputs_ready_at": ready.isoformat(),
        "decision_at": ready.isoformat() if forward else None,
        "replay_as_of": None if forward else at.isoformat(),
    }


def observe(client, at, archive, *, compare_fast=False, forward=False):
    opening, closing, exit_slot = session_bounds(at.date())
    last = min((at - opening) // FIVE_MINUTES - 1, exit_slot)
    if last < 5:
        return {
            "state": "waiting_for_six_bars",
            **observation_clocks(at, forward, datetime.now(NY)),
            "candidates": [],
            "rows": [],
        }
    sources = []

    def fetch(slot):
        return five_minute_rows(
            client,
            at.date().isoformat(),
            opening,
            opening + slot * FIVE_MINUTES,
            sources,
            (*PANEL, "SPY"),
        )

    try:
        prices = fetch(last)
    except requests.HTTPError as exc:
        delayed = (
            datetime.now(UTC) - timedelta(minutes=16) - opening
        ) // FIVE_MINUTES - 1
        if (
            exc.response is None
            or exc.response.status_code != 403
            or delayed >= last
            or delayed < 0
        ):
            raise
        if delayed < 5:
            return {
                "state": "waiting_for_six_delayed_bars",
                **observation_clocks(at, forward, datetime.now(NY)),
                "candidates": [],
                "rows": [],
                "sources": sources,
            }
        last, prices = delayed, fetch(delayed)
    facts, coverage = panel_news_at(archive, at)
    from capture_issuer_rss import observed_facts

    issuer_archive = (
        Path.home()
        / "Library/Application Support/QuantAI/financial-sentiment/archive/issuer_rss"
    )
    if not issuer_archive.is_dir():
        issuer_archive = ROOT / ".local_backups/opening-sentiment-forward/issuer_rss"
    try:
        issuer_facts, rss_status = observed_facts(issuer_archive, at)
        facts["NVDA"].extend(issuer_facts)
    except (OSError, ValueError, sqlite3.Error) as exc:
        rss_status = {"status": "unavailable", "error_type": type(exc).__name__}
    coverage["nvidia_newsroom"] = rss_status
    fast = None
    if compare_fast:
        from watchlist_fast_prices import compare_fast_prices, fast_event_watch

        try:
            fast = compare_fast_prices(client, at, opening, closing, prices, last)
        except (
            requests.RequestException,
            OSError,
            KeyError,
            ValueError,
            TypeError,
        ) as exc:
            fast = {
                "state": "unavailable",
                "error_type": type(exc).__name__,
            }
    ready = datetime.now(NY)
    evaluated_at = ready if forward else at
    result = rank_issuers(
        prices, prices["SPY"], last, opening, closing, evaluated_at, facts, coverage
    )
    if fast is not None:
        if fast.get("state") == "observed":
            for row in fast["symbols"].values():
                stamp = row["iex_latest_minute_end"]
                row["iex_age_at_evaluation_seconds"] = (
                    (evaluated_at - datetime.fromisoformat(stamp)).total_seconds()
                    if stamp
                    else None
                )
        result["iex_comparison"] = fast
        result["iex_confirmed_event_watch"] = fast_event_watch(
            result, fast, evaluated_at, closing
        )
    result.update(observation_clocks(at, forward, ready))
    result["computed_at"] = datetime.now(NY).isoformat()
    return dict(
        state="observed" if result["panel_complete"] else "incomplete",
        price_feed="Alpaca raw SIP five-minute bars",
        market_data_age_seconds=(
            evaluated_at - opening - (last + 1) * FIVE_MINUTES
        ).total_seconds(),
        price_inputs={
            "first_slot": last - 5,
            "last_slot": last,
            "fields": ["open", "high", "low", "close", "volume"],
            "bars": {
                symbol: [tape.get(slot) for slot in range(last - 5, last + 1)]
                for symbol, tape in prices.items()
            },
        },
        sources=sources,
        **result,
    )


def write_daily_summary(archive, day, closing, now):
    destination = archive / "daily"
    destination.mkdir(exist_ok=True, parents=True, mode=0o700)
    target = destination / (day.isoformat() + ".json")
    with (destination / ".summary.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (
            target.exists()
            and datetime.fromisoformat(json.loads(target.read_bytes())["through"]) > now
        ):
            return
        _summarize_forward_observations(archive, target, day, closing, now)


def _summarize_forward_observations(archive, target, day, closing, now):
    from scheduled_610_capture import atomic_json

    rows = []
    for path in sorted(
        (archive / "observations").glob(day.strftime("%Y%m%d") + "*.json")
    ):
        observation = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(observation["decision_at"])
        if stamp.date() == day and stamp <= now:
            rows.append(observation)
    picks, price_events, fast_events = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(list),
    )
    reasons = Counter()
    legacy = [r for r in rows if r.get("clock_schema_version", 1) < 2]
    rows = [r for r in rows if r.get("clock_schema_version", 1) >= 2]
    for observation in rows:
        for selected in observation.get("iex_confirmed_event_watch", {}).get(
            "candidates", []
        ):
            fast_events[selected["symbol"]].append(
                {"at": observation["decision_at"], "direction": selected["direction"]}
            )
        for stock in observation["rows"]:
            if stock["eligible"]:
                picks[stock["symbol"]].append(
                    {"at": observation["decision_at"], "direction": stock["direction"]}
                )
            if stock.get("price_confirmed_event"):
                price_events[stock["symbol"]].append(
                    {"at": observation["decision_at"], "direction": stock["direction"]}
                )
            reasons.update(stock["reasons"])
    atomic_json(
        target,
        {
            "session": day.isoformat(),
            "through": now.isoformat(),
            "session_ended": now >= closing,
            "legacy_request_timed_snapshots": len(legacy),
            "delayed_scans": sum(r.get("price_timeliness") == "delayed" for r in rows),
            "observed_scans": sum(r.get("state") == "observed" for r in rows),
            "first_observation": rows[0]["decision_at"] if rows else None,
            "last_observation": rows[-1]["decision_at"] if rows else None,
            "candidate_observations": dict(picks),
            "price_confirmed_event_observations": dict(price_events),
            "iex_confirmed_event_observations": dict(fast_events),
            "excluded_stock_scan_counts": dict(reasons),
        },
    )


def default_archive():
    installed = (
        Path.home() / "Library/Application Support/QuantAI/issuer-watchlist/archive"
    )
    return installed if installed.is_dir() else ARCHIVE


def market_client(keychain):
    if keychain:
        from scheduled_610_capture import credential_pair

        key, secret = credential_pair()
    else:
        key, secret = _local_credentials()
    client = requests.Session()
    client.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    return client


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--at",
        type=datetime.fromisoformat,
        help="Timezone-aware decision instant (default: now)",
    )
    p.add_argument("--archive", type=Path, default=default_archive())
    p.add_argument(
        "--refresh-news",
        action="store_true",
        help="Capture and classify the current four-hour company-news window",
    )
    p.add_argument(
        "--save",
        action="store_true",
        help="Write a new private JSON observation in the archive",
    )
    p.add_argument(
        "--keychain",
        action="store_true",
        help="Use the installed read-only news collector's login keychain entry",
    )
    p.add_argument(
        "--compare-fast",
        action="store_true",
        help="Compare IEX minute prices for NVDA, SNDK, TSLA and SPY with the delayed SIP observation",
    )
    p.add_argument(
        "--forward-ledger",
        action="store_true",
        help="Record the first eligible live candidate and seal its simulated account after the close",
    )
    args = p.parse_args()
    if args.forward_ledger and (
        args.at or not (args.save and args.refresh_news and args.compare_fast)
    ):
        p.error(
            "--forward-ledger requires a live --save --refresh-news --compare-fast run"
        )
    now = datetime.now(UTC)
    if args.at and (args.at.tzinfo is None or args.at > now):
        p.error("Use a timezone-aware decision instant that has already occurred")
    captured = None
    # Cron may invoke during an exchange holiday. Use the exchange calendar before any data request.
    at = (args.at or now).astimezone(NY)
    try:
        opening, closing, _ = session_bounds(at.date())
    except ValueError:
        if args.at:
            raise
        return
    ledger = None
    if args.forward_ledger:
        from watchlist_forward_ledger import (
            close_registered_policies,
            record_scan,
            register,
        )

        ledger = register(args.archive, now)
    if not args.at and not opening - timedelta(minutes=15) <= at <= closing:
        if args.save and closing < at < closing + timedelta(minutes=10):
            write_daily_summary(args.archive, at.date(), closing, at)
        if ledger is not None and closing + timedelta(
            minutes=20
        ) <= at <= closing + timedelta(hours=2):
            close_registered_policies(
                ledger, at.date(), at, lambda: market_client(args.keychain)
            )
        return
    with market_client(args.keychain) as client:
        if args.refresh_news:
            try:
                captured = dict(
                    state="complete", **capture_panel_news(args.archive, client, now)
                )
            except (
                OSError,
                requests.RequestException,
                KeyError,
                TypeError,
                ValueError,
            ) as exc:
                captured = {"state": "failed", "error_type": type(exc).__name__}
            if args.at is None:
                at = datetime.now(UTC).astimezone(NY)
        report = observe(
            client,
            at,
            args.archive,
            compare_fast=args.compare_fast,
            forward=args.at is None,
        )
    if captured:
        report["capture"] = captured
    if args.save:
        directory = args.archive / ("replays" if args.at else "observations")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        filename = directory / (
            datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
        )
        if ledger is not None:
            report["forward_ledger_policy_sha256"] = ledger.name
        write_new(filename, encoded(report))
        if ledger is not None:
            record_scan(ledger, filename)
        if not args.at:
            write_daily_summary(args.archive, at.date(), closing, datetime.now(NY))
        print(filename)
    else:
        print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
