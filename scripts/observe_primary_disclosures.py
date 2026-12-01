"""Observe corporate disclosures after the existing watchlist has recorded its decision."""

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import requests

from current_filing_events import discovery_events, refresh_current_filings
from discover_issuer_events import (
    DEFAULT_ARCHIVE,
    MINUTE,
    NY,
    Sources,
    bars,
    check_window,
    stamp,
    timely_for_intraday,
    utc,
    write_compressed,
)
from observe_software_releases import collect_software_releases
from scheduled_610_capture import atomic_json, credential_pair
from score_discovered_events import DISCLOSURE_POLICY, record_and_score, schedule
from technology_disclosures import capture_technology

TECH_STAGES = {"customer_deployment", "shipment_started", "generally_available"}
FILING_ITEMS = {"1.01", "1.02", "1.03", "2.01", "2.02", "2.03", "2.05", "2.06", "4.02"}
SOURCE_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    sqlite3.Error,
    requests.RequestException,
)


def tech_events(report, since, through):
    result = []
    for page in report["pages"]:
        a = page.get("assessment")
        if (
            not a
            or not since <= utc(page["published_at_utc"]) <= through
            or utc(page["available_at_utc"]) > through
        ):
            continue
        kind = page.get("feed_observation_kind")
        stage = a["effective_stage"]
        owned_stage = a.get("attributable_stage")
        # Source baselines, revisions of a known body, and unquantified research stay visible.
        research = (
            kind == "newly_observed"
            and page.get("body_observation_kind") == "newly_observed"
            and a.get("operating_evidence_attributable") is True
            and owned_stage in TECH_STAGES
        )
        result.append(
            dict(
                symbol=page["symbol"],
                id="ir:" + page["url"],
                source="issuer_ir_body",
                url=page["url"],
                version=page["version"],
                published=page["published_at_utc"],
                received=page["body_first_received_at_utc"],
                source_ready=page["available_at_utc"],
                event_type=owned_stage or stage,
                reported_stage=stage,
                attributed_stage=owned_stage,
                additional_stages=a["observed_stages"],
                contract_value_usd=a["contract_value_usd"],
                observation_kind=kind,
                research_eligible=research,
            )
        )
    return result


def register(db, rows, now):
    db.execute(
        "CREATE TABLE IF NOT EXISTS evidence (identity TEXT PRIMARY KEY, classified TEXT NOT NULL)"
    )
    for item in rows:
        key = sha256(
            json.dumps([item["id"], item["version"], item["event_type"]]).encode()
        ).hexdigest()
        db.execute(
            "INSERT OR IGNORE INTO evidence VALUES (?,?)", (key, now.isoformat())
        )
        (first,) = db.execute(
            "SELECT classified FROM evidence WHERE identity=?", (key,)
        ).fetchone()
        item.update(first_classified=first, identity=key, direction=0)


def price_response(event, stock, market, opening, closing, through):
    measured = check_window(
        {**event, "direction": 1}, stock, market, opening, closing, through
    )
    side = 0
    if "issuer_return" in measured:
        move, excess = measured["issuer_return"], measured["excess_return"]
        side = (
            1
            if excess >= 0.002 and move > 0
            else -1
            if excess <= -0.002 and move < 0
            else 0
        )
        if measured["last_close"] < 5:
            return {**measured, "state": "price_below_floor"}, 0
        measured["state"] = "confirmed" if side else "unconfirmed"
    return measured, side


def select_disclosure(events, decision):
    # Price confirmation, including the following morning's opening window, sets direction.
    fresh = [
        e
        for e in events
        if e["timely_for_intraday"]
        and e["review"]["state"] == "confirmed"
        and timedelta(0) <= decision - utc(e["review"]["end"]) <= 10 * MINUTE
    ]
    if not fresh or len({e["direction"] for e in fresh}) != 1:
        return None
    chosen = max(fresh, key=lambda e: (abs(e["review"]["excess_return"]), e["id"]))
    return {
        "symbol": chosen["symbol"],
        "direction": chosen["direction"],
        "source": chosen["source"],
        "event_type": chosen["event_type"],
        "event_id": chosen["id"],
        "price_window_end": chosen["review"]["end"],
        "excess_return": chosen["review"]["excess_return"],
    }


def run(archive=DEFAULT_ARCHIVE, filings=None):
    archive = Path(archive)
    filings = Path(filings) if filings else archive.parent / "sources/latest.json"
    out = archive / "primary-disclosures"
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    # The main worker writes its original shortlist and scores it before invoking this stream.
    # Keep an independent lock, price observations, cutoff, decision snapshot and policy ledger.
    import fcntl

    with (out / ".capture.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return observe(archive, filings, out)


def observe(archive, filings, out):
    market = json.loads((archive / "latest.json").read_bytes())
    since = utc(market["summary"]["news_start"])
    started = stamp()
    local_day = started.astimezone(NY).date()
    session = schedule(archive, local_day)
    if not session or not session[0][0] <= started <= session[0][1]:
        return None
    opening, closing = session[1], session[2]["same_day"] + MINUTE
    client = Sources(*credential_pair(), archive)
    summary, rows = {}, []
    try:
        report = refresh_current_filings(filings.parent, archive / "current-filings")
        filing_rows = discovery_events(report, since, stamp())
        for row in filing_rows:
            row["research_eligible"] = row["forward_eligible"] and bool(
                FILING_ITEMS.intersection(row["filing_items"])
            )
        rows.extend(filing_rows)
        summary["sec"] = {
            "state": report["status"],
            "filings_in_lookback": len(report["events"]),
            "current_window": len(filing_rows),
        }
    except SOURCE_ERRORS as exc:
        summary["sec"] = {"state": "unavailable", "error": type(exc).__name__}
    try:
        tech = capture_technology(
            json.loads(filings.read_bytes()), archive / "technology-disclosures"
        )
        events = tech_events(tech, since, stamp())
        rows.extend(events)
        summary["issuer_pages"] = {
            "state": "partial" if tech.get("partial") or tech["errors"] else "observed",
            "deferred": len(tech.get("deferred", [])),
            "reviewed": len(tech["pages"]),
            "errors": len(tech["errors"]),
            "stages": tech["stage_counts"],
            "current_window": len(events),
        }
    except SOURCE_ERRORS as exc:
        summary["issuer_pages"] = {"state": "unavailable", "error": type(exc).__name__}
    try:
        software = collect_software_releases(archive, client, started)
        summary["software"] = {}
        for repo, feed in software["feeds"].items():
            events = feed.get("events", [])
            summary["software"][repo] = {
                "state": feed["state"],
                "last_success": feed.get("received_at"),
                "releases_seen_on_page": len(events),
                "page_full": feed.get("first_page_filled"),
            }
            rows.extend(
                {**r, "research_eligible": False}
                for r in events
                if since <= utc(r["published"]) <= started
            )
    except SOURCE_ERRORS as exc:
        summary["software"] = {"state": "unavailable", "error": type(exc).__name__}
    with sqlite3.connect(out / "classification.sqlite") as db:
        register(db, rows, stamp())
    fresh_panel = (
        timedelta(0) <= stamp() - utc(market["summary"]["completed_at"]) <= 10 * MINUTE
    )
    liquid = {r["symbol"] for r in market["stocks"] if fresh_panel and r["eligible"]}
    focus = set()
    by_stock = defaultdict(list)
    for row in rows:
        row["timely_for_intraday"] = timely_for_intraday(row, opening)
        row["review"] = {"state": "context_only"}
        by_stock[row["symbol"]].append(row)
        if row["research_eligible"]:
            if row["symbol"] not in liquid:
                row["review"] = {"state": "missing_current_liquidity_screen"}
            elif not row["timely_for_intraday"]:
                row["review"] = {"state": "late_disclosure"}
            else:
                focus.add(row["symbol"])
                row["review"] = {"state": "awaiting_first_window"}
    through = min(stamp().replace(second=0, microsecond=0), closing)
    price_status = "no_due_price_request"
    if focus and through > opening:
        try:
            intraday = bars(
                client,
                sorted(focus | {"SPY"}),
                opening,
                through - MINUTE,
                "1Min",
                "iex",
            )
            tapes = {s: {utc(b["t"]): b for b in tape} for s, tape in intraday.items()}
            for row in rows:
                if row["review"]["state"] == "awaiting_first_window":
                    row["review"], row["direction"] = price_response(
                        row,
                        tapes.get(row["symbol"], {}),
                        tapes.get("SPY", {}),
                        opening,
                        closing,
                        through,
                    )
            price_status = "observed"
        except SOURCE_ERRORS as exc:
            price_status = "unavailable_" + type(exc).__name__
    end = stamp()
    results = [
        dict(symbol=s, eligible=s in liquid, events=v)
        for s, v in sorted(by_stock.items())
    ]
    shortlist = sorted(
        filter(None, (select_disclosure(r["events"], end) for r in results)),
        key=lambda r: (-abs(r["excess_return"]), r["symbol"]),
    )
    summary.update(
        started_at=started.isoformat(),
        completed_at=end.isoformat(),
        shortlist=shortlist,
        policy=DISCLOSURE_POLICY,
        liquidity_panel_fresh=fresh_panel,
        price_status=price_status,
        event_counts=dict(Counter(r["event_type"] for r in rows)),
        reviews=dict(Counter(r["review"]["state"] for r in rows)),
    )
    result = dict(summary=summary, stocks=results, sources=client.logs)
    day = out / local_day.isoformat()
    day.mkdir(exist_ok=True)
    write_compressed(
        day / (end.strftime("%H%M%S%f") + ".json.gz"),
        json.dumps(result, allow_nan=False).encode(),
    )
    atomic_json(out / "latest.json", result)
    return record_and_score(out, policy=DISCLOSURE_POLICY)
