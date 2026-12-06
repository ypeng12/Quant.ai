"""Observe official public software release records as technology evidence."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import sqlite3

import requests
from scheduled_610_capture import atomic_json

# Both the organization and repository are part of the issuer mapping.
REPOSITORIES = {"amd/gaia": "AMD", "ROCm/TheRock": "AMD", "NVIDIA/TensorRT-LLM": "NVDA"}
POLL_INTERVAL = timedelta(minutes=15)


def utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Missing release timezone")
    return parsed.astimezone(UTC)


def ingest(db, repo, records, received, body_hash):
    seen_before = db.execute(
        "SELECT 1 FROM initialized WHERE repo=?", (repo,)
    ).fetchone()
    selected = []
    for row in records:
        if row["draft"] or not row["published_at"]:
            continue
        published = utc(row["published_at"])
        url = row["html_url"]
        if published > received or not url.casefold().startswith(
            f"https://github.com/{repo}/releases/tag/".casefold()
        ):
            continue
        release_id = str(row["id"])
        version = sha256(
            json.dumps(
                [
                    row["tag_name"],
                    row.get("name"),
                    row.get("body"),
                    row["prerelease"],
                    row["published_at"],
                ],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        known = db.execute(
            "SELECT 1 FROM versions WHERE repo=? AND release_id=?", (repo, release_id)
        ).fetchone()
        kind = (
            "initial_inventory"
            if not seen_before
            else "revised"
            if known
            else "newly_observed"
        )
        db.execute(
            "INSERT OR IGNORE INTO versions VALUES (?,?,?,?,?,?)",
            (repo, release_id, version, received.isoformat(), kind, body_hash),
        )
        first, observed_kind, first_hash = db.execute(
            "SELECT first_seen,kind,body_hash FROM versions WHERE repo=? AND release_id=? AND version=?",
            (repo, release_id, version),
        ).fetchone()
        selected.append(
            dict(
                symbol=REPOSITORIES[repo],
                repo=repo,
                id="github:" + repo + ":" + release_id,
                source="official_software_release",
                url=url,
                tag=row["tag_name"],
                event_type="software_prerelease"
                if row["prerelease"]
                else "software_release",
                version_hash=version,
                first_source_hash=first_hash,
                version=first,
                headline=f"{repo} {row['tag_name']}",
                received=first,
                published=published.isoformat(),
                observation_kind=observed_kind,
                direction=0,
            )
        )
    db.execute("INSERT OR IGNORE INTO initialized VALUES (?)", (repo,))
    return selected


def collect_software_releases(archive, sources, at):
    folder = archive / "software-releases"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = folder / "latest.json"
    prior = json.loads(cache.read_bytes()) if cache.exists() else {"feeds": {}}
    feeds = {
        repo: prior["feeds"][repo] for repo in REPOSITORIES if repo in prior["feeds"]
    }
    with sqlite3.connect(folder / "receipts.sqlite") as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS initialized(repo TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS versions(repo TEXT, release_id TEXT, version TEXT,
                first_seen TEXT, kind TEXT, body_hash TEXT, PRIMARY KEY(repo,release_id,version));
        """)
        for repo in REPOSITORIES:
            old = feeds.get(repo, {})
            if (
                old.get("checked_at")
                and timedelta(0) <= at - utc(old["checked_at"]) < POLL_INTERVAL
            ):
                continue
            try:
                body, received = sources.get(
                    "software_releases",
                    "https://api.github.com/repos/" + repo + "/releases",
                    {"per_page": 30},
                )
                records = json.loads(body)
                if not isinstance(records, list):
                    raise ValueError("Missing release list")
                with db:
                    items = ingest(
                        db, repo, records, received, sha256(body).hexdigest()
                    )
                feeds[repo] = dict(
                    state="observed",
                    checked_at=received.isoformat(),
                    received_at=received.isoformat(),
                    first_page_filled=len(records) == 30,
                    events=items,
                )
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                feeds[repo] = {
                    **old,
                    "state": "unavailable",
                    "checked_at": at.isoformat(),
                    "error": type(exc).__name__,
                }
    result = {"feeds": feeds}
    atomic_json(cache, result)
    return result
