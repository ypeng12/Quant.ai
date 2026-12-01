"""Observe US exchange-listed corporate events and their first forward price response."""

import argparse
import csv
import fcntl
import gzip
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import requests
from scheduled_610_capture import atomic_json, credential_pair

NY = ZoneInfo("America/New_York")
BASE = "https://data.alpaca.markets"
DIRECTORY = "https://www.nasdaqtrader.com/dynamic/symdir/"
MINUTE = timedelta(minutes=1)
DEFAULT_ARCHIVE = (
    Path.home() / "Library/Application Support/QuantAI/market-discovery/archive"
)
EQUITY = re.compile(
    r"common (stock|shares?)|ordinary shares?|depositary (shares?|receipts?)|registry shares?|capital stock|\bADS\b",
    re.I,
)
EXCLUDE = re.compile(
    r"warrants?|preferred|preference shares?|\bPfd\b|acquisition corp|blank check|when.issued|subscription rights|\bunits?\b|closed.end fund|\bETF\b|exchange.traded|\bETN\b",
    re.I,
)
SPLIT_NAME = re.compile(
    r" - |,|\b(?:Corporation|Corp\.?|Inc\.?|Limited|Holdings?|plc|S\.?A\.?|N\.V\.|Ltd\.?|Class [A-Z]|Common|Ordinary|American Depositary|ADS)\b",
    re.I,
)
FACTS = (
    (
        r"(?:raises|hikes|boosts) (?:its |full.year |annual |quarterly |FY\d* |profit |revenue |earnings |sales ){0,3}(?:guidance|forecast|outlook)",
        "guidance_raised",
        1,
    ),
    (
        r"(?:cuts|slashes|lowers|withdraws) (?:its |full.year |annual |quarterly |FY\d* |profit |revenue |earnings |sales ){0,3}(?:guidance|forecast|outlook)",
        "guidance_lowered",
        -1,
    ),
    (
        r"(?:wins|secures|receives|awarded)\b.{0,55}\b(?:contract|order|award)\b",
        "contract_award",
        1,
    ),
    (
        r"(?:recalls|files for (?:chapter 11|bankruptcy)|receives.{0,28}delisting notice)\b",
        "adverse_event",
        -1,
    ),
)
ANALYST = re.compile(
    r"price target|upgrades?|downgrades?|initiates coverage|overweight|underweight|maintains? .*rating",
    re.I,
)
PREVIEW = re.compile(
    r"schedules?|to (?:report|announce|present|release)|will (?:report|host)|preview|what to expect|earnings call set",
    re.I,
)


def stamp():
    return datetime.now(UTC)


def utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timezone required")
    return parsed.astimezone(UTC)


SNDK_LISTING = {
    "symbol": "SNDK",
    "raw_title": "Sandisk Corporation - Common Stock When-Issued",
    "regular_title": "Sandisk Corporation - Common Stock",
    "regular_way_from": "2025-02-24",
    "references": [
        "https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2025-38",
        "https://www.sec.gov/Archives/edgar/data/106040/000119312525033383/d847507d8k.htm",
    ],
}


def directory(files, as_of=None, corrections=None):
    as_of = (as_of or stamp().astimezone(NY).date()).isoformat()
    companies = {}
    for name, body in files.items():
        lines = body.decode("utf-8-sig").splitlines()
        if not lines or not lines[-1].startswith("File Creation Time:"):
            raise ValueError("Incomplete exchange directory")
        for row in csv.DictReader(lines[:-1], delimiter="|"):
            symbol = row.get("Symbol") or row.get("ACT Symbol")
            title = row["Security Name"].strip()
            corrected = (
                name == "nasdaqlisted"
                and symbol == SNDK_LISTING["symbol"]
                and title == SNDK_LISTING["raw_title"]
                and row.get("Market Category") == "Q"
                and as_of >= SNDK_LISTING["regular_way_from"]
            )
            if corrected:
                title = SNDK_LISTING["regular_title"]
            if (
                row["ETF"] == row["Test Issue"] == "N"
                and symbol
                and re.fullmatch(r"[A-Z]{1,5}(?:\.[A-Z])?", symbol)
                and row.get("Financial Status", "N") == "N"
                and EQUITY.search(title)
                and not EXCLUDE.search(title)
            ):
                companies[symbol] = title
                if corrected and corrections is not None:
                    corrections.append(SNDK_LISTING)
    return companies


def classify(headline, symbol, name, official=False):
    if ANALYST.search(headline):
        return "analyst_opinion", 0
    if PREVIEW.search(headline):
        return "calendar_or_preview", 0
    issuer = SPLIT_NAME.split(name, maxsplit=1)[0].strip()
    beginning = headline.lstrip(" *$")
    subjects = [s for s in (issuer, symbol if len(symbol) >= 3 else "") if s]
    match = next(
        (
            m
            for subject in subjects
            if (m := re.match(re.escape(subject) + r"(?:\b|')", beginning, re.I))
        ),
        None,
    )
    if not match and not official:
        return "unverified_subject", 0
    if not match:
        return "issuer_context", 0
    predicate = re.sub(
        r"^(?:[,\s]+(?:Inc\.?|Corporation|Corp\.?|plc|Ltd\.?|Holdings?|Limited)\b[.,]?)*[,\s]*",
        "",
        beginning[match.end() :],
        flags=re.I,
    )
    if re.search(
        r"\b(?:but|despite|reportedly|rumou?r|may|could|potential|allegedly)\b",
        predicate,
        re.I,
    ):
        return "mixed_or_uncertain", 0
    hits = [
        (label, side) for rule, label, side in FACTS if re.match(rule, predicate, re.I)
    ]
    if hits and any(
        side != hits[0][1] and re.search(rule, predicate, re.I)
        for rule, _, side in FACTS
    ):
        return "mixed_or_uncertain", 0
    if hits:
        return hits[0]
    return (
        "earnings_review"
        if re.search(r"earnings|quarterly results|financial results", headline, re.I)
        else "issuer_context"
    ), 0


def write_compressed(path, body):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staging = Path(tmp.name)
        try:
            with gzip.GzipFile(fileobj=tmp, mode="wb", mtime=0) as compressed:
                compressed.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


class Sources:
    def __init__(self, key, secret, archive):
        self.client = requests.Session()
        self.client.headers.update(
            {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        )
        self.archive = archive
        self.logs = []

    def get(self, label, url, params=None):
        client = self.client if url.startswith(BASE + "/") else requests
        response = client.get(url, params=params, timeout=18, allow_redirects=False)
        received = stamp()
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Unexpected source status")
        body = response.content
        digest = sha256(body).hexdigest()
        path = self.archive / "objects" / digest[:2] / digest
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path = path.with_suffix(".gz")
            if not path.exists():
                write_compressed(path, body)
        self.logs.append(
            dict(
                source=label,
                url=response.url,
                received_at=received.isoformat(),
                sha256=digest,
                object_path=str(path.relative_to(self.archive)),
            )
        )
        return body, received


def news_page(sources, start, end, token, since, label):
    params = dict(
        start=start.isoformat(),
        end=end.isoformat(),
        limit=50,
        sort="desc",
        include_content="false",
    )
    if token:
        params["page_token"] = token
    body, received = sources.get(label, BASE + "/v1beta1/news", params)
    page = json.loads(body)
    events = []
    for item in page["news"]:
        headline = item.get("headline") or ""
        version = item.get("updated_at") or item["created_at"]
        if (
            not headline
            or not since <= utc(item["created_at"]) <= end
            or utc(version) > received
        ):
            continue
        for symbol in set(item.get("symbols") or []):
            events.append(
                dict(
                    symbol=symbol,
                    headline=headline,
                    id="alpaca:" + str(item["id"]),
                    source=item.get("source"),
                    url=item.get("url"),
                    version=version,
                    published=item["created_at"],
                    received=received.isoformat(),
                )
            )
    return events, page.get("next_page_token"), len(page["news"])


def latest_news(sources, since, cutoff, max_pages):
    events = []
    token = None
    seen = []
    articles = 0
    for i in range(max_pages):
        items, token, count = news_page(sources, since, cutoff, token, since, "news")
        events.extend(items)
        articles += count
        if not token:
            break
        if token in seen:
            raise ValueError("Repeated latest-news cursor")
        seen.append(token)
    return events, dict(token=token, seen=seen, pages=i + 1, articles=articles)


def archive_events(db, day, events, names):
    found = register(db, events, names)
    db.executemany(
        "INSERT OR IGNORE INTO session_events VALUES (?,?,?)",
        [(day, event["identity"], json.dumps(event)) for event in found],
    )


def news_history(db, sources, day, since, cutoff, names, latest, fresh, max_pages):
    """Bounded fixed-query continuation with atomic evidence and cursor checkpoints."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS news_progress (day TEXT PRIMARY KEY, state TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS session_events (day TEXT, identity TEXT, payload TEXT, PRIMARY KEY(day,identity))"
    )
    saved = db.execute("SELECT state FROM news_progress WHERE day=?", (day,)).fetchone()
    state = (
        json.loads(saved[0])
        if saved
        else dict(
            since=since.isoformat(),
            complete_through=None,
            target=None,
            token=None,
            seen=[],
            pages=0,
            articles=0,
        )
    )
    if state["since"] != since.isoformat():
        raise ValueError("News coverage session boundary changed")

    def checkpoint():
        db.execute(
            "INSERT OR REPLACE INTO news_progress VALUES (?,?)",
            (day, json.dumps(state)),
        )

    def finish():
        state.update(
            complete_through=state["target"],
            last_segment_pages=state["pages"],
            last_segment_articles=state["articles"],
            target=None,
            token=None,
            seen=[],
            pages=0,
            articles=0,
        )

    # The latest pass covers the entire session query if exhausted. If it starts
    # our first fixed segment, its cursor belongs to exactly those same bounds.
    with db:
        archive_events(db, day, fresh, names)
        if not latest["token"] or (
            not state["complete_through"] and not state["target"]
        ):
            state.update(latest, target=cutoff.isoformat())
            if not state["token"]:
                finish()
        checkpoint()
    error = None
    fetched = 0
    while fetched < max_pages and state["complete_through"] != cutoff.isoformat():
        if not state["target"]:
            state["target"] = cutoff.isoformat()
        start = utc(state["complete_through"]) if state["complete_through"] else since
        token = state["token"]
        try:
            items, following, count = news_page(
                sources, start, utc(state["target"]), token, since, "news_history"
            )
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            OSError,
        ) as exc:
            response = getattr(exc, "response", None)
            if (
                token
                and response is not None
                and response.status_code in (400, 410, 422)
            ):
                state.update(token=None, seen=[], pages=0, articles=0)
                error = "cursor_reset"
            else:
                error = type(exc).__name__
            with db:
                checkpoint()
            break
        fetched += 1
        if following and following in state["seen"]:
            state.update(token=None, seen=[], pages=0, articles=0)
            with db:
                checkpoint()
            error = "repeated_cursor_reset"
            break
        # An interrupted page is safe to retry: no page cursor is committed
        # unless every new eligible item and its actual first-classification time are committed.
        try:
            with db:
                archive_events(db, day, items, names)
                state.update(
                    token=following,
                    pages=state["pages"] + 1,
                    articles=state["articles"] + count,
                )
                if following:
                    state["seen"].append(following)
                else:
                    finish()
                checkpoint()
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            # Fresh observations were committed before attempting historical pages.
            saved = db.execute(
                "SELECT state FROM news_progress WHERE day=?", (day,)
            ).fetchone()
            state = json.loads(saved[0])
            error = type(exc).__name__
            break
    return {
        k: state.get(k)
        for k in (
            "since",
            "complete_through",
            "target",
            "pages",
            "articles",
            "last_segment_pages",
            "last_segment_articles",
        )
    } | dict(
        more_pages=bool(state["token"]),
        caught_up_to_cutoff=state["complete_through"] == cutoff.isoformat(),
        extra_pages_fetched=fetched,
        error=error,
        basis="Provider pages observed and exhausted for fixed query bounds; first classification uses actual observation time.",
    )


def financial_context(filing, release):
    def compact(source, fields):
        return {k: source.get(k) for k in fields}

    report = (
        compact(filing, ("cik", "filing", "observation_kind", "available_at_utc"))
        if filing
        else {}
    )
    use_release = bool(
        release
        and (not filing or release["report_end"] > filing["filing"]["report_end"])
    )
    selected = release if use_release else filing
    if selected is None:
        return None
    metrics = {
        k: compact(v, ("unit", "value", "prior_year_value", "yoy_pct"))
        for k, v in selected["metrics"].items()
    }
    comparisons = [
        metrics.get(k, {}).get("yoy_pct") for k in ("revenue", "operating_income")
    ]
    trend = "unknown"
    if all(v is not None for v in comparisons):
        trend = (
            "both_growing"
            if min(comparisons) > 0
            else "both_declining"
            if max(comparisons) < 0
            else "mixed"
        )
    report.update(
        source="issuer_release" if use_release else "periodic_filing",
        period_end=release["report_end"]
        if use_release
        else filing["filing"]["report_end"],
        url=release["url"] if use_release else filing["filing"]["url"],
        metrics=metrics,
        operating_trend=trend,
        consensus_surprise=None,
        selected_available_at_utc=selected["available_at_utc"],
        selected_observation_kind=selected["observation_kind"],
    )
    return report


def official_context(path, since, cutoff):
    if not path or not path.is_file():
        return {}, [], "missing"
    data = json.loads(path.read_bytes())
    if utc(data["captured_at_utc"]) > cutoff:
        return {}, [], "after_cutoff"
    companies = {
        r["symbol"]: r
        for r in data["companies"]
        if r["status"] == "available" and utc(r["available_at_utc"]) <= cutoff
    }
    releases = {}
    for r in data.get("issuer_earnings", []):
        if r["status"] == "available" and utc(r["available_at_utc"]) <= cutoff:
            old = releases.get(r["symbol"])
            if old is None or (r["report_end"], r["available_at_utc"]) > (
                old["report_end"],
                old["available_at_utc"],
            ):
                releases[r["symbol"]] = r
    context = {
        s: financial_context(companies.get(s), releases.get(s))
        for s in companies.keys() | releases.keys()
    }
    events = []
    for r in data["issuer_news"]:
        if not (
            since <= utc(r["published_at_utc"]) <= cutoff
            and utc(r["available_at_utc"]) <= cutoff
        ):
            continue
        headline = r.get("headline") or r.get("title")
        if headline:
            events.append(
                dict(
                    symbol=r["symbol"],
                    headline=headline,
                    id="ir:" + r["url"],
                    source="issuer_ir",
                    url=r["url"],
                    version=r["available_at_utc"],
                    published=r["published_at_utc"],
                    received=r["first_received_at_utc"],
                )
            )
    return context, events, "available"


def register(db, events, names, decision=None):
    db.execute(
        "CREATE TABLE IF NOT EXISTS discovery (identity TEXT PRIMARY KEY, first_classified TEXT NOT NULL)"
    )
    results = []
    for ev in events:
        s = ev["symbol"]
        if s not in names:
            continue
        category, side = classify(
            ev["headline"], s, names[s], ev["source"] == "issuer_ir"
        )
        identity = sha256(
            json.dumps(
                [s, ev["id"], ev["version"], ev["headline"], category, side],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        db.execute(
            "INSERT OR IGNORE INTO discovery VALUES (?,?)",
            (identity, (decision or stamp()).isoformat()),
        )
        (found,) = db.execute(
            "SELECT first_classified FROM discovery WHERE identity=?", (identity,)
        ).fetchone()
        results.append(
            {
                **ev,
                "event_type": category,
                "direction": side,
                "first_classified": found,
                "identity": identity,
            }
        )
    return results


def bars(sources, symbols, start, end, frame, feed):
    output = {}
    for i in range(0, len(symbols), 80):
        params = dict(
            symbols=",".join(symbols[i : i + 80]),
            start=start.isoformat(),
            end=end.isoformat(),
            timeframe=frame,
            feed=feed,
            limit=10000,
            sort="asc",
            adjustment="raw",
            asof="-",
        )
        while True:
            body, _ = sources.get(frame + "_" + feed, BASE + "/v2/stocks/bars", params)
            data = json.loads(body)
            for symbol, tape in data["bars"].items():
                output.setdefault(symbol, []).extend(tape)
            if not data.get("next_page_token"):
                break
            params["page_token"] = data["next_page_token"]
    return output


def liquidity(tape, day):
    previous = [bar for bar in tape if utc(bar["t"]).astimezone(NY).date() < day][-20:]
    if len(previous) < 15:
        return None
    return dict(
        previous_close=previous[-1]["c"],
        median_dollar_volume=round(median(b["v"] * b["vw"] for b in previous), 2),
        sessions=len(previous),
        last_session=str(utc(previous[-1]["t"]).astimezone(NY).date()),
    )


def first_window(decision, opening):
    minute = decision.replace(second=0, microsecond=0)
    return max(opening, minute if decision == minute else minute + MINUTE)


def check_window(event, tape, spy, opening, closing, through):
    start = first_window(utc(event["first_classified"]), opening)
    stop = start + 5 * MINUTE
    if start.date() != opening.date() or stop > closing or stop > through:
        return dict(state="awaiting_first_window")

    def movement(rows):
        selected = [rows.get(start + i * MINUTE) for i in range(5)]
        if not all(selected):
            return None
        return selected[-1]["c"] / selected[0]["o"] - 1

    issuer, market = movement(tape), movement(spy)
    if issuer is None or market is None:
        return dict(
            state="incomplete_first_window",
            start=start.isoformat(),
            end=stop.isoformat(),
        )
    side = event["direction"]
    ok = side * issuer > 0 and side * (issuer - market) >= 0.002
    return dict(
        state="confirmed" if ok else "unconfirmed",
        start=start.isoformat(),
        end=stop.isoformat(),
        issuer_return=issuer,
        spy_return=market,
        excess_return=issuer - market,
        last_close=tape[stop - MINUTE]["c"],
    )


def timely_for_intraday(event, opening):
    seen, published = utc(event["first_classified"]), utc(event["published"])
    if published < opening:
        return seen <= opening + 30 * MINUTE
    return timedelta(0) <= seen - published <= 60 * MINUTE


def issuer_selection(events, now):
    confirmed = [
        e
        for e in events
        if e["review"]["state"] == "confirmed"
        and e["timely_for_intraday"]
        and timedelta(0) <= now - utc(e["review"]["end"]) <= 10 * MINUTE
    ]
    if not confirmed:
        return None
    directions = {
        e["direction"]
        for e in events
        if e["direction"]
        and timedelta(0) <= now - utc(e["first_classified"]) <= 60 * MINUTE
    }
    if len(directions) != 1 or len({e["direction"] for e in confirmed}) != 1:
        return None
    strongest = max(confirmed, key=lambda e: abs(e["review"]["excess_return"]))
    return dict(
        symbol=strongest["symbol"],
        direction=strongest["direction"],
        event_type=strongest["event_type"],
        source=strongest["source"],
        event_id=strongest["id"],
        price_window_end=strongest["review"]["end"],
        excess_return=strongest["review"]["excess_return"],
    )


def run(archive, filings, pages, refresh_filings=False):
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (archive / ".run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return observe(archive, filings, pages, refresh_filings)


def observe(archive, filings, pages, refresh_filings):
    from scheduled_610_capture import calendar_window

    cutoff = stamp()
    local = cutoff.astimezone(NY)
    bounds = calendar_window(archive, local.date())
    if not bounds or not bounds[0] <= cutoff <= bounds[1]:
        return None
    opening = datetime.combine(local.date(), time(9, 30), NY).astimezone(UTC)
    closing = bounds[1] - timedelta(hours=4)
    sessions = json.loads((archive / "xnys_calendar.json").read_bytes())["sessions"]
    previous_session = max(day for day in sessions if day < local.date().isoformat())
    since = utc(sessions[previous_session][1]) - timedelta(hours=4)
    if (
        refresh_filings
        and filings
        and (
            not filings.exists()
            or cutoff - utc(json.loads(filings.read_bytes())["captured_at_utc"])
            >= timedelta(hours=1)
        )
    ):
        from collect_issuer_evidence import CIKS, collect

        collect(filings.parent, list(CIKS))
        cutoff = stamp()
    sources = Sources(*credential_pair(), archive)
    directory_corrections = []
    names = directory(
        {
            n: sources.get(n, DIRECTORY + n + ".txt")[0]
            for n in ("nasdaqlisted", "otherlisted")
        },
        as_of=local.date(),
        corrections=directory_corrections,
    )
    active_body, active_received = sources.get(
        "most_active",
        BASE + "/v1beta1/screener/stocks/most-actives",
        {"by": "trades", "top": 50},
    )
    active = json.loads(active_body)
    active_current = (
        utc(active["last_updated"]).astimezone(NY).date() == local.date()
        and timedelta(0) <= active_received - utc(active["last_updated"]) <= 10 * MINUTE
    )
    ranks = (
        {
            v["symbol"]: i + 1
            for i, v in enumerate(active["most_actives"])
            if v["symbol"] in names
        }
        if active_current
        else {}
    )
    # Bounded vendor coverage is explicit; include previously captured items even if paged out later.
    news, latest_page = latest_news(sources, since, cutoff, pages)
    fundamentals, official, filing_state = official_context(filings, since, cutoff)
    day_dir = archive / local.date().isoformat()
    day_dir.mkdir(exist_ok=True)
    with sqlite3.connect(archive / "events.sqlite") as db:
        history = news_history(
            db,
            sources,
            str(local.date()),
            since,
            cutoff,
            names,
            latest_page,
            news + official,
            pages,
        )
        observations = db.execute(
            "SELECT payload FROM session_events WHERE day IN (?,?)",
            (previous_session, str(local.date())),
        )
        all_events = [
            e
            for (payload,) in observations
            if since <= utc((e := json.loads(payload))["published"]) <= cutoff
        ]
    # Track revisions separately and use the most recent observed version of each story/issuer.
    versions = {}
    for e in all_events:
        key = (e["symbol"], e["id"])
        if key not in versions or (utc(e["version"]), utc(e["first_classified"])) > (
            utc(versions[key]["version"]),
            utc(versions[key]["first_classified"]),
        ):
            versions[key] = e
    by_stock = {}
    for e in versions.values():
        by_stock.setdefault(e["symbol"], []).append(e)
    symbols = sorted((set(by_stock) | set(ranks) | set(fundamentals)) & names.keys())
    daily = bars(
        sources,
        symbols,
        opening - timedelta(days=36),
        datetime.combine(local.date(), time.min, NY) - MINUTE,
        "1Day",
        "sip",
    )
    previous = {s: liquidity(tape, local.date()) for s, tape in daily.items()}
    eligible = {
        s
        for s, v in previous.items()
        if v
        and v["last_session"] == previous_session
        and v["previous_close"] >= 5
        and v["median_dollar_volume"] >= 20_000_000
    }
    focus = {s for s in eligible if any(e["direction"] for e in by_stock.get(s, []))}
    through = min(stamp().replace(second=0, microsecond=0), closing)
    intraday = (
        bars(sources, sorted(focus | {"SPY"}), opening, through - MINUTE, "1Min", "iex")
        if focus and through > opening
        else {}
    )
    tapes = {s: {utc(r["t"]): r for r in tape} for s, tape in intraday.items()}
    # Delayed consolidated bars are an audit of the same frozen window. They never enter
    # the current decision shortlist.
    sip_through = min(stamp().replace(second=0, microsecond=0) - 16 * MINUTE, closing)
    audit_due = sorted(
        s
        for s in focus
        if any(
            e["direction"]
            and first_window(utc(e["first_classified"]), opening) + 5 * MINUTE
            <= sip_through
            for e in by_stock[s]
        )
    )
    consolidated = {}
    audit_status = "no_due_window"
    if audit_due and sip_through > opening:
        try:
            audit = bars(
                sources,
                sorted(set(audit_due) | {"SPY"}),
                opening,
                sip_through - MINUTE,
                "1Min",
                "sip",
            )
            consolidated = {
                s: {utc(b["t"]): b for b in tape} for s, tape in audit.items()
            }
            audit_status = "available"
        except requests.RequestException:
            audit_status = "unavailable"
    rows = []
    for s in symbols:
        examined = []
        for event in by_stock.get(s, []):
            review = {"state": "no_direction"}
            if event["direction"] and s in eligible:
                review = check_window(
                    event,
                    tapes.get(s, {}),
                    tapes.get("SPY", {}),
                    opening,
                    closing,
                    through,
                )
                if review.get("last_close", 5) < 5:
                    review["state"] = "price_below_floor"
            elif event["direction"]:
                review = {"state": "outside_liquidity_or_price_screen"}
            audit_review = None
            if event["direction"] and s in consolidated and s in audit_due:
                audit_review = check_window(
                    event,
                    consolidated[s],
                    consolidated.get("SPY", {}),
                    opening,
                    closing,
                    sip_through,
                )
            examined.append(
                {
                    **event,
                    "timely_for_intraday": timely_for_intraday(event, opening),
                    "review": review,
                    "delayed_consolidated_review": audit_review,
                }
            )
        firm = fundamentals.get(s)
        rows.append(
            dict(
                symbol=s,
                security=names[s],
                active_rank=ranks.get(s),
                liquidity=previous.get(s),
                eligible=s in eligible,
                events=examined,
                financial_context=firm,
            )
        )
    end = stamp()
    shortlist = sorted(
        filter(None, (issuer_selection(r["events"], end) for r in rows)),
        key=lambda r: (-abs(r["excess_return"]), r["symbol"]),
    )
    summary = dict(
        started_at=cutoff.isoformat(),
        news_start=since.isoformat(),
        delayed_consolidated_status=audit_status,
        shortlist=shortlist,
        completed_at=end.isoformat(),
        directory_common_equities=len(names),
        directory_corrections=directory_corrections,
        active_snapshot_current=active_current,
        active_updated=active["last_updated"],
        eligible_active_symbols=len(ranks),
        news_pages_complete=not bool(latest_page["token"]),
        news_history=history,
        latest_news_query_symbol_mentions=len(news),
        official_context=filing_state,
        verified_filing_count=sum(bool(v.get("filing")) for v in fundamentals.values()),
        candidate_symbols=len(rows),
        liquid_symbols=len(eligible),
        event_types=dict(Counter(e["event_type"] for v in rows for e in v["events"])),
        reviews=dict(Counter(e["review"]["state"] for v in rows for e in v["events"])),
        data=sources.logs,
    )
    result = dict(summary=summary, stocks=rows)
    write_compressed(
        day_dir / (end.strftime("%H%M%S%f") + ".json.gz"),
        json.dumps(result, allow_nan=False, separators=(",", ":")).encode(),
    )
    atomic_json(archive / "latest.json", result)
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    p.add_argument(
        "--filings", type=Path, default=DEFAULT_ARCHIVE.parent / "sources/latest.json"
    )
    p.add_argument("--refresh-filings", action="store_true")
    p.add_argument("--pages", default=8, type=int, choices=range(1, 31))
    args = p.parse_args()
    result = run(args.archive, args.filings, args.pages, args.refresh_filings)
    print(
        json.dumps({k: v for k, v in (result or {}).items() if k != "data"}), flush=True
    )
    if result is not None:
        from score_discovered_events import record_and_score

        shadow = record_and_score(args.archive)
        print(
            json.dumps(
                {
                    "forward_tracking": {
                        key: shadow[key]
                        for key in (
                            "status",
                            "activated_at",
                            "registrations",
                            "scored_outcomes",
                            "latest_reason",
                        )
                    }
                }
            )
        )

        from observe_primary_disclosures import run as observe_primary_disclosures

        observed = observe_primary_disclosures(args.archive, args.filings)
        if observed:
            print(
                json.dumps(
                    {
                        "primary_disclosures": {
                            key: observed[key]
                            for key in (
                                "registrations",
                                "scored_outcomes",
                                "latest_reason",
                            )
                        }
                    }
                )
            )
