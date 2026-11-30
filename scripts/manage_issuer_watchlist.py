"""Install the independent macOS read-only issuer watchlist job or print its status."""

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from scheduled_610_capture import atomic_json

ROOT = Path(__file__).resolve().parents[1]
SUPPORT = Path.home() / "Library/Application Support/QuantAI/issuer-watchlist"
LABEL = "com.quantai.issuer-watchlist"
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
SOURCES = {
    "scripts": (
        "observe_issuer_watchlist",
        "watchlist_news",
        "watchlist_fast_prices",
        "watchlist_forward_ledger",
        "capture_issuer_rss",
        "scheduled_610_capture",
        "observe_opening_activity",
        "opportunity_news_projection",
        "capture_opportunity_news",
        "capture_opening_sentiment",
        "research_opening_activity",
        "research_session_coordinator",
    ),
    "backend/app/research": (
        "session_clock",
        "issuer_watchlist",
        "opportunity_rotation",
        "opening_press",
        "universe",
    ),
    "backend/app/broker": ("credentials",),
    "research/financial_sentiment_using_prices": (
        "opportunity_catalyst",
        "collect_research",
        "intraday_catalyst",
        "intraday_headline_tone",
        "intraday_event_status",
        "event_extraction",
        "sentiment_model",
    ),
}


def install():
    SUPPORT.mkdir(parents=True, exist_ok=True, mode=0o700)
    files = {
        Path(folder) / (name + ".py"): (ROOT / folder / (name + ".py")).read_bytes()
        for folder, names in SOURCES.items()
        for name in names
    }
    manifest = {str(name): sha256(data).hexdigest() for name, data in files.items()}
    version = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    release = SUPPORT / "releases" / version
    release.parent.mkdir(exist_ok=True)
    if not release.exists():
        with TemporaryDirectory(dir=release.parent) as tmp:
            staged = Path(tmp) / "app"
            for name, data in files.items():
                (staged / name).parent.mkdir(parents=True, exist_ok=True)
                (staged / name).write_bytes(data)
            staged.rename(release)
    if any((release / name).read_bytes() != data for name, data in files.items()):
        raise ValueError("Installed watchlist source differs from its manifest")
    archive = SUPPORT / "archive"
    if not archive.is_dir():
        initial = ROOT / ".local_backups/issuer-watchlist-forward"
        with TemporaryDirectory(dir=SUPPORT) as tmp:
            staged = Path(tmp) / "archive"
            if initial.is_dir():
                shutil.copytree(initial, staged)
            else:
                staged.mkdir(mode=0o700)
            staged.rename(archive)
    # Keep all LaunchAgent inputs outside Desktop and reuse the 610 login keychain item.
    worker = release / "scripts/observe_issuer_watchlist.py"
    args = [
        sys.executable,
        "-u",
        str(worker),
        "--refresh-news",
        "--save",
        "--keychain",
        "--compare-fast",
        "--forward-ledger",
        "--archive",
        str(archive),
    ]
    subprocess.run(
        [sys.executable, str(worker), "--help"],
        check=True,
        cwd=SUPPORT,
        stdout=subprocess.DEVNULL,
    )
    payload = plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": args,
            "WorkingDirectory": str(SUPPORT),
            "RunAtLoad": True,
            "StartCalendarInterval": [{"Minute": n} for n in range(0, 60, 5)],
            "Umask": 0o077,
            "EnvironmentVariables": {
                "PYTHONDONTWRITEBYTECODE": "1",
                "OPENBLAS_NUM_THREADS": "1",
            },
            "StandardOutPath": str(SUPPORT / "stdout.log"),
            "StandardErrorPath": str(SUPPORT / "stderr.log"),
        }
    )
    PLIST.parent.mkdir(exist_ok=True, parents=True)
    loaded = (
        subprocess.run(
            ["launchctl", "print", f"{DOMAIN}/{LABEL}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    if PLIST.exists() and PLIST.read_bytes() == payload and loaded:
        return
    if loaded:
        subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], check=True)
    PLIST.write_bytes(payload)
    PLIST.chmod(0o600)
    subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)
    subprocess.run(
        ["launchctl", "print", f"{DOMAIN}/{LABEL}"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    atomic_json(
        SUPPORT / "installation.json",
        {
            "release": version,
            "source_sha256": manifest,
            "archive": str(archive),
            "cadence_minutes": 5,
            "label": LABEL,
        },
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("install", "status"))
    if p.parse_args().action == "install":
        install()
    else:
        sys.exit(
            subprocess.run(
                ["launchctl", "print", f"{DOMAIN}/{LABEL}"], check=False
            ).returncode
        )
