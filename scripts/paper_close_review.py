"""Archive official paper closing equity and dated forward-news outcomes in a private local ledger."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import time

from scheduled_610_capture import NY, UTC, atomic_json, credential_pair, instant

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = Path.home() / "Library/Application Support/QuantAI/paper-close-review"
LABEL = "com.quantai.paper-close-review"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
SHADOW = SUPPORT.parent / "market-discovery/archive"
SOURCES = {"news": SHADOW / "shadow/latest.json",
           "primary_disclosures": SHADOW / "primary-disclosures/shadow/latest.json"}


def broker_get(resource, pair, params=None):
    import requests

    response = requests.get("https://paper-api.alpaca.markets/v2/" + resource,
                            headers={"APCA-API-KEY-ID": pair[0], "APCA-API-SECRET-KEY": pair[1]},
                            params=params, timeout=25, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"Paper broker GET {resource} HTTP {response.status_code}")
    return response.json()


def sessions(begin, end):
    import exchange_calendars as xcals

    cal = xcals.get_calendar("XNYS", start=begin.isoformat(), end=(end + timedelta(days=2)).isoformat())
    return {d.date().isoformat(): cal.session_close(d).to_pydatetime() for d in cal.sessions}


def equity_series(raw):
    timestamps, equity = raw["timestamp"], raw["equity"]
    if raw["timeframe"] != "1D" or len(timestamps) != len(equity):
        raise ValueError("Invalid daily equity series")
    values, seen = {}, set()
    for stamp, value in zip(timestamps, equity):
        day = datetime.fromtimestamp(stamp, NY).date().isoformat()
        if day in seen:
            raise ValueError("Duplicate equity date")
        seen.add(day)
        if value is not None:
            mark = Decimal(str(value))
            if not mark.is_finite():
                raise ValueError("Invalid equity mark")
            values[day] = mark
    return values


def shadow_day(source, day, close):
    if instant(source["activated_at"]) >= close:
        return {"state": "before_shadow_activation"}
    rows = [r for r in source["observations"] if r["session"] == day]
    if not rows:
        state = "no_registration_in_ledger" if instant(source["checked_at"]) >= close else "awaiting_collector"
        return {"state": state, "registrations": 0}
    records = []
    for row in rows:
        registered = instant(row["registered_at"])
        if not instant(source["activated_at"]) <= registered < instant(row["entry"]) < close:
            raise ValueError("Invalid prospective registration")
        if registered.astimezone(NY).date().isoformat() != day:
            raise ValueError("Shadow session mismatch")
        marks = {code: {k: result[k] for k in ("state", "returns", "checked_at") if k in result}
                 for code, result in row["outcomes"].items()}
        records.append({"symbol": row["symbol"], "registered_at": row["registered_at"],
                        "entry": row["entry"], "direction": row["direction"], "outcomes": marks})
    return {"state": "registered", "registrations": len(records), "observations": records}


def awaiting_settlement(record):
    return record["equity_change_usd"] is None or any(
        source["state"] == "awaiting_collector" or any(
            mark["state"] in {"awaiting_sip", "missing_minute", "source_unavailable"}
            for event in source.get("observations", []) for mark in event["outcomes"].values()
        ) for source in record["news_shadow"].values())


def read_history(pair, begin, today):
    # Bound requests for recovery after prolonged sleep. Overlapping chunks are unnecessary.
    marks, receipts = {}, []
    while begin <= today:
        end = min(today, begin + timedelta(days=59))
        raw = broker_get("account/portfolio/history", pair, {
            "start": datetime.combine(begin, datetime.min.time(), NY).isoformat(),
            "end": datetime.combine(end, datetime.max.time().replace(microsecond=0), NY).isoformat(),
            "timeframe": "1D",
        })
        marks.update(equity_series(raw))
        body = json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        receipts.append({"from": begin.isoformat(), "through": end.isoformat(), "timeframe": "1D",
                         "canonical_json_sha256": sha256(body).hexdigest()})
        begin = end + timedelta(days=1)
    return marks, receipts


def tick(scheduled=False):
    config = json.loads((SUPPORT / "installation.json").read_bytes())
    pair = credential_pair()
    if sha256(pair[0].encode()).hexdigest() != config["key_fingerprint"]:
        raise ValueError("Paper account credential changed; verify identity and reinstall")
    with (SUPPORT / "worker.lock").open("a") as lock, closing(sqlite3.connect(SUPPORT / "review.sqlite3")) as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db.execute("""CREATE TABLE IF NOT EXISTS revisions(
            day TEXT, version INTEGER, recorded_utc TEXT, pending INTEGER, payload TEXT, provenance TEXT,
            PRIMARY KEY(day, version))""")
        latest = dict()
        for day, version, pending, payload in db.execute("""
                SELECT r.day,r.version,r.pending,r.payload FROM revisions r
                JOIN (SELECT day, MAX(version) AS version FROM revisions GROUP BY day) USING(day,version)"""):
            latest[day] = (version, pending, payload)
        today = datetime.now(NY).date()
        first = max(latest, default=config["first_session"])
        # Earlier workers considered a retryable missing minute final. Recheck prior
        # payloads too, so an old pending flag cannot cut off catch-up after downtime.
        pending = [d for d, row in latest.items() if row[1] or awaiting_settlement(json.loads(row[2]))]
        start_day = min([first, *pending])
        begin = datetime.fromisoformat(start_day).date() - timedelta(days=12)
        cash, receipts = read_history(pair, begin, today)
        shadow, evidence = {}, {"paper_portfolio_history": receipts}
        for name, path in SOURCES.items():
            raw = path.read_bytes()
            shadow[name] = json.loads(raw)
            evidence[name] = {"policy": shadow[name]["policy"], "source_checked_at": shadow[name]["checked_at"],
                              "source_sha256": sha256(raw).hexdigest()}
        now = datetime.now(UTC)
        calendar = sessions(begin, today)
        dates = sorted(calendar)
        due = [d for d in dates if d >= config["first_session"] and calendar[d] <= now]
        for d in due:
            idx = dates.index(d)
            if idx == 0:
                continue  # This boundary lacks the prior scheduled session in this request.
            previous = dates[idx - 1]
            value, prior = cash.get(d), cash.get(previous)
            news = {k: shadow_day(v, d, calendar[d]) for k, v in shadow.items()}
            record = {"session": d, "scheduled_close": calendar[d].isoformat(),
                      "official_equity_usd": str(value) if value is not None else None,
                      "prior_session": previous, "prior_equity_usd": str(prior) if prior is not None else None,
                      "equity_change_usd": str(value - prior) if value is not None and prior is not None else None,
                      "news_shadow": news}
            # A previously returned official day cannot disappear during a transient upstream delay.
            if d in latest:
                old_record = json.loads(latest[d][2])
                if ((value is None and old_record["official_equity_usd"] is not None)
                        or (prior is None and old_record["prior_equity_usd"] is not None)):
                    raise ValueError("Previously observed official session is missing from broker response")
            encoded = json.dumps(record, allow_nan=False, sort_keys=True)
            previous_version, previous_pending, previous_record = latest.get(d, (0, 0, None))
            unfinished = awaiting_settlement(record)
            if encoded != previous_record or unfinished != previous_pending:
                db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?)",
                           (d, previous_version + 1, now.isoformat(), int(unfinished), encoded, json.dumps(evidence)))
        db.commit()
        found = db.execute("SELECT day,payload FROM revisions ORDER BY day DESC,version DESC LIMIT 1").fetchone()
        if found is None:
            raise ValueError("No eligible session for close review")
        latest_day = json.loads(found[1])
        atomic_json(SUPPORT / "status.json", {"checked_at": now.isoformat(), "worker": str(Path(__file__).resolve()),
                    "expected_latest_close": due[-1], "latest": latest_day, "sources": evidence,
                    "measure": "Official 1D equity change includes external cash flows; news returns are hypothetical."})
        if scheduled:
            atomic_json(SUPPORT / "scheduled_tick.json", {
                "worker": str(Path(__file__).resolve()), "checked_at": now.isoformat()})


def ensure_scheduled(worker):
    service = f"{DOMAIN}/{LABEL}"
    deadline = time.monotonic() + 90
    stable = None
    while time.monotonic() < deadline:
        status = subprocess.run(["/bin/launchctl", "print", service], capture_output=True, text=True)
        if status.returncode:
            stable = None
            subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)], capture_output=True)
        elif str(worker) in status.stdout:
            heartbeat = SUPPORT / "scheduled_tick.json"
            if heartbeat.exists() and json.loads(heartbeat.read_bytes()).get("worker") == str(worker):
                stable = time.monotonic() if stable is None else stable
                if time.monotonic() - stable >= 20:
                    return
        time.sleep(1)
    raise RuntimeError("Scheduled worker has no verified persistent launchd registration and heartbeat")


def install():
    from dotenv import dotenv_values

    sys.path.insert(0, str(ROOT / "backend"))
    from app.broker.credentials import resolve_trading_credentials

    active = resolve_trading_credentials({**dotenv_values(ROOT / "backend/.env"), **os.environ})
    pair = credential_pair()
    if not active or not active.is_paper or pair != (active.key, active.secret):
        raise ValueError("Keychain identity does not match project's paper account")
    identity = sha256(broker_get("account", pair)["id"].encode()).hexdigest()
    SUPPORT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (SUPPORT / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = SUPPORT / "installation.json"
        old = json.loads(config.read_bytes()) if config.exists() else {}
        if old and old["account_fingerprint"] != identity:
            raise ValueError("Existing private archive belongs to a different paper account")
        now = datetime.now(UTC)
        today = now.astimezone(NY).date()
        prior = max(d for d, close in sessions(today - timedelta(days=12), today).items() if close <= now)
        files = {p: (ROOT / "scripts" / p).read_bytes() for p in ("paper_close_review.py", "scheduled_610_capture.py")}
        revision = sha256(b"".join(files.values())).hexdigest()
        release = SUPPORT / "releases" / revision
        release.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, body in files.items():
            target = release / name
            if not target.exists():
                target.write_bytes(body)
            if target.read_bytes() != body:
                raise ValueError("Installed source digest mismatch")
        python = SUPPORT.parent / "financial-sentiment/python/bin/python"
        worker = release / "paper_close_review.py"
        new = plistlib.dumps(dict(Label=LABEL, ProgramArguments=[str(python), "-B", str(worker), "--scheduled"],
                                  WorkingDirectory=str(SUPPORT), RunAtLoad=True, StartInterval=1800,
                                  ProcessType="Background", Umask=0o077,
                                  StandardOutPath=str(SUPPORT/"stdout.log"), StandardErrorPath=str(SUPPORT/"stderr.log")))
        atomic_json(config, {"first_session": old.get("first_session", prior), "account_fingerprint": identity,
                            "key_fingerprint": sha256(pair[0].encode()).hexdigest(), "release": revision,
                            "installed_at_utc": old.get("installed_at_utc", now.isoformat())})
        # Run once in the installed interpreter and directory before touching launchd.
        subprocess.run([str(python), "-B", str(worker)], cwd=SUPPORT, check=True)
        changed = not PLIST.exists() or PLIST.read_bytes() != new
        loaded = subprocess.run(["/bin/launchctl", "print", f"{DOMAIN}/{LABEL}"], capture_output=True).returncode == 0
        if changed:
            if loaded:
                subprocess.run(["/bin/launchctl", "bootout", f"{DOMAIN}/{LABEL}"], check=True)
                loaded = False
            PLIST.parent.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as tmp:
                tmp.write(new)
            os.replace(tmp.name, PLIST)
        ensure_scheduled(worker)
        print(f"Installed {LABEL}; {SUPPORT / 'review.sqlite3'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.install:
        install()
    else:
        tick(scheduled=args.scheduled)
