"""Record NVIDIA's issuer feed and its local receipt times for shadow research."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from urllib.request import Request, urlopen
from xml.etree import ElementTree
import zlib
from contextlib import closing


URL = "https://nvidianews.nvidia.com/cats/press_release.xml"
MAX_BYTES = 3_000_000


def classify_stored(archive_root, *, clock=lambda: datetime.now(timezone.utc)):
    """Classify captured headlines once, retaining the real finish time and source version."""
    research = Path(__file__).resolve().parents[1] / "research/financial_sentiment_using_prices"
    db_path = Path(archive_root) / "nvidia.sqlite3"
    with closing(sqlite3.connect(db_path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS classifications (version TEXT PRIMARY KEY, "
                   "classified_at TEXT NOT NULL, pipeline TEXT NOT NULL, result TEXT NOT NULL)")
        pending = db.execute("SELECT a.version, a.headline FROM articles a "
                             "LEFT JOIN classifications c ON a.version=c.version "
                             "WHERE c.version IS NULL").fetchall()
        if not pending:
            return 0
        if str(research) not in sys.path:
            sys.path.insert(0, str(research))
        from intraday_catalyst import classify_catalyst

        code = [sha256((research / name).read_bytes()).hexdigest()
                for name in ("intraday_catalyst.py", "event_extraction.py")]
        pipeline = sha256(json.dumps(code).encode()).hexdigest()
        for version, headline in pending:
            fact = classify_catalyst({"symbols": ["NVDA"], "headline": headline}, "NVDA")
            db.execute("INSERT INTO classifications VALUES (?, ?, ?, ?)", (
                version, clock().astimezone(timezone.utc).isoformat(), pipeline,
                json.dumps(fact, sort_keys=True, allow_nan=False),
            ))
        return len(pending)


def observed_facts(archive_root, cutoff):
    """Return the latest genuinely available article revision per issuer URL at cutoff."""
    if cutoff.tzinfo is None:
        raise ValueError("Decision needs a timezone")
    end = cutoff.astimezone(timezone.utc)
    start = (end - timedelta(hours=4)).isoformat()
    end_iso = end.isoformat()
    path = Path(archive_root) / "nvidia.sqlite3"
    if not path.is_file():
        return [], {"status": "unavailable", "latest_poll": None}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=12)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"articles", "polls", "classifications"} <= tables:
            return [], {"status": "awaiting_classification", "latest_poll": None}
        latest = db.execute("SELECT MAX(received) FROM polls WHERE received <= ?", (end_iso,)).fetchone()[0]
        rows = db.execute("SELECT a.url,a.version,a.published,a.first_received,a.initial_inventory,"
                          "c.classified_at,c.result FROM articles a LEFT JOIN classifications c "
                          "ON a.version=c.version WHERE a.first_received BETWEEN ? AND ? "
                          "ORDER BY a.first_received,a.version", (start, end_iso))
        revisions = {row[0]: row for row in rows}
    facts = []
    for url, version, published, received, initial, classified, raw in revisions.values():
        if initial or not start <= published <= received or not classified or not received <= classified <= end_iso:
            continue
        facts.append(dict(json.loads(raw), id="nvidia:" + sha256(url.encode()).hexdigest(),
                          version=version, classified_at=datetime.fromisoformat(classified),
                          received_at=received, updated_at=published, source="nvidia_newsroom"))
    return facts, {"status": "observed" if latest and latest >= start else "no_recent_poll",
                   "latest_poll": latest, "versions": len(facts)}


def articles(payload):
    channel = ElementTree.fromstring(payload).find("channel")
    items = [] if channel is None else channel.findall("item")
    if not items:
        raise ValueError("Empty or unrecognized issuer feed")
    versions = {}
    for item in items:
        fields = {key: (item.findtext(key) or "").strip()
                  for key in ("link", "title", "subtitle", "description", "pubDate")}
        if not all(fields[key] for key in ("link", "title", "pubDate")):
            raise ValueError("Missing issuer item identity or timestamp")
        published = parsedate_to_datetime(fields["pubDate"])
        if published.tzinfo is None:
            raise ValueError("Missing publisher time zone")
        fields["pubDate"] = published.astimezone(timezone.utc).isoformat()
        digest = sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
        versions[digest] = fields
    return versions


def record(archive_root, payload, received):
    """Store one complete poll. Initial feed contents are historical inventory."""
    if received.tzinfo is None:
        raise ValueError("Missing receipt time zone")
    versions = articles(payload)
    archive_root = Path(archive_root)
    archive_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt = received.astimezone(timezone.utc).isoformat()
    raw_hash = sha256(payload).hexdigest()
    db = sqlite3.connect(archive_root / "nvidia.sqlite3", timeout=30)
    try:
        with db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS responses "
                       "(digest TEXT PRIMARY KEY, compressed_xml BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS polls (received TEXT PRIMARY KEY, "
                       "response TEXT NOT NULL REFERENCES responses(digest))")
            db.execute("CREATE TABLE IF NOT EXISTS articles (version TEXT PRIMARY KEY, "
                       "url TEXT NOT NULL, headline TEXT NOT NULL, published TEXT NOT NULL, "
                       "first_received TEXT NOT NULL REFERENCES polls(received), "
                       "initial_inventory INTEGER NOT NULL)")
            initial = db.execute("SELECT 1 FROM polls LIMIT 1").fetchone() is None
            db.execute("INSERT OR IGNORE INTO responses VALUES (?, ?)",
                       (raw_hash, zlib.compress(payload)))
            prior = db.execute("SELECT response FROM polls WHERE received = ?", (receipt,)).fetchone()
            if prior and prior[0] != raw_hash:
                raise ValueError("Conflicting responses for the same receipt time")
            db.execute("INSERT OR IGNORE INTO polls VALUES (?, ?)", (receipt, raw_hash))
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO articles VALUES (?, ?, ?, ?, ?, ?)",
                           [(key, item["link"], item["title"], item["pubDate"], receipt, initial)
                            for key, item in versions.items()])
            added = db.total_changes - before
    finally:
        db.close()
    return {"status": "ok", "source": "nvidia_newsroom", "received_at_utc": receipt,
            "items": len(versions), "new_versions": added, "initial_inventory": initial}


def capture(archive_root):
    request = Request(URL, headers={"User-Agent": "QuantAI financial research RSS reader/1.0"})
    with urlopen(request, timeout=12) as response:
        if response.status != 200 or response.geturl() != URL:
            raise ValueError("Unexpected issuer RSS endpoint response")
        payload = response.read(MAX_BYTES + 1)
        received = datetime.now(timezone.utc)
    if len(payload) > MAX_BYTES:
        raise ValueError("Issuer feed exceeds expected size")
    receipt = record(archive_root, payload, received)
    receipt["new_classifications"] = classify_stored(archive_root)
    return receipt
