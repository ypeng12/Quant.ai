"""Install or inspect the independent read-only macOS market discovery collector."""

import argparse
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time
import zlib

from scheduled_610_capture import atomic_json


ROOT = Path(__file__).resolve().parents[1]
SUPPORT = Path.home() / "Library/Application Support/QuantAI/market-discovery"
LABEL = "com.quantai.market-discovery"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
INITIAL = ROOT / ".local_backups/strategy-flex-20261201/sources"
FILES = (
    "scripts/discover_issuer_events.py",
    "scripts/score_discovered_events.py",
    "scripts/observe_primary_disclosures.py",
    "scripts/observe_software_releases.py",
    "scripts/technology_disclosures.py",
    "scripts/current_filing_events.py",
    "scripts/collect_issuer_evidence.py",
    "scripts/scheduled_610_capture.py",
    "scripts/audit_610_sec.py",
    "backend/app/research/opportunity_rotation.py",
    "backend/app/research/universe.py",
    "research/financial_sentiment_using_prices/company_facts.py",
    "research/financial_sentiment_using_prices/opportunity_catalyst.py",
    "research/financial_sentiment_using_prices/event_extraction.py",
    "research/financial_sentiment_using_prices/intraday_catalyst.py",
)


def latest_snapshot(database):
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute(
            "SELECT report FROM snapshots ORDER BY completed DESC LIMIT 1"
        ).fetchone()
    return json.loads(zlib.decompress(row[0])) if row else None


def seed_sources(initial, target):
    """Hold both collectors' locks, copy a consistent SQLite snapshot once, and retain all first receipts."""
    target.mkdir(mode=0o700, exist_ok=True)
    db_path = target / "archive.sqlite3"
    latest = target / "latest.json"
    with (target / ".capture.lock").open("a") as target_lock:
        fcntl.flock(target_lock, fcntl.LOCK_EX)
        if db_path.exists():
            # The writer commits SQLite before replacing latest.json. Recover its file
            # after an interruption while keeping every receipt in the original database.
            report = latest_snapshot(db_path)
            if report and (
                not latest.exists() or json.loads(latest.read_bytes()) != report
            ):
                atomic_json(latest, report)
            return "existing"
        if not (initial / db_path.name).is_file():
            if latest.exists():
                raise RuntimeError("Existing financial snapshot has no source database")
            return "fresh"
        with (
            (initial / ".capture.lock").open("a") as source_lock,
            TemporaryDirectory(dir=target) as tmp,
        ):
            fcntl.flock(source_lock, fcntl.LOCK_SH)
            staged = Path(tmp) / db_path.name
            source_uri = (initial / db_path.name).resolve().as_uri() + "?mode=ro"
            with (
                closing(sqlite3.connect(source_uri, uri=True)) as source,
                closing(sqlite3.connect(staged)) as dest,
            ):
                source.backup(dest)
                if dest.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("Financial source database failed integrity check")
            report = latest_snapshot(staged)
            if report is None:
                raise ValueError("Initial financial archive has no completed snapshot")
            if latest.exists() and json.loads(latest.read_bytes()) != report:
                raise RuntimeError(
                    "Financial snapshot conflicts with the proposed initial archive"
                )
            staged.chmod(0o600)
            staged.rename(db_path)
            atomic_json(latest, report)
            return "seeded"


def stage_release(support):
    files = {name: (ROOT / name).read_bytes() for name in FILES}
    hashes = {name: sha256(body).hexdigest() for name, body in files.items()}
    version = sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    release = support / "releases" / version
    release.parent.mkdir(mode=0o700, exist_ok=True)
    if not release.exists():
        with TemporaryDirectory(dir=release.parent) as tmp:
            staged = Path(tmp) / "app"
            for name, body in files.items():
                destination = staged / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(body)
            staged.rename(release)
    for name, body in files.items():
        if (release / name).read_bytes() != body:
            raise ValueError(f"Source digest mismatch for {name}")
    # Exercise lazy imports too, from outside the checkout with no inherited PYTHONPATH.
    check = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import exchange_calendars, discover_issuer_events, collect_issuer_evidence, score_discovered_events, observe_primary_disclosures; "
        "from scripts.audit_610_sec import VisibleText"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", check, str(release / "scripts")],
        cwd=support,
        check=True,
    )
    return release, hashes


def launch_status():
    result = subprocess.run(
        ["/bin/launchctl", "print", f"{DOMAIN}/{LABEL}"], capture_output=True, text=True
    )
    fields = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.strip().partition(" = ")
        if (
            sep
            and key in ("state", "runs", "last exit code", "pid")
            and key not in fields
        ):
            fields[key] = value
    return {"loaded": result.returncode == 0, **fields}


def ensure_loaded(worker):
    # launchd may unregister a just-replaced plist once while its file watch settles.
    stable_since = None
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["/bin/launchctl", "print", f"{DOMAIN}/{LABEL}"],
            capture_output=True,
            text=True,
        )
        if not probe.returncode and str(worker) in probe.stdout:
            if stable_since is None:
                stable_since = time.monotonic()
            if time.monotonic() - stable_since >= 20:
                return
        elif probe.returncode:
            stable_since = None
            subprocess.run(
                ["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)], capture_output=True
            )
        else:
            stable_since = None
        time.sleep(1)
    raise RuntimeError("macOS did not retain the requested market discovery release")


def atomic_plist(payload):
    with NamedTemporaryFile(dir=PLIST.parent, delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(payload)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(path, PLIST)
        finally:
            path.unlink(missing_ok=True)


def install():
    SUPPORT.mkdir(mode=0o700, parents=True, exist_ok=True)
    SUPPORT.chmod(0o700)
    with (SUPPORT / "installer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        release, hashes = stage_release(SUPPORT)
        archive = SUPPORT / "archive"
        archive.mkdir(mode=0o700, exist_ok=True)
        sources = SUPPORT / "sources"
        seed = seed_sources(INITIAL, sources)
        worker = release / "scripts/discover_issuer_events.py"
        args = [
            sys.executable,
            "-B",
            "-u",
            str(worker),
            "--archive",
            str(archive),
            "--filings",
            str(sources / "latest.json"),
            "--refresh-filings",
        ]
        payload = plistlib.dumps(
            {
                "Label": LABEL,
                "ProgramArguments": args,
                "WorkingDirectory": str(SUPPORT),
                "StartCalendarInterval": [{"Minute": i} for i in range(0, 60, 5)],
                "RunAtLoad": True,
                "Umask": 0o077,
                "EnvironmentVariables": {"OPENBLAS_NUM_THREADS": "1"},
                "StandardOutPath": str(SUPPORT / "stdout.log"),
                "StandardErrorPath": str(SUPPORT / "stderr.log"),
            }
        )
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        previous = PLIST.read_bytes() if PLIST.exists() else None
        loaded = launch_status()["loaded"]
        if payload != previous or not loaded:
            if loaded:
                subprocess.run(
                    ["/bin/launchctl", "bootout", f"{DOMAIN}/{LABEL}"], check=True
                )
            try:
                if payload != previous:
                    atomic_plist(payload)
                ensure_loaded(worker)
            except (OSError, RuntimeError, subprocess.CalledProcessError):
                if previous is not None:
                    atomic_plist(previous)
                    if loaded:
                        subprocess.run(
                            ["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)],
                            check=True,
                        )
                raise
        if not launch_status()["loaded"]:
            raise RuntimeError("macOS did not register the market discovery job")
        receipt = {
            "release": release.name,
            "source_sha256": hashes,
            "label": LABEL,
            "cadence_minutes": 5,
            "calendar": "XNYS session window",
            "archive": str(archive),
            "source_archive": str(sources),
        }
        atomic_json(SUPPORT / "installation.json", receipt)
        return {"release": release.name, "sources": seed, **launch_status()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "status"))
    result = install() if parser.parse_args().action == "install" else launch_status()
    print(json.dumps(result))
    sys.exit(0 if result["loaded"] else 1)
