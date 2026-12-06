"""Forward-only minute-mark returns for the discovery shortlist. No broker operations."""

import argparse
import fcntl
import gzip
import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from subprocess import SubprocessError

import requests
from discover_issuer_events import (
    DEFAULT_ARCHIVE,
    MINUTE,
    NY,
    Sources,
    bars,
    stamp,
    utc,
)
from scheduled_610_capture import atomic_json, calendar_window, credential_pair

POLICY = "forward_discovery_sip_v1"
FROZEN = "2026-12-01T15:36:39Z"
DISCLOSURE_POLICY = "primary_disclosure_price_response_v1"
POLICY_FREEZE = {POLICY: FROZEN, DISCLOSURE_POLICY: "2026-12-01T16:05:03+00:00"}
SIP_DELAY = 16 * MINUTE
HORIZONS = {"same_day": 0, "one_overnight": 1, "three_overnights": 3}
MISSING_FINAL_AFTER = timedelta(days=1)


def future_minute(t):
    return t.replace(second=0, microsecond=0) + MINUTE


def info(db, key):
    return db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0]


def initialize(db, now, policy=POLICY):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts(
            session TEXT, identity TEXT, seen TEXT, result TEXT, PRIMARY KEY(session,identity));
        CREATE TABLE IF NOT EXISTS observations(
            session TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outcomes(
            session TEXT, code TEXT, state TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(session,code));
    """)
    with db:
        for key, value in (("policy", policy), ("activated_at", now.isoformat())):
            db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, value))
    if info(db, "policy") != policy:
        raise ValueError("Shadow archive policy mismatch")
    return utc(info(db, "activated_at"))


def schedule(archive, day):
    bounds = calendar_window(archive, day)
    if not bounds:
        return None
    opening = datetime.combine(day, time(9, 30), NY).astimezone(UTC)
    cache = json.loads((archive / "xnys_calendar.json").read_bytes())
    dates = sorted(d for d in cache["sessions"] if d >= day.isoformat())
    if len(dates) < 4:
        # Refresh around a later date if the old rolling calendar ends this week.
        calendar_window(archive, day + timedelta(days=14))
        cache = json.loads((archive / "xnys_calendar.json").read_bytes())
        dates = sorted(d for d in cache["sessions"] if d >= day.isoformat())
    exits = {
        code: utc(cache["sessions"][dates[offset]][1]) - timedelta(hours=4) - MINUTE
        for code, offset in HORIZONS.items()
    }
    return bounds, opening, exits


def read_snapshot(path):
    with path.open("rb") as f:
        body = f.read()
        written = datetime.fromtimestamp(os.fstat(f.fileno()).st_mtime_ns / 1e9, UTC)
    return json.loads(body), written, sha256(body).hexdigest()


def top_item(report):
    shortlist = report["summary"]["shortlist"]
    return shortlist[0] if shortlist else None


def opportunity_key(top):
    return json.dumps(
        [top["symbol"], top["event_id"], top["direction"], top["price_window_end"]],
        separators=(",", ":"),
    )


def confirmed_event(report, top):
    for stock in report["stocks"]:
        if stock["symbol"] != top["symbol"] or not stock["eligible"]:
            continue
        for event in stock["events"]:
            review = event["review"]
            if (
                event["id"] == top["event_id"]
                and event["direction"] == top["direction"]
                and event.get("timely_for_intraday")
                and review["state"] == "confirmed"
                and review["end"] == top["price_window_end"]
            ):
                return event
    return None


def missed_prior_offer(archive, day, top, completed, observed):
    directory = archive / day
    if not directory.exists():
        return False
    oldest = utc(top["price_window_end"]).strftime("%H%M%S%f")
    current_file = completed.strftime("%H%M%S%f")
    for path in sorted(directory.glob("*.json.gz"), reverse=True):
        key = path.name.removesuffix(".json.gz")
        if key < oldest:
            break
        if key >= current_file:
            continue
        with gzip.open(path, "rt") as f:
            prior_report = json.load(f)
        previous = top_item(prior_report)
        prior_decision = utc(prior_report["summary"]["completed_at"])
        if (
            previous
            and opportunity_key(previous) == opportunity_key(top)
            and future_minute(prior_decision) <= observed
        ):
            return True
    return False


def register(db, archive, activation, opening, exits, clock):
    current = clock()
    day = current.astimezone(NY).date().isoformat()
    if db.execute("SELECT 1 FROM observations WHERE session=?", (day,)).fetchone():
        return "session_already_registered"
    path = archive / "latest.json"
    if not path.exists():
        return "no_discovery_snapshot"
    report, written, checksum = read_snapshot(path)
    completed = utc(report["summary"]["completed_at"])
    if completed.astimezone(NY).date().isoformat() != day:
        return "snapshot_from_another_day"
    top = top_item(report)
    if not top:
        return "empty_shortlist"
    event = confirmed_event(report, top)
    if (
        not event
        or type(top["direction"]) is not int
        or top["direction"] not in (-1, 1)
    ):
        return "unconfirmed_top_candidate"
    window_end = utc(top["price_window_end"])
    if min(completed, written, window_end) < activation:
        return "opportunity_precedes_activation"
    price_entry = max(opening, future_minute(max(completed, written)))
    if price_entry > exits["same_day"]:
        return "no_future_regular_minute"
    observed = clock()
    if not (
        utc(event["first_classified"]) <= window_end <= completed <= observed
        and written <= observed
        and observed - window_end <= 10 * MINUTE
    ):
        return "stale_or_invalid_clock"
    key = opportunity_key(top)
    if db.execute(
        "SELECT 1 FROM attempts WHERE session=? AND identity=?", (day, key)
    ).fetchone():
        return "previously_seen_opportunity"
    if observed >= price_entry or missed_prior_offer(
        archive, day, top, completed, observed
    ):
        with db:
            db.execute(
                "INSERT INTO attempts VALUES (?,?,?,?)",
                (day, key, observed.isoformat(), "missed"),
            )
        return "missed_original_entry"
    # Commit the intent durably BEFORE taking the actual registration timestamp. A crash
    # between these writes conservatively discards this opportunity on restart.
    with db:
        db.execute(
            "INSERT INTO attempts VALUES (?,?,?,?)",
            (day, key, observed.isoformat(), "intent_committed"),
        )
    registered = clock()
    if not max(written, observed) <= registered < price_entry:
        with db:
            db.execute(
                "UPDATE attempts SET result='missed' WHERE session=? AND identity=?",
                (day, key),
            )
        return "missed_during_registration"
    observation = {
        "session": day,
        "symbol": top["symbol"],
        "direction": top["direction"],
        "event_id": top["event_id"],
        "event_type": top["event_type"],
        "identity": event["identity"],
        "confirmation_feed": "iex",
        "source_first_classified": event["first_classified"],
        "price_window_end": top["price_window_end"],
        "snapshot_completed": completed.isoformat(),
        "snapshot_written": written.isoformat(),
        "snapshot_sha256": checksum,
        "registered_at": registered.isoformat(),
        "entry": price_entry.isoformat(),
        "exits": {code: t.isoformat() for code, t in exits.items()},
    }
    with db:
        db.execute(
            "INSERT INTO observations VALUES (?,?)", (day, json.dumps(observation))
        )
        db.execute(
            "UPDATE attempts SET result='registered' WHERE session=? AND identity=?",
            (day, key),
        )
        for code in ("entry", *HORIZONS):
            db.execute(
                "INSERT INTO outcomes VALUES (?,?,'awaiting_sip','{}')", (day, code)
            )
    return "registered"


class SplitSources(Sources):
    """Use discoverer's paged SIP bar reader while pinning the requested adjustment."""

    def __init__(self, key, secret, folder):
        super().__init__(key, secret, folder)
        self.adjustment = "raw"

    def get(self, label, url, params=None):
        return super().get(label, url, {**params, "adjustment": self.adjustment})


def minute_reader(folder):
    source = None
    cache = {}

    def read(symbol, moment, adjustment):
        nonlocal source
        key = (symbol, moment, adjustment)
        if key not in cache:
            if source is None:
                source = SplitSources(*credential_pair(), folder)
            source.adjustment = adjustment
            start_log = len(source.logs)
            tape = bars(
                source,
                [symbol, "SPY"],
                moment,
                moment + MINUTE - timedelta(seconds=1),
                "1Min",
                "sip",
            )
            prices = {}
            for ticker in (symbol, "SPY"):
                exact = [b for b in tape.get(ticker, []) if utc(b["t"]) == moment]
                if len(exact) == 1 and all(
                    type(exact[0].get(k)) in (int, float)
                    and math.isfinite(exact[0][k])
                    and exact[0][k] > 0
                    for k in ("o", "c", "v")
                ):
                    prices[ticker] = {f: exact[0][f] for f in ("o", "c")}
            cache[key] = {
                "prices": prices,
                "evidence": [
                    {"received_at": l["received_at"], "sha256": l["sha256"]}
                    for l in source.logs[start_log:]
                ],
            }
        return cache[key]

    return read


def roundtrip(direction, opening, closing, bps):
    multiple = closing / opening
    return direction * (multiple - 1) - bps / 10_000 * (1 + multiple)


def evaluate(observation, code, now, read):
    entry = utc(observation["entry"])
    target = entry if code == "entry" else utc(observation["exits"][code])
    if now < target + MINUTE + SIP_DELAY:
        return "awaiting_sip", {}
    symbol = observation["symbol"]
    side = observation["direction"]
    if code == "entry":
        mark = read(symbol, entry, "raw")
        if {"SPY", symbol} <= mark["prices"].keys():
            return "observed", dict(
                minute=entry.isoformat(), basis="raw_sip_open", **mark
            )
        samples = {"entry": mark}
    else:
        # Use one adjustment basis at valuation time across nights, including splits.
        basis = "raw" if code == "same_day" else "split"
        first, last = read(symbol, entry, basis), read(symbol, target, basis)
        samples = {"entry": first, "exit": last}
        if all({"SPY", symbol} <= x["prices"].keys() for x in samples.values()):
            figures = {}
            for bps in (5, 15):
                root, stop = first["prices"], last["prices"]
                stock = roundtrip(side, root[symbol]["o"], stop[symbol]["c"], bps)
                market = roundtrip(side, root["SPY"]["o"], stop["SPY"]["c"], bps)
                figures[bps] = {
                    "stock_net": stock,
                    "same_side_spy_net": market,
                    "excess": stock - market,
                    "long_spy_net": roundtrip(
                        1, root["SPY"]["o"], stop["SPY"]["c"], bps
                    ),
                }
            return "scored", {
                "entry": entry.isoformat(),
                "exit": target.isoformat(),
                "basis": basis,
                "samples": samples,
                "returns": figures,
            }
    missing = {
        leg: sorted({symbol, "SPY"} - sample["prices"].keys())
        for leg, sample in samples.items()
    }
    final = now >= target + MINUTE + MISSING_FINAL_AFTER
    return ("missing_minute_final" if final else "missing_minute"), {
        "missing": missing,
        "samples": samples,
    }


def comparisons(observations):
    results = {}
    for code in HORIZONS:
        rows = [
            o["outcomes"][code]["returns"]
            for o in observations
            if o["outcomes"][code]["state"] == "scored"
        ]
        results[code] = {}
        for bps in ("5", "15"):
            group = [r[bps] for r in rows]
            results[code][bps] = {
                "events": len(group),
                **{
                    f"mean_{k}": fmean(r[k] for r in group) if group else None
                    for k in (
                        "stock_net",
                        "same_side_spy_net",
                        "excess",
                        "long_spy_net",
                    )
                },
                "beat_same_side_spy": sum(r["excess"] > 0 for r in group),
            }
    return results


def record_and_score(
    archive=DEFAULT_ARCHIVE, *, clock=stamp, fetch_minute=None, policy=POLICY
):
    if policy not in POLICY_FREEZE:
        raise ValueError("Unknown forward research policy")
    archive = Path(archive)
    folder = archive / "shadow"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        (folder / ".lock").open("a") as lock,
        closing(sqlite3.connect(folder / "forward.sqlite")) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = clock()
        activation = initialize(db, current, policy)
        session = schedule(archive, current.astimezone(NY).date())
        active = bool(session and session[0][0] <= current <= session[0][1])
        reason = "outside_discovery_session"
        read = fetch_minute or minute_reader(folder)
        if active:
            try:
                reason = register(
                    db, archive, activation, session[1], session[2], clock
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                reason = f"unreadable_snapshot_{type(exc).__name__}"
            open_marks = db.execute(
                "SELECT o.session,o.code,r.payload FROM outcomes o JOIN observations r USING(session) "
                "WHERE o.state IN ('awaiting_sip','missing_minute','source_unavailable') ORDER BY o.session, o.code"
            ).fetchall()
            for day, code, record in open_marks:
                observation = json.loads(record)
                if code != "entry":
                    entry_state = db.execute(
                        "SELECT state FROM outcomes WHERE session=? AND code='entry'",
                        (day,),
                    ).fetchone()[0]
                    if entry_state == "missing_minute_final":
                        with db:
                            db.execute(
                                "UPDATE outcomes SET state='missing_minute_final',payload=? "
                                "WHERE session=? AND code=?",
                                (
                                    json.dumps({"missing": "raw_entry_minute"}),
                                    day,
                                    code,
                                ),
                            )
                        continue
                    if entry_state != "observed":
                        continue
                try:
                    state, value = evaluate(observation, code, clock(), read)
                except (
                    requests.RequestException,
                    OSError,
                    SubprocessError,
                    RuntimeError,
                    ValueError,
                    KeyError,
                    TypeError,
                ) as exc:
                    state, value = (
                        "source_unavailable",
                        {"error_type": type(exc).__name__},
                    )
                if state != "awaiting_sip":
                    value["checked_at"] = clock().isoformat()
                    with db:
                        db.execute(
                            "UPDATE outcomes SET state=?,payload=? WHERE session=? AND code=?",
                            (state, json.dumps(value, allow_nan=False), day, code),
                        )
        observations = []
        counts = {}
        for day, payload in db.execute(
            "SELECT session,payload FROM observations ORDER BY session"
        ):
            item = json.loads(payload)
            item["outcomes"] = {}
            for code, state, measured in db.execute(
                "SELECT code,state,payload FROM outcomes WHERE session=?", (day,)
            ):
                item["outcomes"][code] = {"state": state, **json.loads(measured)}
                counts[state] = counts.get(state, 0) + 1
            observations.append(item)
        summary = {
            "status": "observing" if active else "outside_session",
            "policy": policy,
            "policy_frozen_at": POLICY_FREEZE[policy],
            "activated_at": activation.isoformat(),
            "checked_at": clock().isoformat(),
            "registrations": len(observations),
            "scored_outcomes": counts.get("scored", 0),
            "latest_reason": reason,
            "states": counts,
        }
        atomic_json(
            folder / "latest.json",
            dict(
                **summary,
                observations=observations,
                equal_notional=comparisons(observations),
                unit="Equal entry notional per event; horizons may overlap. Price returns exclude dividends, financing, borrow and impact; no actual fills.",
            ),
        )
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    print(json.dumps(record_and_score(parser.parse_args().archive)))
