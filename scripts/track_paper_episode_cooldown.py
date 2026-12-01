"""Collect forward Paper trade evidence and replay the frozen per-symbol cooldown, using GET only."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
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
import time as clock

from research_episode_cooldown import NY, STRESS_RATE, ZERO, apply_cooldown, episodes_from_tape, money
from research_episode_cooldown import time as stamp
from scheduled_610_capture import atomic_json, credential_pair

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = Path.home() / "Library/Application Support/QuantAI/paper-episode-cooldown"
LABEL = "com.quantai.paper-episode-cooldown"
DOMAIN = f"gui/{os.getuid()}"
SERVICE = f"{DOMAIN}/{LABEL}"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
PROTOCOL = "episode_cooldown_protocol.json"
UTC = timezone.utc
REPORT = SUPPORT.parent / "paper-close-review/review.sqlite3"
FLOW = {"CSD", "CSW", "TRANS", "JNLC", "ACATC"}
CASH_ONLY = FLOW | {"FEE", "DIV", "INT", "DIVCGL", "DIVCGS", "DIVNRA", "DIVROC", "INTNRA"}


def broker_get(resource, pair, params=None):
    import requests

    response = requests.get(
        "https://paper-api.alpaca.markets/v2/" + resource,
        headers={"APCA-API-KEY-ID": pair[0], "APCA-API-SECRET-KEY": pair[1]},
        params=params,
        timeout=20,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise RuntimeError(f"Paper GET returned HTTP {response.status_code}")
    return response.json()


def dates(begin, end):
    while begin <= end:
        yield begin
        begin += timedelta(days=1)


def capture_utc_day(day, pair):
    # Alpaca "date" selects a UTC activity bucket. A fee's effective date can be earlier.
    params = {"date": day.isoformat(), "direction": "asc", "page_size": 100}
    activities = {}
    while True:
        page = broker_get("account/activities", pair, params)
        for row in page:
            if row["id"] in activities:
                raise ValueError("Repeated activity ID during pagination")
            keys = (
                "id",
                "activity_type",
                "transaction_time",
                "order_id",
                "qty",
                "price",
                "symbol",
                "side",
                "date",
                "net_amount",
            )
            activities[row["id"]] = {k: row[k] for k in keys if k in row}
        if len(page) < params["page_size"]:
            break
        params["page_token"] = page[-1]["id"]

    order_ids = {a["order_id"] for a in activities.values() if a["activity_type"] == "FILL"}
    submissions = {}
    if order_ids:
        start = datetime.combine(day, time.min, UTC)
        batch = broker_get(
            "orders",
            pair,
            {
                "after": start.isoformat(),
                "until": (start + timedelta(days=1)).isoformat(),
                "direction": "asc",
                "status": "all",
                "limit": 500,
            },
        )
        submissions.update(
            {order["id"]: order["submitted_at"] for order in batch if order["id"] in order_ids}
        )
        for oid in sorted(order_ids - submissions.keys()):
            submissions[oid] = broker_get("orders/" + oid, pair)["submitted_at"]
    return {"activities": list(activities.values()), "submissions": submissions}


def prepare(buckets, config):
    fills, submissions, cash = {}, {}, {}
    for bucket in buckets:
        submissions.update(bucket["submissions"])
        for a in bucket["activities"]:
            dest = fills if a["activity_type"] == "FILL" else cash
            if a["id"] in dest and dest[a["id"]] != a:
                raise ValueError("Conflicting account activity ID across capture buckets")
            dest[a["id"]] = a
    anchor = stamp(config["verified_flat_at_et"])
    fills = [a for a in fills.values() if stamp(a["transaction_time"]) > anchor]
    sequences = episodes_from_tape(fills, submissions, anchor)
    triggers = apply_cooldown(sequences, date.fromisoformat(config["first_forward_session"]))
    return [e for by_symbol in sequences.values() for e in by_symbol], triggers, list(cash.values()), fills


def close_review(day):
    if REPORT.exists():
        with closing(sqlite3.connect(REPORT.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            row = db.execute(
                "SELECT payload FROM revisions WHERE day=? ORDER BY version DESC LIMIT 1", (day,)
            ).fetchone()
            if row:
                rec = json.loads(row[0])
                return {
                    k: rec.get(k) for k in ("official_equity_usd", "prior_equity_usd", "equity_change_usd")
                }
    return {}


def day_record(day, prior_cutoff, cutoff, episodes, triggers, activities, fills, first):
    closing = [e for e in episodes if e.closed is not None and prior_cutoff < e.closed <= cutoff]
    # A position admitted before registration could close in the first forward session.
    # Its close may inform subsequent decisions, while its own P&L is excluded from both arms.
    eligible = [e for e in closing if e.submitted.date() >= first]
    skipped = [e for e in eligible if e.skipped]
    gross = sum((e.cash for e in eligible), ZERO)
    delta = -sum((e.cash for e in skipped), ZERO)
    turn = sum((e.turnover for e in eligible), ZERO)
    skipped_turn = sum((e.turnover for e in skipped), ZERO)
    carry = [e for e in episodes if e.opened <= cutoff and (e.closed is None or cutoff < e.closed)]
    open_qty = defaultdict(lambda: ZERO)
    for f in fills:
        if stamp(f["transaction_time"]) <= cutoff:
            size = Decimal(f["qty"])
            open_qty[f["symbol"]] += size if f["side"] in {"buy", "buy_to_cover"} else -size
    fees = sum(
        (Decimal(a["net_amount"]) for a in activities if a["date"] == day and a["activity_type"] == "FEE"),
        ZERO,
    )
    flows = sum(
        (Decimal(a["net_amount"]) for a in activities if a["date"] == day and a["activity_type"] in FLOW),
        ZERO,
    )
    unknown = sorted(
        {
            a["activity_type"]
            for a in activities
            if a["date"] <= day and a["date"] >= first.isoformat() and a["activity_type"] not in CASH_ONLY
        }
    )
    ref = close_review(day)
    return dict(
        session=day,
        valuation_cutoff_et=cutoff.isoformat(),
        status="awaiting_corporate_action_reconciliation" if unknown else "observed",
        actual_paper={
            **ref,
            "booked_fee_usd": money(fees),
            "external_flow_usd": money(flows),
            "equity_change_less_flows_usd": money(Decimal(ref["equity_change_usd"]) - flows)
            if ref.get("equity_change_usd") is not None and not unknown
            else None,
        },
        closed_episode_comparison=None
        if unknown
        else {
            "baseline_actual_fill_gross": money(gross),
            "shadow_fill_gross": money(gross + delta),
            "difference_with_no_fee_credit": money(delta),
            "completed": len(eligible),
            "skipped": len(skipped),
            "gross_wins_missed": money(sum((max(e.cash, ZERO) for e in skipped), ZERO)),
            "gross_losses_avoided": money(sum((max(-e.cash, ZERO) for e in skipped), ZERO)),
            "additional_baseline_slippage_5bp": money(turn * STRESS_RATE),
            "additional_shadow_slippage_5bp": money((turn - skipped_turn) * STRESS_RATE),
        },
        open_positions=[
            {
                "symbol": e.symbol,
                "opened_et": e.opened.isoformat(),
                "original_qty_at_cutoff": str(open_qty[e.symbol]),
                "skipped_by_shadow": e.skipped,
            }
            for e in carry
        ],
        triggers=[t for t in triggers if prior_cutoff < stamp(t["started_et"]) <= cutoff],
        input_integrity={
            "unknown_nontrade_types": unknown,
            "verified_start_flat": True,
            "complete_activity_pagination": True,
            "submission_time_for_every_fill": True,
            "inherited_premarked_episodes_excluded": len(closing) - len(eligible),
            "actual_nav_source": "separate official paper-close-review ledger",
            "fill_count_in_session": sum(
                prior_cutoff < stamp(f["transaction_time"]) <= cutoff for f in fills
            ),
        },
    )


def tick(scheduled=False):
    with (SUPPORT / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads((SUPPORT / "installation.json").read_bytes())
        protocol_path = Path(__file__).with_name(PROTOCOL)
        if not protocol_path.exists():
            protocol_path = ROOT / "reports/strategy_completion_review" / PROTOCOL
        policy = json.loads(protocol_path.read_bytes())
        if sha256(protocol_path.read_bytes()).hexdigest() != config["protocol_sha256"]:
            raise ValueError("Frozen policy changed")
        first = date.fromisoformat(policy["first_forward_session"])
        now = datetime.now(UTC)
        today = now.astimezone(NY).date()
        pair = credential_pair()
        if sha256(broker_get("account", pair)["id"].encode()).hexdigest() != config["account_fingerprint"]:
            raise ValueError("Unexpected Paper account")
        engine_sha = sha256(
            Path(__file__).with_name("research_episode_cooldown.py").read_bytes()
        ).hexdigest()
        checked = {
            "checked_et": now.astimezone(NY).isoformat(),
            "worker": str(Path(__file__).resolve()),
            "engine_sha256": engine_sha,
            "policy_sha256": config["protocol_sha256"],
            "first_forward_session": str(first),
        }

        def publish(data):
            atomic_json(SUPPORT / "status.json", data)
            if scheduled:
                atomic_json(SUPPORT / "scheduled_tick.json", checked)

        if today <= first and (today < first or now.astimezone(NY).hour < 21):
            publish(
                {
                    **checked,
                    "state": "awaiting_first_completed_session",
                    "completed_sessions": 0,
                    "skipped_completed_episodes": 0,
                }
            )
            return
        anchor = stamp(config["verified_flat_at_et"])
        tape_dir = SUPPORT / "tape"
        tape_dir.mkdir(mode=0o700, exist_ok=True)
        buckets = []
        for day in dates(anchor.astimezone(UTC).date(), now.date()):
            path = tape_dir / (day.isoformat() + ".json")
            # Preserve a raw audit trail of changes. Revisit the newest buckets for late activity.
            if not path.exists() or day >= now.date() - timedelta(days=3):
                fresh = capture_utc_day(day, pair)
                if path.exists():
                    old = json.loads(path.read_bytes())
                    if not {a["id"] for a in old["activities"]} <= {a["id"] for a in fresh["activities"]}:
                        raise ValueError("Previously seen activity disappeared")
                    if old != fresh:
                        previous = tape_dir / (
                            day.isoformat() + "." + sha256(path.read_bytes()).hexdigest() + ".revision"
                        )
                        if not previous.exists():
                            previous.write_bytes(path.read_bytes())
                atomic_json(path, fresh)
            buckets.append(json.loads(path.read_bytes()))
        episodes, triggers, activities, fills = prepare(buckets, config)
        cal = broker_get("calendar", pair, {"start": str(anchor.date()), "end": str(today)})
        due = []
        prev = anchor
        for s in cal:
            hhmm = s["session_close"].replace(":", "")
            cutoff = datetime.combine(date.fromisoformat(s["date"]), time(int(hhmm[:2]), int(hhmm[2:])), NY)
            if s["date"] >= str(first) and cutoff < now:
                due.append((s["date"], prev, cutoff))
            prev = cutoff
        with closing(sqlite3.connect(SUPPORT / "forward.sqlite3")) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS revisions (day TEXT, version INTEGER, observed TEXT, payload TEXT, PRIMARY KEY(day,version))"
            )
            count = skipped = 0
            for day, previous, cutoff in due:
                row = day_record(day, previous, cutoff, episodes, triggers, activities, fills, first)
                row["rule_sha256"] = config["protocol_sha256"]
                row["engine_sha256"] = engine_sha
                if row["closed_episode_comparison"] is not None:
                    count += 1
                    skipped += row["closed_episode_comparison"]["skipped"]
                value = json.dumps(row, sort_keys=True, allow_nan=False)
                old = db.execute(
                    "SELECT version,payload FROM revisions WHERE day=? ORDER BY version DESC LIMIT 1",
                    (day,),
                ).fetchone()
                if not old or value != old[1]:
                    db.execute(
                        "INSERT INTO revisions VALUES(?,?,?,?)",
                        (day, old[0] + 1 if old else 1, now.isoformat(), value),
                    )
            db.commit()
        ready = (
            count >= policy["minimum_completed_sessions_for_review"]
            and skipped >= policy["minimum_skipped_completed_episodes_for_review"]
        )
        publish(
            {
                **checked,
                "state": "ready_for_review" if ready else "awaiting_more_observations",
                "completed_sessions": count,
                "skipped_completed_episodes": skipped,
                "last_observed": due[-1][0] if due else None,
            }
        )


def install(anchor_path):
    from dotenv import dotenv_values

    sys.path.insert(0, str(ROOT / "backend"))
    from app.broker.credentials import resolve_trading_credentials

    SUPPORT.mkdir(parents=True, mode=0o700, exist_ok=True)
    pair = credential_pair()
    local = resolve_trading_credentials({**dotenv_values(ROOT / "backend/.env"), **os.environ})
    if not local or not local.is_paper or (local.key, local.secret) != pair:
        raise ValueError("Keychain and project Paper identities differ")
    snap = json.loads(anchor_path.read_bytes())
    anchor = stamp(snap["collected_et"])
    if snap["runtime"]["positions"] != [] or snap["runtime"]["open_orders"] != 0:
        raise ValueError("A flat, order-free paper account receipt is required")
    source = {
        p.name: p.read_bytes()
        for p in [
            Path(__file__),
            Path(__file__).with_name("research_episode_cooldown.py"),
            Path(__file__).with_name("scheduled_610_capture.py"),
            ROOT / "reports/strategy_completion_review" / PROTOCOL,
        ]
    }
    policy = json.loads(source[PROTOCOL])
    if anchor.date() >= date.fromisoformat(policy["first_forward_session"]):
        raise ValueError("Flat anchor is later than registration")
    revision = sha256(b"".join(source[n] for n in sorted(source))).hexdigest()
    release = SUPPORT / "releases" / revision
    release.mkdir(parents=True, mode=0o700, exist_ok=True)
    for n, b in source.items():
        target = release / n
        if not target.exists():
            target.write_bytes(b)
        if target.read_bytes() != b:
            raise ValueError("Installed release byte mismatch")
    config = {
        "verified_flat_at_et": anchor.isoformat(),
        "anchor_sha256": sha256(anchor_path.read_bytes()).hexdigest(),
        "first_forward_session": policy["first_forward_session"],
        "protocol_sha256": sha256(source[PROTOCOL]).hexdigest(),
        "account_fingerprint": sha256(broker_get("account", pair)["id"].encode()).hexdigest(),
    }
    old = SUPPORT / "installation.json"
    if old.exists() and config != json.loads(old.read_bytes()):
        raise ValueError("Registered Paper account, flat anchor or protocol changed")
    atomic_json(old, config)
    atomic_json(SUPPORT / "flat_anchor.json", snap)
    worker = release / Path(__file__).name
    python = SUPPORT.parent / "financial-sentiment/python/bin/python"
    subprocess.run([str(python), "-B", str(worker)], cwd=SUPPORT, check=True)
    plist = plistlib.dumps(
        dict(
            Label=LABEL,
            ProgramArguments=[str(python), "-B", str(worker), "--scheduled"],
            WorkingDirectory=str(SUPPORT),
            RunAtLoad=True,
            StartInterval=14400,
            ProcessType="Background",
            Umask=0o077,
            StandardOutPath=str(SUPPORT / "stdout.log"),
            StandardErrorPath=str(SUPPORT / "stderr.log"),
        )
    )
    loaded = subprocess.run(["/bin/launchctl", "print", SERVICE], capture_output=True).returncode == 0
    if not PLIST.exists() or PLIST.read_bytes() != plist:
        if loaded:
            subprocess.run(["/bin/launchctl", "bootout", SERVICE], check=True)
            loaded = False
        with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as temp:
            temp.write(plist)
        os.replace(temp.name, PLIST)
    deadline = clock.monotonic() + 100
    stable = None
    heartbeat = SUPPORT / "scheduled_tick.json"
    while clock.monotonic() < deadline:
        info = subprocess.run(["/bin/launchctl", "print", SERVICE], capture_output=True, text=True)
        if info.returncode:
            stable = None
            subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)], capture_output=True)
        elif str(worker) in info.stdout and heartbeat.exists():
            if json.loads(heartbeat.read_bytes())["worker"] == str(worker):
                stable = clock.monotonic() if stable is None else stable
                if clock.monotonic() - stable >= 20:
                    print(SUPPORT / "status.json")
                    return
        clock.sleep(1)
    raise RuntimeError("No stable launchd registration and scheduled heartbeat")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, metavar="VERIFIED_FLAT_RECEIPT")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.install:
        install(args.install)
    else:
        try:
            tick(scheduled=args.scheduled)
        except Exception as exc:
            if SUPPORT.exists():
                atomic_json(
                    SUPPORT / "last_error.json",
                    {
                        "checked_et": datetime.now(NY).isoformat(),
                        "state": "awaiting_complete_input",
                        "error_type": type(exc).__name__,
                        "worker": str(Path(__file__).resolve()),
                    },
                )
            raise
        (SUPPORT / "last_error.json").unlink(missing_ok=True)
