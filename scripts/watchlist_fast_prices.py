"""Compare four IEX tapes with the time and direction of the consolidated SIP observation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite

from observe_opening_activity import ENDPOINT

SYMBOLS = ("NVDA", "SNDK", "TSLA", "SPY")
MINUTE = timedelta(minutes=1)


def relative_return(issuer, market):
    if issuer is None or market is None:
        return None
    excess = issuer - market
    return {
        "return": issuer,
        "spy_return": market,
        "excess": excess,
        "relative_direction": "up" if excess > 0 else "down" if excess < 0 else "flat",
    }


def five_minute_return(tape, end):
    starts = [end - MINUTE * i for i in range(5, 0, -1)]
    if any(t not in tape for t in starts):
        return None
    return tape[starts[-1]][1] / tape[starts[0]][0] - 1


def compare_fast_prices(client, at, opening, closing, sip_prices, sip_slot):
    sip_start = opening + 5 * MINUTE * sip_slot
    sip_end = sip_start + 5 * MINUTE
    latest = min(at.replace(second=0, microsecond=0), closing)
    start = max(opening, min(sip_start, latest - 15 * MINUTE))
    params = {
        "symbols": ",".join(SYMBOLS),
        "timeframe": "1Min",
        "feed": "iex",
        "adjustment": "raw",
        "start": start.isoformat(),
        "end": (latest - MINUTE).isoformat(),
        "asof": "-",
        "sort": "asc",
        "limit": 10000,
    }
    response = client.get(ENDPOINT, params=params, timeout=12)
    received = datetime.now(UTC).isoformat()
    response.raise_for_status()
    data = response.json()
    if data.get("next_page_token") or not isinstance(data.get("bars"), dict):
        raise ValueError("Incomplete IEX minute-bar response")
    tapes = {s: {} for s in SYMBOLS}
    for s in SYMBOLS:
        for row in data["bars"].get(s, []):
            stamp = datetime.fromisoformat(row["t"])
            if (
                stamp.tzinfo is None
                or not start <= stamp < latest
                or stamp.second
                or stamp.microsecond
            ):
                raise ValueError("Unexpected IEX minute boundary")
            op, close = row["o"], row["c"]
            if stamp in tapes[s] or not all(isfinite(p) and p > 0 for p in (op, close)):
                raise ValueError("Invalid or repeated IEX bar")
            tapes[s][stamp] = (op, close)
    sip_market = sip_prices.get("SPY", {}).get(sip_slot)
    summaries = {}
    for s, tape in tapes.items():
        last = max(tape) + MINUTE if tape else None
        sip = sip_prices.get(s, {}).get(sip_slot)
        end = min(last, max(tapes["SPY"]) + MINUTE) if last and tapes["SPY"] else None
        summaries[s] = {
            "iex_latest_minute_end": last.astimezone(opening.tzinfo).isoformat()
            if last
            else None,
            "iex_latest_close": tape[last - MINUTE][1] if last else None,
            "iex_age_at_request_seconds": (at - last).total_seconds() if last else None,
            "iex_ahead_of_sip_seconds": (last - sip_end).total_seconds()
            if last and sip
            else None,
            "iex_relative_window_end": end.astimezone(opening.tzinfo).isoformat()
            if end
            else None,
            "iex_latest_5m": relative_return(
                five_minute_return(tape, end), five_minute_return(tapes["SPY"], end)
            )
            if end
            else None,
            "sip_latest_5m": relative_return(
                sip[3] / sip[0] - 1 if sip else None,
                sip_market[3] / sip_market[0] - 1 if sip_market else None,
            ),
            "iex_at_sip_window": relative_return(
                five_minute_return(tape, sip_end),
                five_minute_return(tapes["SPY"], sip_end),
            ),
        }
    return {
        "state": "observed",
        "requested_price_cutoff": at.isoformat(),
        "sip_5m_end": sip_end.isoformat(),
        "iex_source": {
            "query": params,
            "received_at": received,
            "sha256": sha256(response.content).hexdigest(),
        },
        "iex_input_minutes": {
            s: [[t.isoformat(), op, close] for t, (op, close) in sorted(tape.items())]
            for s, tape in tapes.items()
        },
        "symbols": summaries,
    }


def fast_event_watch(regular, fast, at, closing):
    """Combine the last consolidated liquidity ranking with a separately observed IEX response."""
    minimum_excess = 0.002  # Same threshold as the issuer event reaction research book.
    max_sip_age, max_iex_age = 25 * MINUTE, 2 * MINUTE
    sip_age = at - datetime.fromisoformat(regular["market_data_through"])
    watch = []
    checks = {}
    panel_rows = {r["symbol"]: r for r in regular["rows"]}
    next_open = (
        at.replace(second=0, microsecond=0, minute=at.minute - at.minute % 5)
        + 5 * MINUTE
    )
    for symbol in (s for s in SYMBOLS if s != "SPY"):
        stock = panel_rows[symbol]
        quote = fast.get("symbols", {}).get(symbol, {})
        reasons = []
        if (
            not regular["panel_complete"]
            or not 0 <= sip_age.total_seconds() <= max_sip_age.total_seconds()
        ):
            reasons.append("consolidated_liquidity_missing_or_stale")
        if (
            stock["liquidity_rank"] is None
            or stock["liquidity_rank"] > 12
            or (stock["turnover_30m"] or 0) < 10_000_000
        ):
            reasons.append("insufficient_consolidated_liquidity")
        if min(stock["price"] or 0, quote.get("iex_latest_close") or 0) < 5:
            reasons.append("price_below_5_or_missing")
        snap, end = quote.get("iex_latest_5m"), quote.get("iex_relative_window_end")
        end = datetime.fromisoformat(end) if end else None
        side = None
        if not snap or end is None or not timedelta(0) <= at - end <= max_iex_age:
            reasons.append("missing_or_stale_concurrent_iex_minutes")
        else:
            side = 1 if snap["excess"] > 0 else -1 if snap["excess"] < 0 else 0
            if (
                abs(snap["excess"]) + 1e-12 < minimum_excess
                or side * snap["return"] <= 0
            ):
                reasons.append("iex_price_response_not_confirmed")
        news = stock["news"]
        if not news:
            reasons.append("no_confirmed_company_event")
        elif end is not None:
            prior = [
                v
                for v in news
                if datetime.fromisoformat(v["classified_at"]) <= end - 5 * MINUTE
            ]
            if not prior:
                reasons.append("awaiting_full_iex_window_after_classification")
            if side and any(v["direction"] == -side for v in news):
                reasons.append("explicit_company_direction_conflict")
        if next_open >= closing - 5 * MINUTE:
            reasons.append("session_entry_window_ended")
        checks[symbol] = reasons
        if not reasons:
            watch.append(
                {
                    "symbol": symbol,
                    "direction": "long" if side > 0 else "short",
                    "iex_relative_return": snap["excess"],
                    "iex_window_end": end.isoformat(),
                    "prior_consolidated_liquidity_rank": stock["liquidity_rank"],
                }
            )
    return {
        "candidates": watch,
        "conditions_missing_by_symbol": checks,
        "iex_feed": "IEX venue trades",
        "liquidity_feed": "consolidated SIP",
        "consolidated_liquidity_through": regular["market_data_through"],
        "max_consolidated_liquidity_age_seconds": max_sip_age.total_seconds(),
        "max_iex_age_seconds": max_iex_age.total_seconds(),
        "minimum_relative_return": minimum_excess,
    }
