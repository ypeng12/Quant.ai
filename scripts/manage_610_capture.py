"""Install or inspect the macOS user LaunchAgent for read-only 610 news observation."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import venv

from scheduled_610_capture import LABEL, NY, SUPPORT, atomic_json, calendar_window, credential_pair

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / '.local_backups'
ARCHIVE = LOCAL / 'opening-sentiment-forward'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
DOMAIN = 'gui/' + str(os.getuid())
SERVICE = DOMAIN + '/' + LABEL
RESEARCH = 'research/financial_sentiment_using_prices/'
FILES = (
    'scripts/scheduled_610_capture.py', 'scripts/capture_opening_sentiment.py', 'scripts/capture_issuer_rss.py',
    'scripts/observed_catalysts.py', 'backend/app/research/catalyst_clock.py',
    *(RESEARCH + name for name in ('collect_research.py', 'intraday_event_status.py',
      'intraday_headline_tone.py', 'event_extraction.py', 'sentiment_model.py',
      'intraday_catalyst.py', 'finbert_2023_protocol.json')),
)


def byte_manifest(directory):
    paths = []
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError('Unexpected symlink in the evidence archive')
        if path.is_file():
            paths.append(path)

    def digest(path):
        with path.open('rb') as handle:
            return str(path.relative_to(directory)), hashlib.file_digest(handle, 'sha256').hexdigest()

    # Reads materialize any iCloud placeholders before certifying a recovery copy.
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(pool.map(digest, paths))


def fingerprint(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def migrate_archive(source, target):
    if source.is_symlink():
        if source.resolve(strict=True) != target:
            raise ValueError('Existing archive link has a different destination')
        return
    if not (source / 'runs').is_dir() or not (source / 'weights').is_dir():
        raise ValueError('Original private archive and model are required')
    # Keep the original directory and receipts intact as a recovery copy. The old
    # path remains usable by research scripts and new capture receipts have one home.
    backup = source.with_name(source.name + '.pre-launchd-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    link = source.with_name('.archive-link-' + uuid4().hex)
    with (source / '.capture.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = byte_manifest(source)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            staged = Path(staging) / 'archive'
            if not target.exists():
                shutil.copytree(source, staged)
                if byte_manifest(staged) != original:
                    raise ValueError('Archive byte verification failed')
                staged.rename(target)
            elif byte_manifest(target) != original:
                raise ValueError('Installed and original archive differ before migration')
        link.symlink_to(target, target_is_directory=True)
        try:
            source.rename(backup)
            try:
                link.replace(source)
            except BaseException:
                backup.rename(source)
                raise
        finally:
            link.unlink(missing_ok=True)
        atomic_json(target.parent / 'archive_migration.json', {
            'files_verified': len(original), 'manifest_sha256': fingerprint(original),
            'verified_at': datetime.now(timezone.utc).isoformat(), 'recovery_copy': str(backup),
            'original_path': str(source), 'archive': str(target)})


def install_sources(support):
    files = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in FILES}
    release = support / 'releases' / fingerprint(files)
    release.parent.mkdir(exist_ok=True)
    if not release.exists():
        with tempfile.TemporaryDirectory(dir=release.parent) as staging:
            tree = Path(staging) / 'source'
            for name in FILES:
                installed = tree / name
                installed.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, installed)
            if byte_manifest(tree) != files:
                raise ValueError('Installed source bytes differ')
            tree.rename(release)
    for name, expected in files.items():
        if hashlib.sha256((release / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Installed read-only collector differs from its release')
    return release


def store_credentials(env_file):
    sys.path.insert(0, str(ROOT / 'backend'))
    from app.market_data.history import credentials

    pair = credentials(env_file)
    try:
        if credential_pair() == pair:
            return
    except RuntimeError:
        pass
    # security's interactive stdin avoids secrets in argv, a shell, a template,
    # plist or file. Lookup is restricted to the logged-in user's keychain.
    encoded = base64.b64encode(json.dumps(pair).encode()).decode('ascii')
    command = f'add-generic-password -U -a {os.getuid()} -s {LABEL} -T /usr/bin/security -w {encoded}\n'
    subprocess.run(['/usr/bin/security', '-i'], input=command.encode(), stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15, check=True)
    if credential_pair() != pair:
        raise RuntimeError('Keychain failed credential readback')


def agent_plist(python, worker, support):
    return {
        'Label': LABEL, 'ProgramArguments': [str(python), '-u', str(worker), 'observe', '--support', str(support)],
        'WorkingDirectory': str(support), 'RunAtLoad': True,
        'StartCalendarInterval': [{'Minute': minute} for minute in range(60)],
        'EnvironmentVariables': {'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1',
                                 'TOKENIZERS_PARALLELISM': 'false', 'PYTHONDONTWRITEBYTECODE': '1'},
        'Umask': 0o077, 'StandardErrorPath': str(support / 'stderr.log'),
        'StandardOutPath': str(support / 'stdout.log'),
    }


def ensure_loaded(worker):
    # bootout is asynchronous. macOS can also refresh a newly changed plist once
    # after its first registration. Verify across that settling period and retry.
    stable_since = None
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        status = subprocess.run(['/bin/launchctl', 'print', SERVICE], capture_output=True, text=True)
        if status.returncode == 0 and str(worker) in status.stdout:
            if stable_since is None:
                stable_since = time.monotonic()
            if time.monotonic() - stable_since >= 20:
                return
        elif status.returncode:
            stable_since = None
            subprocess.run(['/bin/launchctl', 'bootstrap', DOMAIN, str(PLIST)], capture_output=True)
        else:
            stable_since = None
        time.sleep(2)
    raise RuntimeError('LaunchAgent did not settle on the requested collector release')


def install(env_file):
    SUPPORT.mkdir(parents=True, exist_ok=True, mode=0o700)
    SUPPORT.chmod(0o700)
    with (SUPPORT / 'installer.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store_credentials(env_file)
        release = install_sources(SUPPORT)
        python = SUPPORT / 'python/bin/python'
        if not python.exists():
            with tempfile.TemporaryDirectory(dir=SUPPORT) as staging:
                tree = Path(staging) / 'python'
                # A Desktop venv can have iCloud-evicted files and absolute pip shebangs.
                # Use the installed project interpreter with exact published CPU wheels.
                venv.EnvBuilder(with_pip=False, system_site_packages=True, symlinks=True).create(tree)
                subprocess.run([sys.executable, '-m', 'pip', '--python', str(tree / 'bin/python'),
                                'install', '--disable-pip-version-check', '--only-binary=:all:', '--no-deps',
                                'onnxruntime==1.22.1', 'tokenizers==0.22.2',
                                'coloredlogs==15.0.1', 'humanfriendly==10.0'], cwd=SUPPORT, check=True)
                tree.rename(SUPPORT / 'python')
        subprocess.run([str(python), '-c', 'import exchange_calendars, requests, onnxruntime, tokenizers'],
                       cwd=SUPPORT, check=True)
        migrate_archive(ARCHIVE, SUPPORT / 'archive')
        calendar_window(SUPPORT, datetime.now(NY).date())
        worker = release / 'scripts/scheduled_610_capture.py'
        payload = plistlib.dumps(agent_plist(python, worker, SUPPORT))
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        loaded = subprocess.run(['/bin/launchctl', 'print', SERVICE], capture_output=True).returncode == 0
        changed = not PLIST.is_file() or PLIST.read_bytes() != payload
        if changed:
            with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as tmp:
                tmp.write(payload)
            os.replace(tmp.name, PLIST)
        install_record = SUPPORT / 'installation.json'
        installed_at = (json.loads(install_record.read_bytes())['installed_at'] if install_record.exists()
                        else datetime.now(timezone.utc).isoformat())
        atomic_json(install_record, dict(installed_at=installed_at, source_sha256=release.name,
                    service=LABEL, interval_seconds=60, credential_store='macOS login Keychain',
                    calendar='XNYS', regular_session_hours_et='04:00–20:00', early_close_hours_et='04:00–17:00',
                    worker=str(worker), python=str(python)))
        for name in ('stdout.log', 'stderr.log'):
            path = SUPPORT / name
            path.touch(mode=0o600, exist_ok=True)
            path.chmod(0o600)
        if changed and loaded:
            # Let outstanding source requests and evidence writes finish before replacing the job.
            with (SUPPORT / 'worker.lock').open('a') as active:
                fcntl.flock(active, fcntl.LOCK_EX)
                stopped = subprocess.run(['/bin/launchctl', 'bootout', SERVICE], capture_output=True)
                if stopped.returncode and subprocess.run(['/bin/launchctl', 'print', SERVICE], capture_output=True).returncode == 0:
                    raise RuntimeError('Could not stop the previous news worker')
            loaded = False
        ensure_loaded(worker)
        print('Loaded', SERVICE)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'status'])
    parser.add_argument('--env-file', type=Path, default=ROOT / 'backend/.env', help='Existing credential source at install time')
    parser.add_argument('--date', help='Session date for status (YYYY-MM-DD)')
    opts = parser.parse_args()
    os.umask(0o077)
    if opts.action == 'install':
        install(opts.env_file)
    else:
        config = json.loads((SUPPORT / 'installation.json').read_bytes())
        command = [config['python'], config['worker'], 'health', '--support', str(SUPPORT)]
        if opts.date:
            command.extend(['--date', opts.date])
        loaded = subprocess.run(['/bin/launchctl', 'print', SERVICE], capture_output=True).returncode == 0
        print('LaunchAgent loaded:', loaded, flush=True)
        raise SystemExit(subprocess.call(command) or int(not loaded))
