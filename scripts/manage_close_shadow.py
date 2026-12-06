"""Install the frozen, read-only closing research ledger as an independent user LaunchAgent."""

import argparse
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time

import frozen_close_ledger as ledger
from scheduled_610_capture import atomic_json, calendar_window

ROOT = ledger.ROOT
LABEL = ledger.LABEL
SUPPORT = ledger.SUPPORT
DOMAIN = f"gui/{os.getuid()}"
SERVICE = f"{DOMAIN}/{LABEL}"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def release_sources():
    # The worker imports its project dependencies eagerly. Bundle only tracked project-code
    # roots, never the checkout, model cache, private evidence, environment or credentials.
    # These dependencies load only when a session actually needs sealing.
    import importlib
    for name in ("observe_opening_activity", "participation_history", "participation_news",
                 "app.research.catalyst_clock", "app.research.catalyst_reentry",
                 "app.research.relative_strength_sizing"):
        importlib.import_module(name)
    modules = set()
    for module in list(sys.modules.values()):
        name = getattr(module, "__file__", None)
        if not name:
            continue
        file = Path(name).resolve()
        if file.is_relative_to(ROOT) and file.suffix == ".py":
            relative = file.relative_to(ROOT)
            if relative.parts[0] in {"scripts", "research", "backend"}:
                modules.add(relative)
    selected = Path("reports/strategy_completion_review")
    return sorted(modules | {selected / "selection_protocol.json", selected / "strategy_selection.json"})


def install():
    SUPPORT.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (SUPPORT / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        calendar_window(SUPPORT, datetime.now(ledger.NY).date())
        sources = {str(file): sha256((ROOT / file).read_bytes()).hexdigest() for file in release_sources()}
        revision = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
        releases = SUPPORT / "releases"
        releases.mkdir(mode=0o700, exist_ok=True)
        release = releases / revision
        if not release.exists():
            with tempfile.TemporaryDirectory(dir=releases) as stage:
                tree = Path(stage) / "release"
                for file in sources:
                    dest = tree / file
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / file, dest)
                tree.rename(release)
        if any(sha256((release / file).read_bytes()).hexdigest() != expected for file, expected in sources.items()):
            raise ValueError("Immutable close-ledger release source failed verification")
        reports = release / "reports/strategy_completion_review"
        selected_raw = (reports / "strategy_selection.json").read_bytes()
        selected = json.loads(selected_raw)
        if sha256((reports / "selection_protocol.json").read_bytes()).hexdigest() != selected["protocol_sha256"]:
            raise ValueError("Frozen choice and selection protocol disagree")
        python = SUPPORT.parent / "financial-sentiment/python/bin/python"
        worker = release / "scripts/frozen_close_ledger.py"
        subprocess.run([str(python), "-B", str(worker), "--help"], cwd=SUPPORT,
                       check=True, stdout=subprocess.DEVNULL)
        path = SUPPORT / "installation.json"
        old = json.loads(path.read_bytes()) if path.exists() else {}
        now = datetime.now(timezone.utc).isoformat()
        config = dict(installed_at=old.get("installed_at", now), release_activated_at=(
                          old["release_activated_at"] if old.get("release") == revision else now),
                      selected_at=selected["assessed_at_utc"], selected_arm=selected["selected"],
                      selection_sha256=sha256(selected_raw).hexdigest(), protocol_sha256=selected["protocol_sha256"],
                      release=revision, source_sha256=sources, archive=str(ledger.NEWS), python=str(python),
                      worker=str(worker), interval_seconds=300, market_data_only=True)
        new = plistlib.dumps(dict(Label=LABEL, ProgramArguments=[str(python), "-B", str(worker)],
                                  WorkingDirectory=str(SUPPORT), RunAtLoad=True,
                                  StartCalendarInterval=[{"Minute": m} for m in range(0, 60, 5)],
                                  ProcessType="Background", Umask=0o077,
                                  EnvironmentVariables={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
                                  StandardOutPath=str(SUPPORT / "stdout.log"), StandardErrorPath=str(SUPPORT / "stderr.log")))
        PLIST.parent.mkdir(exist_ok=True)
        for name in ("stdout.log", "stderr.log"):
            (SUPPORT / name).touch(mode=0o600, exist_ok=True)
        loaded = subprocess.run(["/bin/launchctl", "print", SERVICE], capture_output=True).returncode == 0
        changed = not PLIST.exists() or PLIST.read_bytes() != new
        with (SUPPORT / "close.lock").open("a") as work:
            fcntl.flock(work, fcntl.LOCK_EX)
            if changed and loaded:
                subprocess.run(["/bin/launchctl", "bootout", SERVICE], check=True)
                loaded = False
            atomic_json(path, config)
            if changed:
                with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as tmp:
                    tmp.write(new)
                os.replace(tmp.name, PLIST)
        deadline = time.monotonic() + 210
        heartbeat = SUPPORT / "last_successful_tick.json"
        while time.monotonic() < deadline:
            status = subprocess.run(["/bin/launchctl", "print", SERVICE], capture_output=True, text=True)
            if status.returncode:
                subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)], capture_output=True)
            elif (str(worker) in status.stdout and heartbeat.exists() and
                    json.loads(heartbeat.read_bytes()).get("worker") == str(worker)):
                break
            time.sleep(2)
        else:
            raise RuntimeError("Closing LaunchAgent did not complete its first heartbeat")
        link = ROOT / ".local_backups/quant-completion-review/close_shadow"
        link.parent.mkdir(exist_ok=True, parents=True)
        if not link.exists():
            link.symlink_to(SUPPORT, target_is_directory=True)
        elif link.resolve() != SUPPORT:
            raise ValueError("Unexpected existing close-shadow path")
        print(f"Loaded {SERVICE}, release {revision}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "status", "replay"])
    parser.add_argument("--date")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "install":
        install()
    elif args.action == "replay":
        if not args.date:
            parser.error("--date is required for a historical replay")
        config = json.loads((SUPPORT / "installation.json").read_bytes())
        subprocess.run([config["python"], "-B", config["worker"], "--replay", args.date], check=True)
    else:
        subprocess.run(["/bin/launchctl", "print", SERVICE], check=True)
