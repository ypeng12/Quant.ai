"""A read-only, one-shot XNYS headline capture worker for a local scheduler."""

import argparse
import base64
from datetime import date, datetime, time, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time as wall_clock
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
INTERVAL = 60
LABEL = "com.quantai.financial-sentiment"
SUPPORT = Path.home() / "Library/Application Support/QuantAI/financial-sentiment"


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def session_bounds(day, calendar):
    """Collect from 04:00 ET until four hours after that session's exchange close."""
    if not calendar.is_session(day.isoformat()):
        return None
    start = datetime.combine(day, time(4), NY)
    end = calendar.session_close(day.isoformat()).to_pydatetime() + timedelta(hours=4)
    return start.astimezone(UTC), end.astimezone(UTC)


def calendar_for(day):
    import exchange_calendars as xcals

    return xcals.get_calendar("XNYS", start=(day - timedelta(days=365)).isoformat(),
                              end=(day + timedelta(days=365)).isoformat())


def calendar_window(support, day, calendar=None):
    if calendar is not None:
        return session_bounds(day, calendar)
    path = support / "xnys_calendar.json"
    cached = json.loads(path.read_bytes()) if path.exists() else {}
    key = day.isoformat()
    if not cached.get("from", "9999") <= key <= cached.get("through", "0000"):
        calendar = calendar_for(day)
        sessions = {}
        for label in calendar.sessions:
            session_day = label.date()
            sessions[session_day.isoformat()] = [value.isoformat() for value in session_bounds(session_day, calendar)]
        cached = {"from": (day - timedelta(days=365)).isoformat(),
                  "through": (day + timedelta(days=365)).isoformat(), "sessions": sessions}
        atomic_json(path, cached)
    bounds = cached["sessions"].get(key)
    return tuple(map(instant, bounds)) if bounds else None


def atomic_json(path, data):
    import tempfile

    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as temp:
        try:
            json.dump(data, temp, allow_nan=False)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def credential_pair():
    # Store only this service's credential pair in the macOS login Keychain.
    proc = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", LABEL,
         "-a", str(os.getuid()), "-w"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=10, check=False,
    )
    if proc.returncode:
        raise RuntimeError("login_keychain_unavailable")
    values = json.loads(base64.b64decode(proc.stdout.strip(), validate=True))
    if not isinstance(values, list) or len(values) != 2 or not all(
        isinstance(value, str) and value for value in values
    ):
        raise ValueError("invalid_keychain_credential_pair")
    return tuple(values)


def latency(later, earlier):
    if not later or not earlier:
        return None
    try:
        seconds = (instant(later) - instant(earlier)).total_seconds()
    except (ValueError, TypeError):
        return None
    return seconds if seconds >= 0 else None


def collect(archive):
    import requests
    from capture_opening_sentiment import MODEL_REVISION, capture
    from observed_catalysts import classify_captured_run

    with requests.Session() as client:
        receipt = capture(archive, archive / "weights" / MODEL_REVISION,
                          credential_loader=credential_pair, session=client)
    facts = classify_captured_run(archive, archive / "runs" / receipt["run"],
                                  receipt["pages"], receipt["version_sha256"])
    versions = []
    for digest in receipt["version_sha256"]:
        score = json.loads((archive / "scores" / receipt["pipeline_sha256"] / (digest + ".json")).read_bytes())
        classification = json.loads((archive / "catalyst_classifications" / facts["pipeline_sha256"] /
                                     (digest + ".json")).read_bytes())
        received = score["actual_received_at"]
        versions.append({
            "version_sha256": digest, "symbols": score["symbols"], "status": score["status"],
            "source_created_at": score["created_at"], "source_updated_at": score["updated_at"],
            "first_received_at": score["actual_received_at"], "reviewed_at": score["reviewed_at"],
            "scored_at": score.get("scored_at"), "classified_at": classification["classified_at"],
            "publication_to_receipt_seconds": latency(received, score["created_at"]),
            "revision_to_receipt_seconds": latency(received, score["updated_at"]),
            "receipt_to_review_seconds": latency(score["reviewed_at"], received),
            "receipt_to_score_seconds": latency(score.get("scored_at"), received),
            "receipt_to_classifier_seconds": latency(classification["classified_at"], received),
        })
    return {"capture": receipt["run"], "pages": receipt["pages"],
            "pagination_complete": receipt["pagination_complete"],
            "tone_pipeline": receipt["pipeline_sha256"], "event_pipeline": facts["pipeline_sha256"],
            "newly_reviewed": receipt["newly_reviewed"], "versions": versions}


def collect_issuer(archive):
    from capture_issuer_rss import capture

    return capture(archive_root=archive / "issuer_rss")


COLLECTORS = {"issuer_rss": collect_issuer, "alpaca": collect}


def tick(support, now=None, *, collectors=None, calendar=None):
    now = now or datetime.now(UTC)
    day = now.astimezone(NY).date()
    local_hour = now.astimezone(NY).hour
    if day.weekday() >= 5 or not 4 <= local_hour <= 20:
        return 0
    bounds = calendar_window(support, day, calendar)
    if not bounds or not bounds[0] <= now < bounds[1]:
        return 0
    with (support / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        dest = support / "operations" / day.isoformat()
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        run = dest / (now.strftime("%H%M") + ".json")
        providers = (json.loads(run.read_bytes()).get("providers", {}) if run.exists() else {})
        collectors = COLLECTORS if collectors is None else collectors
        if all(providers.get(name, {}).get("state") == "complete" for name in collectors):
            return 0
        event = {"started_at": now.isoformat(), "session": day.isoformat(), "providers": providers}
        for name, observer in collectors.items():
            if providers.get(name, {}).get("state") == "complete":
                continue
            record = {"started_at": datetime.now(UTC).isoformat()}
            try:
                record["receipt"] = observer(support / "archive")
                record["state"] = "complete"
            except Exception as exc:
                # Keep source failures independent, and never log raw responses or credentials.
                record.update(state="failed", error_type=type(exc).__name__)
                if str(exc) == "login_keychain_unavailable" or str(exc).startswith("News GET returned HTTP "):
                    record["failure"] = str(exc)
            record["finished_at"] = datetime.now(UTC).isoformat()
            providers[name] = record
        event["state"] = "complete" if all(p["state"] == "complete" for p in providers.values()) else "failed"
        event["finished_at"] = datetime.now(UTC).isoformat()
        atomic_json(run, event)
        atomic_json(support / "last_attempt.json", event)
        return 0 if event["state"] == "complete" else 1


def observe(support):
    """Keep imports warm during a session. Sleep/wake never invents missing polls."""
    while True:
        now = datetime.now(UTC)
        local = now.astimezone(NY)
        if local.weekday() >= 5 or not 4 <= local.hour < 20:
            return
        bounds = calendar_window(support, local.date())
        if not bounds or not bounds[0] <= now < bounds[1]:
            return
        tick(support, now)
        # A slow poll can finish in a later minute. Collect that current minute
        # immediately, while missed historical slots remain visible in health.
        completed = datetime.now(UTC)
        if completed.replace(second=0, microsecond=0) == now.replace(second=0, microsecond=0):
            next_minute = completed.replace(second=0, microsecond=0) + timedelta(minutes=1)
            wall_clock.sleep(max(0.0, (next_minute - completed).total_seconds()))


def health(support, *, now=None, calendar=None, day=None):
    now = now or datetime.now(UTC)
    day = day or now.astimezone(NY).date()
    installed = instant(json.loads((support / "installation.json").read_bytes())["installed_at"])
    bounds = calendar_window(support, day, calendar)
    records = sorted((support / "operations" / day.isoformat()).glob("*.json"))
    records = [json.loads(path.read_bytes()) for path in records]
    complete = [record for record in records if record["state"] == "complete"]
    covered = {instant(r["started_at"]).astimezone(UTC).replace(second=0, microsecond=0) for r in complete}
    missing = []
    if bounds:
        begin = max(bounds[0], installed.replace(second=0, microsecond=0))
        # Allow a one-minute completion grace; an in-flight HTTP/model call isn't a miss.
        end = min(bounds[1], now.replace(second=0, microsecond=0) - timedelta(minutes=1))
        while begin < end:
            if begin not in covered:
                if missing and missing[-1][1] == begin:
                    missing[-1][1] += timedelta(minutes=1)
                else:
                    missing.append([begin, begin + timedelta(minutes=1)])
            begin += timedelta(minutes=1)
    in_session = bool(bounds and bounds[0] <= now < bounds[1])
    failed = [r for r in records if r["state"] == "failed"]
    latest = complete[-1] if complete else None
    stale = in_session and (not latest or (now - instant(latest["finished_at"])).total_seconds() > 2 * INTERVAL)
    return {
        "session": day.isoformat(), "window_utc": [v.isoformat() for v in bounds] if bounds else None,
        "observed_at": now.isoformat(), "active_window": in_session, "stale_in_active_window": stale,
        "complete_ticks": len(complete), "failed_ticks": len(failed),
        "provider_ticks": {name: {
            state: sum(r.get("providers", {}).get(name, {}).get("state") == state for r in records)
            for state in ("complete", "failed")} for name in COLLECTORS},
        "latest_failure": ({"started_at": failed[-1]["started_at"], "sources": {
            name: {k: v for k, v in rec.items() if k != "receipt"}
            for name, rec in failed[-1].get("providers", {}).items() if rec["state"] == "failed"}}
            if failed else None),
        "last_success_at": latest["finished_at"] if latest else None,
        "missing_completed_minutes": int(sum((b - a).total_seconds() / 60 for a, b in missing)),
        "missing_intervals_utc": [[a.isoformat(), b.isoformat()] for a, b in missing],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["tick", "observe", "health"])
    parser.add_argument("--support", type=Path, default=SUPPORT)
    parser.add_argument("--date", type=date.fromisoformat, help="Session to inspect for health")
    args = parser.parse_args()
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    if args.action == "observe":
        sys.exit(observe(args.support))
    if args.action == "tick":
        sys.exit(tick(args.support))
    report = health(args.support, day=args.date)
    print(json.dumps(report, indent=2))
    sys.exit(int(report["stale_in_active_window"] or bool(report["failed_ticks"] or report["missing_completed_minutes"])))
