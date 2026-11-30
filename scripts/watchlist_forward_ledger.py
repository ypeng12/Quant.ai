"""One precommitted, same-feed trade per session from the scheduled watchlist."""

import fcntl
import json
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from math import floor, isfinite
from pathlib import Path

from app.research.opportunity_rotation import PANEL
from app.research.session_clock import FIVE_MINUTES, NY, session_bounds
from capture_opening_sentiment import encoded, write_new
from observe_opening_activity import ENDPOINT

MINUTE = timedelta(minutes=1)
CAPITAL = 50_000.0
ISSUER_CAP = 0.70
GROSS_CAP = 0.95
COSTS = (5, 15)


@lru_cache(maxsize=1)
def specification():
    root = Path(__file__).resolve().parents[1]
    files = [
        "scripts/watchlist_forward_ledger.py",
        "scripts/watchlist_news.py",
        "scripts/watchlist_fast_prices.py",
        "scripts/observe_issuer_watchlist.py",
        "scripts/capture_issuer_rss.py",
        "backend/app/research/issuer_watchlist.py",
        "backend/app/research/opportunity_rotation.py",
        "research/financial_sentiment_using_prices/opportunity_catalyst.py",
        "research/financial_sentiment_using_prices/intraday_catalyst.py",
        "research/financial_sentiment_using_prices/event_extraction.py",
    ]
    return {
        "version": 1,
        "capital_usd": CAPITAL,
        "cost_bps_per_side": COSTS,
        "issuer_cap": ISSUER_CAP,
        "gross_cap": GROSS_CAP,
        "max_daily_entries": 1,
        "selection": "First scheduled forward observation with an eligible candidate. Signed SIP, signed IEX, unsigned SIP, then unsigned IEX. Within each group rank the absolute measured excess return, then ticker.",
        "entry": "First regular-session minute open strictly after recording the intent, on the signal's own feed.",
        "exit": "Same-feed minute open five minutes before the XNYS scheduled close.",
        "sizing": "Cap whole-share request at the signal price and reduce on a gap if necessary. Reset to $50,000 each day.",
        "source_sha256": {
            name: sha256((root / name).read_bytes()).hexdigest() for name in files
        },
    }


def register(archive, now):
    spec = specification()
    digest = sha256(encoded(spec)).hexdigest()
    path = archive / "forward_ledger" / digest
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    registration = path / "registration.json"
    if not registration.exists():
        try:
            write_new(
                registration,
                encoded(
                    {"registered_at": now.isoformat(), "sha256": digest, "spec": spec}
                ),
            )
        except FileExistsError:
            pass
        for old in sorted(path.parent.glob("*/registration.json")):
            retired = old.parent / "retired.json"
            if old.parent != path and not retired.exists():
                try:
                    write_new(
                        retired,
                        encoded(
                            {
                                "status": "retired_from_new_entries",
                                "observed_at": now.isoformat(),
                                "active_policy": path.name,
                            }
                        ),
                    )
                except FileExistsError:
                    pass
    return path


def candidates(report):
    if (
        report.get("clock_schema_version") != 2
        or report.get("observation_mode") != "forward"
    ):
        return []
    rows = {r["symbol"]: r for r in report["rows"] if r["symbol"] in PANEL}
    offers = []
    fast = {
        r["symbol"]: r
        for r in report.get("iex_confirmed_event_watch", {}).get("candidates", [])
    }
    for symbol, row in rows.items():
        for feed in ("sip", "iex"):
            if feed == "sip":
                if symbol not in set(report["candidates"]) | set(
                    report["price_confirmed_event_watch"]
                ):
                    continue
                side, price, excess = row["direction"], row["price"], row["excess_30m"]
                end = datetime.fromisoformat(report["market_data_through"])
                if report["price_timeliness"] != "current":
                    continue
            else:
                if symbol not in fast:
                    continue
                choice = fast[symbol]
                side, excess = choice["direction"], choice["iex_relative_return"]
                end = datetime.fromisoformat(choice["iex_window_end"])
                price = report["iex_comparison"]["symbols"][symbol]["iex_latest_close"]
            sign = {"long": 1, "short": -1}.get(side)
            if (
                not sign
                or not isinstance(price, (int, float))
                or not isfinite(price)
                or price < 5
            ):
                continue
            valid = [
                v
                for v in row["news"]
                if v["direction"] in (sign, 0)
                and datetime.fromisoformat(v["classified_at"]) <= end - FIVE_MINUTES
            ]
            if not valid:
                continue
            fact = min(
                valid,
                key=lambda v: (
                    v["direction"] != sign,
                    v["classified_at"],
                    v["id"],
                    v["version"],
                ),
            )
            signed = fact["direction"] == sign
            priority = (0 if signed else 2) + (feed == "iex")
            offers.append(
                (
                    priority,
                    -abs(excess),
                    symbol,
                    {
                        "symbol": symbol,
                        "side": sign,
                        "feed": feed,
                        "signal_price": price,
                        "excess": excess,
                        "event_id": fact["id"],
                        "event_version": fact["version"],
                        "event_type": fact["event_type"],
                        "classification_at": fact["classified_at"],
                        "signed_news": signed,
                        "price_window_end": end.isoformat(),
                    },
                )
            )
    return [offer[-1] for offer in sorted(offers, key=lambda v: v[:3])]


def coverage_gaps(report, recorded_at):
    computed = datetime.fromisoformat(report.get("computed_at", report["decision_at"]))
    gaps = []
    if recorded_at - computed > MINUTE or recorded_at < computed:
        gaps.append("scan_delivery_over_one_minute_or_invalid")
    if report.get("capture", {}).get("state") != "complete":
        gaps.append("company_news_capture_missing")
    if report["state"] == "waiting_for_six_delayed_bars":
        return gaps
    if report["state"] != "observed" or not report["panel_complete"]:
        return [*gaps, "missing_completed_panel"]
    if (
        report.get("news_coverage", {}).get("nvidia_newsroom", {}).get("status")
        != "observed"
    ):
        gaps.append("issuer_feed_missing")
    sip_age = recorded_at - datetime.fromisoformat(report["market_data_through"])
    if not timedelta(0) <= sip_age <= 25 * MINUTE:
        gaps.append("consolidated_liquidity_missing_or_stale")
    fast = report.get("iex_comparison", {})
    if fast.get("state") != "observed":
        return [*gaps, "iex_data_unavailable"]
    flags = report.get("iex_confirmed_event_watch", {}).get(
        "conditions_missing_by_symbol", {}
    )
    missing = {
        "missing_or_stale_concurrent_iex_minutes",
        "consolidated_liquidity_missing_or_stale",
    }
    for symbol in ("NVDA", "SNDK", "TSLA"):
        stamp = fast.get("symbols", {}).get(symbol, {}).get("iex_relative_window_end")
        if (
            symbol not in flags
            or set(flags[symbol]) & missing
            or not stamp
            or not (
                timedelta(0)
                <= recorded_at - datetime.fromisoformat(stamp)
                <= 2 * MINUTE
            )
        ):
            gaps.append(f"incomplete_fast_inputs_{symbol}")
    return gaps


def scan_is_complete(root, scan):
    name = scan.get("observation_file")
    if not name or name != Path(name).name:
        return False
    path = root.parent.parent / "observations" / name
    if not path.is_file():
        return False
    blob = path.read_bytes()
    if sha256(blob).hexdigest() != scan["observation_sha256"]:
        return False
    report = json.loads(blob)
    return (
        scan["complete_inputs"]
        and report.get("forward_ledger_policy_sha256") == root.name
        and not coverage_gaps(report, datetime.fromisoformat(scan["recorded_at"]))
    )


def publish_intent(session, offers, report, source_sha, filename, at, closing, clock):
    intent = session / "intent.json"
    choice = session / "choice.json"
    expired = session / "choice_expired.json"
    if intent.exists() or expired.exists():
        return None
    if not choice.exists():
        if not offers:
            return None
        fixed = {
            **offers[0],
            "decision_at": report["decision_at"],
            "computed_at": report["computed_at"],
            "selection_started_at": at.isoformat(),
            "observation_sha256": source_sha,
            "observation_file": filename,
        }
        write_new(choice, encoded(fixed))
    # Recovery must acknowledge the durable choice now; it cannot backdate the bar.
    fixed = json.loads(choice.read_bytes())
    published = clock().astimezone(NY)
    entry = published.replace(second=0, microsecond=0) + MINUTE
    exit_at = closing - FIVE_MINUTES
    computed = datetime.fromisoformat(fixed["computed_at"])
    quote_age = published - datetime.fromisoformat(fixed["price_window_end"])
    max_age = FIVE_MINUTES if fixed["feed"] == "sip" else 2 * MINUTE
    if (
        published < at
        or not timedelta(0) <= published - computed <= MINUTE
        or not timedelta(0) <= quote_age <= max_age
        or entry >= exit_at
    ):
        write_new(
            expired,
            encoded(
                {
                    "acknowledged_at": published.isoformat(),
                    "reason": "selection_window_elapsed",
                }
            ),
        )
        return None
    winner = {
        **fixed,
        "intent_at": published.isoformat(),
        "entry_at": entry.isoformat(),
        "exit_at": exit_at.isoformat(),
        "choice_sha256": sha256(choice.read_bytes()).hexdigest(),
    }
    winner["signal_key"] = sha256(
        encoded(
            [
                winner[k]
                for k in (
                    "symbol",
                    "side",
                    "event_id",
                    "event_version",
                    "feed",
                    "price_window_end",
                )
            ]
        )
    ).hexdigest()
    write_new(intent, encoded(winner))
    return winner


def record_scan(root, report_path, now=None, *, publication_clock=None):
    live_clock = now is None
    now = datetime.now(NY) if live_clock else now
    blob = report_path.read_bytes()
    report = json.loads(blob)
    if (
        report.get("clock_schema_version") != 2
        or report.get("observation_mode") != "forward"
    ):
        raise ValueError("Only a contemporaneous scheduled forward run is accepted")
    if report.get("forward_ledger_policy_sha256") != root.name:
        raise ValueError("Forward observation uses another registered policy")
    requested = datetime.fromisoformat(report["input_cutoff"]).astimezone(NY)
    decision = datetime.fromisoformat(report["decision_at"]).astimezone(NY)
    computed = datetime.fromisoformat(
        report.get("computed_at", report["decision_at"])
    ).astimezone(NY)
    registered = datetime.fromisoformat(
        json.loads((root / "registration.json").read_bytes())["registered_at"]
    )
    if (
        not registered <= requested <= decision <= computed <= now
        or computed.date() != requested.date()
    ):
        raise ValueError("Invalid registration, input, decision or completion clock")
    opening, closing, _ = session_bounds(decision.date())
    slot = (requested - opening) // FIVE_MINUTES
    # Both watchlist routes reserve the final bar. The first possible scan has six completed bars.
    if slot < 6 or opening + slot * FIVE_MINUTES >= closing - 2 * FIVE_MINUTES:
        return
    session = root / requested.date().isoformat()
    session.mkdir(exist_ok=True, mode=0o700)
    with (session / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if live_clock:
            now = datetime.now(NY)
        target = session / f"scan-{slot:02d}.json"
        if (
            target.exists()
            or (session / "close.json").exists()
            or (root / "retired.json").exists()
        ):
            return
        observed = (
            report["state"] == "observed"
            and report.get("capture", {}).get("state") == "complete"
        )
        gaps = coverage_gaps(report, now)
        usable = not gaps
        ranked = candidates(report) if observed and now - computed <= MINUTE else []
        ranked = [
            c
            for c in ranked
            if timedelta(0)
            <= now - datetime.fromisoformat(c["price_window_end"])
            <= (FIVE_MINUTES if c["feed"] == "sip" else 2 * MINUTE)
        ]
        # If a source fails, still record the opportunity or abstention of the available route.
        at = now.astimezone(NY)
        clock = publication_clock or (
            (lambda: datetime.now(NY)) if live_clock else (lambda: now)
        )
        winner = publish_intent(
            session,
            ranked,
            report,
            sha256(blob).hexdigest(),
            report_path.name,
            at,
            closing,
            clock,
        )
        write_new(
            target,
            encoded(
                {
                    "slot": slot,
                    "complete_inputs": usable,
                    "coverage_gaps": gaps,
                    "state": report["state"],
                    "input_cutoff": report["input_cutoff"],
                    "computed_at": computed.isoformat(),
                    "recorded_at": at.isoformat(),
                    "observation_file": report_path.name,
                    "observation_sha256": sha256(blob).hexdigest(),
                    "candidates": len(ranked),
                    "new_intent": winner["signal_key"] if winner else None,
                }
            ),
        )


def value_intent(intent, prices):
    entry = prices.get(intent["entry_at"])
    exit_price = prices.get(intent["exit_at"])
    if entry is None or exit_price is None:
        return None
    if not all(
        isfinite(p) and p > 0 for p in (entry, exit_price, intent["signal_price"])
    ):
        raise ValueError("Execution prices must be positive and finite")
    result = {}
    for bps in COSTS:
        rate = bps / 10000
        cap = min(ISSUER_CAP, GROSS_CAP)
        budget = cap * CAPITAL / (1 + cap * rate)
        shares = min(floor(budget / intent["signal_price"]), floor(budget / entry))
        gross = intent["side"] * shares * (exit_price - entry)
        friction = shares * (entry + exit_price) * rate
        result[str(bps)] = {
            "signed_shares": shares * intent["side"],
            "entry_price": entry,
            "exit_price": exit_price,
            "entry_gross_fraction": shares * entry / (CAPITAL - rate * shares * entry),
            "gross_pnl": gross,
            "cost": friction,
            "net_pnl": gross - friction,
            "ending_equity": CAPITAL + gross - friction,
        }
    return result


def execution_opens(client, intent, directory):
    params = {
        "symbols": intent["symbol"],
        "timeframe": "1Min",
        "feed": intent["feed"],
        "adjustment": "raw",
        "start": intent["entry_at"],
        "end": intent["exit_at"],
        "asof": "-",
        "sort": "asc",
        "limit": 10000,
    }
    response = client.get(ENDPOINT, params=params, timeout=20)
    response.raise_for_status()
    received = datetime.now(UTC).isoformat()
    payload = response.json()
    if payload.get("next_page_token") or not isinstance(payload.get("bars"), dict):
        raise ValueError("Incomplete execution price response")
    wanted = {intent["entry_at"], intent["exit_at"]}
    prices = {}
    for b in payload["bars"].get(intent["symbol"], []):
        stamp = datetime.fromisoformat(b["t"]).astimezone(NY).isoformat()
        if stamp in wanted:
            if stamp in prices:
                raise ValueError("Conflicting execution bar")
            prices[stamp] = b["o"]
    digest = sha256(response.content).hexdigest()
    raw_path = directory / ("minute-bars-" + digest + ".json")
    if not raw_path.exists():
        write_new(raw_path, response.content)
    return prices, {
        "query": params,
        "http_received_at": received,
        "response_sha256": digest,
        "prices": prices,
    }


def close_day(root, day, now, client_factory):
    opening, closing, _ = session_bounds(day)
    if now < closing + timedelta(minutes=20):
        return None
    registered = datetime.fromisoformat(
        json.loads((root / "registration.json").read_bytes())["registered_at"]
    )
    if registered.date() > day or registered > closing:
        return None
    session = root / day.isoformat()
    session.mkdir(exist_ok=True, mode=0o700)
    with (session / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipt = session / "close.json"
        if receipt.is_file():
            return json.loads(receipt.read_bytes())
        expected = set(range(6, (closing - opening) // FIVE_MINUTES - 2))
        scans = [
            json.loads(p.read_bytes()) for p in sorted(session.glob("scan-*.json"))
        ]
        missing = sorted(expected - {s["slot"] for s in scans})
        invalid = [s["slot"] for s in scans if not scan_is_complete(root, s)]
        full = (
            registered <= opening
            and not missing
            and not invalid
            and not (session / "choice_expired.json").exists()
        )
        intent_path = session / "intent.json"
        intent = json.loads(intent_path.read_bytes()) if intent_path.exists() else None
        source = None
        if (session / "choice.json").exists() and not intent:
            full = False
        if intent and not intent.get("choice_sha256"):
            full = False
        if intent is None:
            state = "no_observed_signal" if scans else "no_scan_coverage"
            if scans and len(invalid) == len(scans):
                state = "no_complete_scan_coverage"
            if (session / "choice_expired.json").exists():
                state = "selection_expired_before_entry"
            values = (
                {
                    str(b): {
                        "net_pnl": 0.0,
                        "signed_shares": 0,
                        "cost": 0.0,
                        "gross_pnl": 0.0,
                        "ending_equity": CAPITAL,
                    }
                    for b in COSTS
                }
                if any(s["slot"] not in invalid for s in scans)
                and not (session / "choice_expired.json").exists()
                else None
            )
        else:
            with client_factory() as client:
                prices, source = execution_opens(client, intent, session)
            values = value_intent(intent, prices)
            state = "priced" if values else "missing_exact_execution_bar"
        result = {
            "session": day.isoformat(),
            "policy_sha256": root.name,
            "registered_at": registered.isoformat(),
            "settlement_code_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "choice_expired": (session / "choice_expired.json").exists(),
            "valuation_requested_at": now.isoformat(),
            "closed_receipt_at": datetime.now(UTC).isoformat(),
            "coverage": "full_session" if full else "partial_or_missing",
            "expected_scan_count": len(expected),
            "observed_scan_count": len(scans),
            "missing_slots": missing,
            "incomplete_input_slots": invalid,
            "state": state,
            "intent": intent,
            "execution_source": source,
            "observed_window_accounts": values,
            "full_session_net_pnl": {
                str(b): values[str(b)]["net_pnl"] if full and values else None
                for b in COSTS
            },
        }
        write_new(receipt, encoded(result))
        return result


def close_registered_policies(active, today, now, client_factory):
    """Value existing frozen intents across versions; never rerun selection or pool results."""
    import exchange_calendars as xcals

    definitions = json.loads(encoded(specification()))
    terms = {k: v for k, v in definitions.items() if k != "source_sha256"}
    calendar = xcals.get_calendar("XNYS")
    for registration in sorted(active.parent.glob("*/registration.json")):
        root = registration.parent
        record = json.loads(registration.read_bytes())
        if sha256(encoded(record["spec"])).hexdigest() != root.name:
            raise ValueError("Registered policy identity changed")
        active_since = (
            datetime.fromisoformat(record["registered_at"]).astimezone(NY).date()
        )
        last = (
            today
            if root == active
            else max(
                [
                    active_since,
                    *[
                        datetime.fromisoformat(p.name).date()
                        for p in root.glob("????-??-??")
                        if p.is_dir()
                    ],
                ]
            )
        )
        if last > today:
            continue
        if root != active and not (root / "retired.json").exists():
            write_new(
                root / "retired.json",
                encoded(
                    {
                        "status": "retired_from_new_entries",
                        "observed_at": now.isoformat(),
                        "active_policy": active.name,
                    }
                ),
            )
        if {k: v for k, v in record["spec"].items() if k != "source_sha256"} != terms:
            status = root / "settlement_unavailable.json"
            if not status.exists():
                write_new(
                    status,
                    encoded(
                        {
                            "state": "isolated_unsupported_settlement_terms",
                            "observed_at": now.isoformat(),
                        }
                    ),
                )
            continue
        for stamp in calendar.sessions_in_range(active_since, last):
            day = stamp.date()
            if not (root / day.isoformat() / "close.json").exists():
                try:
                    close_day(root, day, now, client_factory)
                except (OSError, KeyError, TypeError, ValueError) as exc:
                    from scheduled_610_capture import atomic_json

                    directory = root / day.isoformat()
                    directory.mkdir(exist_ok=True, mode=0o700)
                    atomic_json(
                        directory / "last_settlement_failure.json",
                        {
                            "attempt_at": now.isoformat(),
                            "error_type": type(exc).__name__,
                        },
                    )
