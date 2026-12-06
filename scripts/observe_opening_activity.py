"""Evaluate the current opening strategy and its fixed-size comparator on completed SIP bars.

Example: python scripts/observe_opening_activity.py --date 2026-11-20 --as-of 14:35
The date and cutoff are New York time. The last bar included must have fully closed.
"""

import argparse
from datetime import date, datetime, time, timedelta, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median
import sys

from dotenv import dotenv_values
import exchange_calendars as xcals
import requests

import research_opening_activity as rule
from research_session_coordinator import CHECKPOINT, select_market_breadth_candidate

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.broker.credentials import resolve_trading_credentials  # noqa: E402
from app.research.opening_press import DEFAULT_EXIT_MODE, run_opening_press_day  # noqa: E402
from app.research.session_clock import scheduled_exit_reason, session_bounds  # noqa: E402
from app.research.universe import LIQUID_US_IEX_30  # noqa: E402

SOURCE = ROOT / ".local_backups/quant-active-system-20261120/stocks_in_play"
DEFAULT_NEWS_ARCHIVE = ROOT / ".local_backups/opening-sentiment-forward"
SYMBOLS = tuple(sorted(set(LIQUID_US_IEX_30) - set("SPY QQQ IWM XLK SOXX XLF".split())))
ENDPOINT = "https://data.alpaca.markets/v2/stocks/bars"
FIVE = timedelta(minutes=5)


def digest(body):
    return hashlib.sha256(body).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def five_minute_rows(client, day, opening, last_start, receipts, symbols=SYMBOLS):
    params = dict(
        symbols=",".join(symbols),
        timeframe="5Min",
        adjustment="raw",
        feed="sip",
        asof="-",
        start=opening.isoformat(),
        end=last_start.isoformat(),
        sort="asc",
        limit=10000,
    )
    response = client.get(ENDPOINT, params=params, timeout=25)
    receipts.append(
        dict(
            source=ENDPOINT,
            day=day,
            http_status=response.status_code,
            requested_start=params["start"],
            requested_end=params["end"],
            feed="sip",
            requested_symbols=list(symbols),
            received_at=timestamp(),
            response_sha256=digest(response.content),
        )
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("next_page_token"):
        raise ValueError("Incomplete market data page for " + day)
    rows = {
        s: [[b[k] for k in ("t", "o", "h", "l", "c", "v")] for b in values]
        for s, values in payload["bars"].items()
    }
    return {s: rule.slots(rows.get(s, []), day) for s in symbols}


def previous_openings(client, source, dates, receipts):
    totals = {s: [] for s in SYMBOLS}
    for day in dates:
        path = source / "sessions" / (day + ".json.gz")
        if path.exists():
            blob = path.read_bytes()
            record = json.loads(gzip.decompress(blob))
            if (record["day"], record["feed"], record["adjustment"]) != (
                day,
                "sip",
                "raw",
            ):
                raise ValueError("Archive metadata mismatch for " + day)
            receipts.append(
                dict(
                    source="local_session_archive",
                    day=day,
                    archive_sha256=digest(blob),
                    original_response_sha256=record["response_sha256"],
                    received_at=record["receipt"],
                )
            )
            bars = {s: rule.slots(record["bars"].get(s, []), day) for s in SYMBOLS}
        else:
            opening = datetime.combine(date.fromisoformat(day), time(9, 30), rule.NY)
            bars = five_minute_rows(client, day, opening, opening + 2 * FIVE, receipts)
        for s in SYMBOLS:
            totals[s].append(opening_value(bars[s]))
    return totals


def opening_value(bars):
    if all(i in bars for i in (0, 1, 2)):
        return sum(bars[i][3] * bars[i][4] for i in (0, 1, 2))
    return None


def press_observation(
    bars, ratios, original, terminal, at, equity, bps, mode, exit_mode, *, session_exit_slot=77
):
    """Run the strategy at the same cutoff, opening equity and prices as its control."""
    if original["state"] != "observed":
        return {"state": "unavailable", "reason": "Incomplete opening or intraday data"}
    selected = original["selected"]
    if any(i not in bars[s] for s in selected for i in range(terminal + 1)):
        return {"state": "unavailable", "reason": "Missing selected stock bars"}
    account = run_opening_press_day(
        {s: bars[s] for s in rule.COMMON},
        {s: ratios[s] for s in rule.COMMON},
        equity=equity,
        cost_bps=bps,
        as_of_slot=terminal,
        session_exit_slot=session_exit_slot,
        press_mode=mode,
        exit_mode=exit_mode,
    )
    if account["net_pnl"] is None:
        return account
    return {
        "mode": mode,
        "exit_mode": exit_mode,
        "mark_at": at(terminal + 1),
        "fixed_size_net_pnl": original["net_pnl"],
        "incremental_net_pnl": account["net_pnl"] - original["net_pnl"],
        **account,
    }


def selected_observation(symbol, ratio, bars, terminal, at, equity, bps, *, session_exit_slot=77):
    lower = min(bars[i][2] for i in range(3))
    upper = max(bars[i][1] for i in range(3))
    delta = bars[2][3] - bars[0][0]
    row = dict(
        symbol=symbol,
        magnitude_ratio=ratio,
        opening_direction="long" if delta > 0 else "short" if delta < 0 else "flat",
        trigger_level=upper if delta > 0 else lower if delta < 0 else None,
        midpoint=(upper + lower) / 2,
        realized_net=None,
        unrealized_net=None,
        position=None,
    )
    missing = [at(i) for i in range(terminal + 1) if i not in bars]
    if missing:
        return {**row, "state": "unavailable", "missing_bar_starts": missing}
    result = rule.opportunity(
        symbol, ratio, bars, terminal_slot=terminal, mark_partial=True, session_exit_slot=session_exit_slot
    )

    def bar_event(slot, price):
        return dict(at=at(slot), price=price)

    row.update(
        position=0,
        realized_net=0.0,
        unrealized_net=0.0,
        last_completed_close=bars[terminal][3],
        signal=None,
        entry=None,
        exit=None,
        pending_action=result.pending_action or None,
    )
    if not result.side:
        return {
            **row,
            "state": "waiting_for_breakout" if terminal < 23 else "entry_window_closed",
        }
    shares = math.floor(0.45 * equity / result.signal_close) * result.side
    if result.pending_action == "entry":
        return {
            **row,
            "state": "entry_pending",
            "signal": bar_event(terminal + 1, result.signal_close),
            "intended_shares": shares,
        }
    row["signal"] = bar_event(result.entry_slot, result.signal_close)
    if not shares:
        return {**row, "state": "size_below_one_share"}
    row["entry"] = dict(
        **bar_event(result.entry_slot, result.entry), signed_shares=shares
    )
    entry_fee = abs(shares) * result.entry * bps / 10000
    if result.open_at_cutoff:
        # Opening friction is booked at entry; MTM excludes hypothetical exit friction.
        row.update(
            position=shares,
            realized_net=-entry_fee,
            unrealized_net=shares * (result.exit - result.entry),
            state="exit_pending" if result.pending_action == "exit" else "holding",
            mark=bar_event(terminal + 1, result.exit),
        )
        if result.pending_action == "exit":
            row["exit_signal"] = bar_event(terminal + 1, bars[terminal][3])
    else:
        row.update(
            state="exited",
            exit=bar_event(result.exit_slot, result.exit),
            realized_net=shares * (result.exit - result.entry)
            - entry_fee
            - abs(shares) * result.exit * bps / 10000,
            exit_reason=scheduled_exit_reason(session_exit_slot) if result.exit_slot == session_exit_slot else "midpoint",
        )
        if result.exit_slot < session_exit_slot:
            row["exit_signal"] = bar_event(
                result.exit_slot, bars[result.exit_slot - 1][3]
            )
    return row


def universe_observation(symbols, ratios, unknown, bars, terminal, at, equity, bps, *, session_exit_slot=77):
    unresolved = sorted(set(symbols).intersection(unknown))
    ranked = sorted(
        ((s, ratios[s]) for s in symbols if s in ratios and ratios[s] >= 1),
        key=lambda x: (-x[1], x[0]),
    )
    result = dict(
        state="unavailable" if unresolved else "observed",
        ranking_at=at(3),
        missing_opening_inputs={s: unknown[s] for s in unresolved},
        eligible_rank=ranked,
        ratios={s: ratios[s] for s in sorted(symbols) if s in ratios},
        selected=None,
        observations=None,
        net_pnl=None,
        realized_net=None,
        unrealized_net=None,
    )
    if unresolved:
        return result
    result["selected"] = [s for s, _ in ranked[:2]]
    rows = [
        selected_observation(s, ratio, bars[s], terminal, at, equity, bps, session_exit_slot=session_exit_slot)
        for s, ratio in ranked[:2]
    ]
    result["observations"] = rows
    if any(r["state"] == "unavailable" for r in rows):
        result["state"] = "unavailable"
        return result
    result["realized_net"] = sum(r["realized_net"] for r in rows)
    result["unrealized_net"] = sum(r["unrealized_net"] for r in rows)
    result["net_pnl"] = result["realized_net"] + result["unrealized_net"]
    return result


def checkpoint_observations(bars, terminal, at, ratios, unknown, equity, bps, *, session_exit_slot=77):
    """Report frozen checkpoints without assuming any afternoon order was filled."""
    rows = []
    for boundary, (clock, planned_exit) in CHECKPOINT.items():
        pending = terminal < boundary - 1
        row = dict(
            clock=clock,
            decision_at=at(boundary),
            state="pending" if pending else "unavailable",
            reason="awaiting_completed_bars" if pending else "market_data_unavailable",
            candidate=None,
            direction=None,
            majority_direction=None,
            breadth=None,
            morning_replay_positions=None,
            median_since_open=None,
            median_30m=None,
        )
        rows.append(row)
        if planned_exit > session_exit_slot:
            row.update(state="outside_session", reason="checkpoint_window_exceeds_scheduled_exit")
            continue
        if pending or bars is None:
            continue
        prefix = {
            s: {i: b for i, b in series.items() if i < boundary}
            for s, series in bars.items()
        }
        symbol, side, aligned, day_move, recent_move, reason = (
            select_market_breadth_candidate(prefix, boundary)
        )
        row.update(
            candidate=symbol,
            direction=("long" if side > 0 else "short") if symbol else None,
            majority_direction="up" if side > 0 else "down" if side < 0 else None,
            median_since_open=day_move,
            median_30m=recent_move,
            reason=reason,
        )
        if reason == "missing_24_stock_input":
            continue
        changes = [b[boundary - 1][3] / b[boundary - 6][0] - 1 for b in prefix.values()]
        row["breadth"] = dict(
            up=sum(r > 0 for r in changes),
            down=sum(r < 0 for r in changes),
            flat=sum(r == 0 for r in changes),
            total=len(changes),
            aligned=aligned,
            required=16,
        )
        opening = universe_observation(
            rule.COMMON, ratios, unknown, prefix, boundary - 1, at, equity, bps,
            session_exit_slot=session_exit_slot,
        )
        if opening["state"] == "observed":
            row["morning_replay_positions"] = {
                r["symbol"]: r["position"]
                for r in opening["observations"]
                if r["position"]
            }
        if symbol is None:
            row["state"] = "no_trade"
        elif row["morning_replay_positions"] is None:
            row["reason"] = "morning_position_unknown"
        elif row["morning_replay_positions"].get(symbol):
            row.update(state="no_trade", reason="selected_stock_held_in_morning_replay")
        else:
            row.update(state="eligible", reason="market_and_stock_filters_passed")
    return dict(
        market_proxy="24-stock equal-vote median",
        universe="original3",
        scope="Market setup and morning-replay occupancy only. Actual portfolio capacity and fills are unobserved.",
        checkpoints=rows,
    )


def catalyst_observation(
    archive,
    day,
    bars,
    ratios,
    spy,
    terminal,
    equity,
    bps,
    *,
    compare_concentration=False,
    participation_history=None,
    sentiment_scores=None,
    session_exit_slot=77,
):
    try:
        from observed_catalysts import observed_catalyst_day

        expected = set(range(terminal + 1))
        if not expected.issubset(spy) or any(
            not expected.issubset(bars[s]) for s in rule.COMMON
        ):
            raise ValueError("Missing completed stock or benchmark bars")
        result = observed_catalyst_day(
            archive,
            day,
            {s: bars[s] for s in rule.COMMON},
            ratios,
            spy,
            terminal,
            equity,
            bps,
            compare_concentration=compare_concentration,
            session_exit_slot=session_exit_slot,
        )
    except (ImportError, KeyError, TypeError, ValueError, OSError) as exc:
        return {"state": "unavailable", "reason": str(exc)}
    if participation_history is not None:
        from app.research.catalyst_reentry import run_catalyst_reentry_day
        from app.research.relative_strength_sizing import (
            compare_issuer_capped_fills, range_budgeted_strength_entries, run_concentrated_day,
        )
        from participation_news import build_observed_participation_news

        name = "participation_concentration"
        if result.get("net_pnl") is None:
            result[name] = {"state": result["state"], "net_pnl": None}
        else:
            try:
                medians, history_receipt = participation_history
                evidence, news_receipt = build_observed_participation_news(
                    sentiment_scores, day.isoformat(), as_of_slot=terminal
                )
                candidate = run_concentrated_day(
                    {s: bars[s] for s in rule.COMMON}, ratios, spy,
                    result["eligible_news_versions"], equity=equity, cost_bps=bps,
                    as_of_slot=terminal, session_exit_slot=session_exit_slot,
                    mode="participation", activity_medians=medians,
                    headline_evidence=evidence,
                )
                result[name] = {**candidate, "activity_history": history_receipt,
                                "headline_sources": news_receipt}
                # Hold the market and receipt snapshots fixed for the cost stress.
                for cost, field in ((bps, "issuer_capped_comparison"), (15, "issuer_capped_15bps")):
                    parent = result if cost == bps else run_catalyst_reentry_day(
                        {s: bars[s] for s in rule.COMMON}, ratios, spy, result["eligible_news_versions"],
                        equity=equity, cost_bps=cost, as_of_slot=terminal, session_exit_slot=session_exit_slot,
                    )
                    comparison = compare_issuer_capped_fills(
                        parent["events"], bars, spy, equity=equity, cost_bps=cost,
                        as_of_slot=terminal, session_exit_slot=session_exit_slot,
                        activity_medians=medians, headline_evidence=evidence,
                    )
                    result[name][field] = {arm: dict(state=parent["state"], **book)
                                           for arm, book in comparison.items()}
                    result[name][field + "_range_budget"] = range_budgeted_strength_entries(
                        parent["events"], bars, spy, equity=equity, cost_bps=cost,
                        as_of_slot=terminal, session_exit_slot=session_exit_slot,
                    )
            except (KeyError, TypeError, ValueError, OSError) as exc:
                result[name] = {"state": "unavailable", "net_pnl": None, "reason": str(exc)}
    return result


def observe(
    day,
    cutoff,
    source,
    equity,
    bps,
    report,
    press_mode="first_eligible",
    exit_mode=None,
    sentiment_scores=None,
    catalyst_archive=None,
    compare_concentration=False,
    compare_participation=False,
):
    exit_mode = exit_mode or (
        DEFAULT_EXIT_MODE if press_mode == "first_eligible" else "midpoint"
    )
    report["exit_mode"] = exit_mode
    calendar = xcals.get_calendar("XNYS")
    dates = calendar.sessions_in_range(day - timedelta(days=40), day)
    full = [
        stamp.date()
        for stamp in dates
        if calendar.session_close(stamp) - calendar.session_open(stamp)
        == timedelta(hours=6, minutes=30)
    ]
    opening, closing, session_exit_slot = session_bounds(day)
    prior = [d.isoformat() for d in full if d < day][-14:]
    if len(prior) != 14:
        raise ValueError("Fourteen preceding full sessions are required")
    if cutoff > datetime.now(timezone.utc):
        raise ValueError("Requested cutoff has not occurred")
    terminal = min(session_exit_slot, (cutoff - opening) // FIVE - 1)

    def at(slot):
        return (opening + slot * FIVE).isoformat()

    report.update(
        session_schedule=dict(exchange="XNYS", open_at=opening.isoformat(), close_at=closing.isoformat(),
                              scheduled_exit_at=at(session_exit_slot), session_exit_slot=session_exit_slot),
        prior_sessions=prior,
        requested_last_completed_bar_start=at(terminal) if terminal >= 0 else None,
    )
    # Always emit the pending/unavailable records even if a subsequent market-data read fails.
    report["all_session"] = checkpoint_observations(
        None, terminal, at, {}, {}, equity, bps, session_exit_slot=session_exit_slot
    )
    if catalyst_archive is not None:
        report["catalyst_intraday"] = {
            "state": "unavailable",
            "reason": "Incomplete price observation",
        }
    if terminal < 2:
        report["opening_press"] = {"state": "waiting_for_opening_range"}
        report.update(
            state="waiting_for_opening_range",
            universes={
                k: dict(state="waiting_for_opening_range", selected=None, net_pnl=None)
                for k in ("original3", "wide24")
            },
        )
        if catalyst_archive is None or terminal < 0:
            if catalyst_archive is not None:
                report["catalyst_intraday"] = {
                    "state": "waiting_for_first_close",
                    "net_pnl": None,
                }
            return
    creds = resolve_trading_credentials(
        {**dotenv_values(ROOT / "backend/.env"), **os.environ}
    )
    if creds is None:
        raise ValueError("Alpaca market data credentials unavailable")
    with requests.Session() as client:
        client.headers.update(
            {"APCA-API-KEY-ID": creds.key, "APCA-API-SECRET-KEY": creds.secret}
        )
        activity_history = None
        if compare_participation:
            from participation_history import historical_activity_medians

            def fetch_history_session(prior_day):
                start = datetime.combine(date.fromisoformat(prior_day), time(9, 30), rule.NY)
                return five_minute_rows(client, prior_day, start, start + 77 * FIVE,
                                        report["sources"], tuple(sorted(rule.COMMON)))

            try:
                activity_history = historical_activity_medians(
                    day, prior, [source / "sessions"], fetch_missing=fetch_history_session
                )
            except (requests.RequestException, KeyError, TypeError, ValueError, OSError) as exc:
                # The core falls back to the ordinary base sizing for missing reference windows.
                activity_history = ({}, {"state": "unavailable", "reason": str(exc)})
        if terminal < 2:
            report.update(
                last_completed_bar_start=at(terminal),
                effective_mark_at=at(terminal + 1),
            )
            try:
                early = five_minute_rows(
                    client,
                    day.isoformat(),
                    opening,
                    opening + FIVE * terminal,
                    report["sources"],
                    (*sorted(rule.COMMON), "SPY"),
                )
                report["catalyst_intraday"] = catalyst_observation(
                    catalyst_archive,
                    day,
                    early,
                    {},
                    early["SPY"],
                    terminal,
                    equity,
                    bps,
                    compare_concentration=compare_concentration,
                    session_exit_slot=session_exit_slot,
                    participation_history=activity_history,
                    sentiment_scores=sentiment_scores,
                )
            except (
                requests.RequestException,
                ValueError,
                OSError,
                KeyError,
                TypeError,
            ) as exc:
                report["catalyst_intraday"] = {
                    "state": "unavailable",
                    "reason": str(exc),
                }
            return
        past = previous_openings(client, source, prior, report["sources"])
        try:
            bars = five_minute_rows(
                client,
                day.isoformat(),
                opening,
                opening + FIVE * terminal,
                report["sources"],
            )
        except requests.HTTPError as exc:
            delayed = (
                datetime.now(timezone.utc) - timedelta(minutes=16) - opening
            ) // FIVE - 1
            if (
                exc.response is None
                or exc.response.status_code != 403
                or not 2 <= delayed < terminal
            ):
                raise
            terminal = delayed
            report["delay_reason"] = (
                "Recent SIP access denied; used completed historical SIP bars at least 16 minutes old."
            )
            bars = five_minute_rows(
                client,
                day.isoformat(),
                opening,
                opening + FIVE * terminal,
                report["sources"],
            )
        if catalyst_archive is not None:
            try:
                spy = five_minute_rows(
                    client,
                    day.isoformat(),
                    opening,
                    opening + FIVE * terminal,
                    report["sources"],
                    ("SPY",),
                )["SPY"]
            except (
                requests.RequestException,
                ValueError,
                OSError,
                KeyError,
                TypeError,
            ) as exc:
                spy = None
                report["catalyst_intraday"] = {
                    "state": "unavailable",
                    "reason": str(exc),
                }
    report.update(
        last_completed_bar_start=at(terminal), effective_mark_at=at(terminal + 1)
    )
    ratios, unknown = {}, {}
    for s in SYMBOLS:
        v = opening_value(bars[s])
        missing_history = [d for d, x in zip(prior, past[s]) if x is None]
        if v is None or missing_history or median(past[s]) <= 0:
            unknown[s] = dict(
                current_opening_complete=v is not None,
                missing_prior_openings=missing_history,
            )
        else:
            ratios[s] = v / median(past[s])
    report["all_session"] = checkpoint_observations(
        bars, terminal, at, ratios, unknown, equity, bps, session_exit_slot=session_exit_slot
    )
    scenarios = {
        label: universe_observation(s, ratios, unknown, bars, terminal, at, equity, bps,
                                    session_exit_slot=session_exit_slot)
        for label, s in [("original3", rule.COMMON), ("wide24", SYMBOLS)]
    }
    if catalyst_archive is not None and spy is not None:
        report["catalyst_intraday"] = catalyst_observation(
            catalyst_archive,
            day,
            bars,
            ratios,
            spy,
            terminal,
            equity,
            bps,
            compare_concentration=compare_concentration,
            session_exit_slot=session_exit_slot,
            participation_history=activity_history,
            sentiment_scores=sentiment_scores,
        )
    report["opening_press"] = press_observation(
        bars,
        ratios,
        scenarios["original3"],
        terminal,
        at,
        equity,
        bps,
        press_mode,
        exit_mode,
        session_exit_slot=session_exit_slot,
    )
    if sentiment_scores is not None and scenarios["original3"]["state"] == "observed":
        try:
            from observed_opening_sentiment import observed_shadow

            report["financial_sentiment"] = observed_shadow(
                sentiment_scores,
                day,
                bars,
                ratios,
                terminal,
                equity,
                bps,
                press_mode,
                exit_mode,
                session_exit_slot=session_exit_slot,
            )
        except (ImportError, KeyError, TypeError, ValueError, OSError) as exc:
            report["financial_sentiment"] = {"state": "unavailable", "reason": str(exc)}
    report.update(
        universes=scenarios,
        state="observed"
        if all(v["state"] == "observed" for v in scenarios.values())
        else "incomplete",
    )


def refresh_news_inputs(report, archive, *, sentiment, catalysts):
    """Refresh the requested research inputs with one paginated provider fetch."""
    score_dir = None
    with requests.Session() as client:
        if sentiment:
            try:
                from capture_opening_sentiment import MODEL_REVISION, capture

                receipt = capture(archive, archive / "weights" / MODEL_REVISION, session=client)
                report["sentiment_refresh"] = {
                    "state": "complete",
                    **{k: v for k, v in receipt.items() if k != "version_sha256"},
                }
                score_dir = archive / "scores" / receipt["pipeline_sha256"]
            except Exception as exc:
                # Optional model runtimes have their own inference and loading exceptions.
                reason = f"News capture or FinBERT scoring failed ({type(exc).__name__}): {exc}"
                report["sentiment_refresh"] = {"state": "unavailable", "reason": reason}
                report["financial_sentiment"] = {"state": "unavailable", "reason": reason}
                if catalysts:
                    report["news_refresh"] = {
                        "state": "unavailable",
                        "reason": "The shared refresh did not return a completed capture receipt.",
                    }
                return None
        if catalysts:
            try:
                from observed_catalysts import classify_captured_run, refresh_catalysts

                if sentiment:
                    report["news_refresh"] = classify_captured_run(
                        archive, archive / "runs" / receipt["run"], receipt["pages"],
                        receipt["version_sha256"],
                    )
                else:
                    report["news_refresh"] = refresh_catalysts(archive, client)
            except (requests.RequestException, ImportError, RuntimeError, ValueError, KeyError, OSError) as exc:
                report["news_refresh"] = {"state": "unavailable", "reason": str(exc)}
    return score_dir


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p.add_argument("--as-of", type=time.fromisoformat, required=True, metavar="HH:MM")
    p.add_argument("--history", type=Path, default=SOURCE)
    p.add_argument("--equity", type=float, default=rule.INITIAL)
    p.add_argument("--cost-bps", type=float, choices=[2, 5], default=2)
    scores = p.add_mutually_exclusive_group()
    scores.add_argument(
        "--sentiment-scores",
        type=Path,
        help="One locally captured 610 score pipeline to evaluate alongside the price ledger",
    )
    scores.add_argument(
        "--refresh-sentiment", action="store_true",
        help="Capture the current four-hour news window, score it with the local pinned FinBERT "
             "runtime and weights, and use that run's score pipeline. Can share the capture "
             "with --refresh-catalysts. Historical cutoffs still use actual receipt and scoring times.",
    )
    p.add_argument(
        "--catalyst-archive",
        type=Path,
        help="Evaluate the catalyst strategy against the locally captured, versioned news archive",
    )
    p.add_argument(
        "--refresh-catalysts",
        action="store_true",
        help="Capture the current four-hour Alpaca news window and classify it before evaluating the strategy",
    )
    p.add_argument(
        "--press-mode",
        choices=["first_eligible", "confirmed"],
        default="first_eligible",
        help="When to add to a profitable opening position",
    )
    p.add_argument(
        "--exit-mode",
        choices=["midpoint", "trail_add", "confirm_midpoint", "both"],
        help="How to exit the opening position and its optional add-on",
    )
    p.add_argument(
        "--output", type=Path, help="Optional new JSON file for the observation"
    )
    p.add_argument(
        "--compare-concentration",
        action="store_true",
        help="Include selective relative-strength sizing alongside the observed issuer-event account",
    )
    p.add_argument(
        "--compare-participation", action="store_true",
        help="Compare extra sizing using same-clock activity and optional observed company news "
             "from --sentiment-scores or --refresh-sentiment. Include the ordinary concentration control.",
    )
    a = p.parse_args()
    if a.as_of.tzinfo is not None or not math.isfinite(a.equity) or a.equity <= 0:
        p.error("Use a local New York time and positive finite equity")
    if a.compare_participation:
        a.compare_concentration = True
    if (a.refresh_catalysts or a.compare_concentration) and a.catalyst_archive is None:
        a.catalyst_archive = DEFAULT_NEWS_ARCHIVE
    cutoff = datetime.combine(a.date, a.as_of, rule.NY)
    report = dict(
        kind="paperless_asof_replay",
        cutoff=cutoff.isoformat(),
        rule_sha256=digest(Path(rule.__file__).read_bytes()),
        press_rule_sha256=digest(
            (ROOT / "backend/app/research/opening_press.py").read_bytes()
        ),
        observer_sha256=digest(Path(__file__).read_bytes()),
        session_opening_equity=a.equity,
        strategy_mode=a.press_mode,
        opening_press={"state": "unavailable", "reason": "No completed observation"},
        cost_bps_per_side=a.cost_bps,
        price_basis="Alpaca raw SIP five-minute bar opens and closes",
        simulation="Independent flat starting portfolios. The opening_press account can increase a profitable opening position once after confirmation. The fixed-size universes start each position with a 45% allocation. Shorting and next-open fills are assumed. Entry costs are booked immediately. Open inventory is marked to the latest completed close.",
        sources=[],
    )
    try:
        if a.refresh_catalysts or a.refresh_sentiment:
            captured_scores = refresh_news_inputs(
                report, a.catalyst_archive or DEFAULT_NEWS_ARCHIVE,
                sentiment=a.refresh_sentiment, catalysts=a.refresh_catalysts,
            )
            if a.refresh_sentiment:
                a.sentiment_scores = captured_scores
        if a.sentiment_scores is not None:
            report["financial_sentiment"] = {
                "state": "unavailable",
                "reason": "No completed price observation",
            }
        observe(
            a.date,
            cutoff,
            a.history,
            a.equity,
            a.cost_bps,
            report,
            a.press_mode,
            a.exit_mode,
            a.sentiment_scores,
            a.catalyst_archive,
            a.compare_concentration,
            a.compare_participation,
        )
    except (requests.RequestException, ValueError, OSError, KeyError) as exc:
        report.update(
            state="unavailable",
            reason=str(exc),
            universes={
                k: dict(state="unavailable", selected=None, net_pnl=None)
                for k in ("original3", "wide24")
            },
        )
    if a.compare_concentration:
        observed = report.setdefault("catalyst_intraday", {"state": "unavailable"})
        if "strength_concentration" not in observed:
            from app.research.relative_strength_sizing import relative_strength_entry_attribution

            observed["strength_concentration"] = dict(
                strategy_id="relative_strength_concentration_v1",
                state=observed["state"],
                reason=observed.get("reason"),
                net_pnl=None,
                fills=[],
                offers=[],
                pending=[],
                positions={},
            )
            comparison = observed["strength_concentration"]
            comparison["relative_strength_entries_only"] = relative_strength_entry_attribution(
                comparison, {}, equity=a.equity, as_of_slot=None
            )
    if a.compare_participation:
        observed = report["catalyst_intraday"]
        observed.setdefault("participation_concentration", {
            "state": observed["state"], "net_pnl": None, "reason": observed.get("reason"),
        })
    report["observed_at_utc"] = timestamp()
    text = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if a.output:
        with a.output.open("x", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text, end="")
    if a.refresh_sentiment and (
        report["sentiment_refresh"]["state"] != "complete"
        or (report["state"] == "observed" and report["financial_sentiment"]["state"] == "unavailable")
    ):
        return 1
    if (
        a.refresh_catalysts
        and report.get("news_refresh", {}).get("state") != "complete"
    ):
        return 1
    if (
        a.catalyst_archive is not None
        and report.get("catalyst_intraday", {}).get("state", "unavailable")
        == "unavailable"
    ):
        return 1
    if a.compare_participation and observed["participation_concentration"]["state"] == "unavailable":
        return 1
    return 0 if report["state"] in {"observed", "waiting_for_opening_range"} else 1


if __name__ == "__main__":
    sys.exit(main())
