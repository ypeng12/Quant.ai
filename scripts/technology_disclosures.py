"""Classify issuer technology milestones and preserve point-in-time issuer-page receipts."""

import argparse
import fcntl
import json
import re
import sqlite3
import subprocess
import time
import zlib
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

HOSTS = {"NVDA": "nvidianews.nvidia.com", "AMD": "ir.amd.com"}
NAMES = {"NVDA": "NVIDIA", "AMD": "Advanced Micro Devices"}
STAGES = (
    (
        "customer_deployment",
        r"\b(?:opens? to (?:scientific )?users|open to scientific users|ready for scientific users|(?:systems?|infrastructure) (?:is |are |go(?:es)? |now )*live|deployments? (?:in customers?[’']? data centers? )?(?:has|have) (?:already |also )?(?:begun|started)|now running at [A-Z][\w-]+|serving customers today|now delivering production|initial deployment pairs|are running models and workloads on|customers have deployed)\b",
    ),
    (
        "shipment_started",
        r"\b(?:has shipped|have shipped|(?:is|are) (?:now |already )?shipping|begins? (?:volume )?shipments?|starts? shipping|now shipping)\b",
    ),
    (
        "generally_available",
        r"\b(?:announced (?:the )?general availability|(?:is|are) (?:now |already )?(?:generally available|available for purchase)|available (?:today|now) (?:for|to))\b",
    ),
    (
        "product_announcement",
        r"\b(?:launch(?:es|ed)?|introduc(?:es|ed|ing)|unveil(?:s|ed)?|announces? a new|today announced [A-Z0-9]+ (?:Space Computing|Platform))\b",
    ),
    (
        "demonstration",
        r"\b(?:showcas(?:e|es|ed)|demonstrat(?:e|es|ed)|preview(?:s|ed)?|proof.of.concept|prototype|demonstration)\b",
    ),
    (
        "research_result",
        r"\b(?:research breakthrough|error.correction breakthrough|benchmark results|new decoding algorithm|new quantum algorithm|publishes? (?:a |new )?(?:paper|research|benchmark)|achieves? .{1,35} (?:benchmark|speedup))\b",
    ),
    (
        "collaboration",
        r"\b(?:partner(?:s|ed)? with|partnership|collaborat(?:e|es|ed|ion)|codesign(?:ing)?|joint engineering)\b",
    ),
    (
        "future_roadmap",
        r"\b(?:roadmap|plans? to (?:deploy|ship|launch|purchase)|(?:is|are) expected to (?:deploy|power|ship|launch)|will be (?:generally )?available|will (?:deploy|ship|establish a reference architecture))\b",
    ),
)
STAGES = [(name, re.compile(pattern, re.I)) for name, pattern in STAGES]
TECH = re.compile(
    r"\b(?:AI|agentic|agents|software|platform|systems?|comput(?:e|er|ing)|supercomput(?:er|ing)|quantum|chips?|processors?|inference|semiconductors?|GPUs?|CPUs?|infrastructure|hardware|robot(?:ics|s)?|algorithm|model(?:s)?|devices?|technology|prototype|satellites?|sensors?|batter(?:y|ies)|energy storage|networking|release version)\b",
    re.I,
)
FINANCIAL = re.compile(
    r"\b(?:reports?|announces?) (?:its )?(?:(?:first|second|third|fourth|annual|quarterly).{0,25}financial results|financial results for (?:the )?(?:first|second|third|fourth|fiscal))\b",
    re.I,
)
FORECAST = re.compile(
    r"\b(?:will|would|may|might|could|intend(?:s|ed)?|expect(?:s|ed)?|plans? to|targets? to|hopes? to|proposes? to|aims? to|seeks? to|(?:has |have )?(?:not|never)|yet to|rumou?red to|scheduled to|failed to)\b",
    re.I,
)
EXTERNAL = re.compile(
    r"\b(?:analyst|price target|downgrade|upgrade|reportedly|rumou?r|what to expect|is expected to announce|according to a report)\b",
    re.I,
)
CONTRACT = re.compile(
    r"\b(?:won|signed|secured|awarded|received)\s+(?:a\s+|an\s+)?(?:firm\s+|binding\s+)?\$([\d,]+(?:\.\d+)?)\s*(billion|million|thousand)?\s+(?:purchase order|contract)\b",
    re.I,
)
SCHEMA = "technology_milestones_v4"
MAX_BYTES = 3_000_000


def _clock():
    return datetime.now(UTC).isoformat()


def _hash(data):
    return sha256(data).hexdigest()


def _time(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Missing timezone")
    return dt.astimezone(UTC)


def _issuer_aliases(symbol, security_name):
    base = re.split(
        r"\s+-\s+|,|\s+(?:Inc\.?|Corp\w*|Ltd\.?|plc|Common|Ordinary|Class [A-Z])\b",
        security_name,
        maxsplit=1,
        flags=re.I,
    )[0]
    return sorted(
        {s for s in (symbol, base, NAMES.get(symbol)) if s and len(s) >= 2},
        key=len,
        reverse=True,
    )


def _subject(headline, aliases, official):
    name = r"(?<!\w)(?:" + "|".join(map(re.escape, aliases)) + r")(?!\w)"
    if not aliases or not re.search(name, headline, re.I):
        return False
    if official:
        return True
    # A third-party headline must directly attribute a verb to this issuer, including
    # the final co-subject of an explicitly coordinated announcement.
    m = re.match(r"^(?:\$)?" + name, headline, re.I)
    if m:
        after = headline[m.end() :].lstrip(" ,")
        return bool(
            re.match(
                r"(?:(?:Inc\.?|Corp\.?|plc)\s*[, ]*)?(?:Launches|Introduces|Showcases|Unveils|Opens|Releases|Reports|Ships|Begins|Secures|Announces|Collaborates|Partners|Publishes|Demonstrates|Is Now Shipping)\b",
                after,
                re.I,
            )
        )
    return bool(
        re.match(
            r"^[\w.& -]{2,45} and "
            + name
            + r"\s+(?:collaborate|launch|introduce|announce|partner|demonstrate)\b",
            headline,
            re.I,
        )
    )


def _find_stages(text):
    found = set()
    for name, pattern in STAGES:
        for m in pattern.finditer(text):
            if name not in {"future_roadmap", "collaboration"}:
                # Test the local clause before the verb; a later forward-looking clause
                # must not erase an already completed shipment in the same paragraph.
                before = re.split(
                    r"[;:.!?]|,\s*(?:but|while|whereas|and)\s+|\bbut\b",
                    text[: m.start()],
                    flags=re.I,
                )[-1]
                if FORECAST.search(" ".join(before.split()[-7:])) or (
                    name == "product_announcement"
                    and re.search(r"\bto\s*$", before, re.I)
                ):
                    continue
            found.add(name)
    return [name for name, _ in STAGES if name in found]


def _contract_amounts(clauses, aliases):
    amounts = set()
    for clause in clauses:
        for match in CONTRACT.finditer(clause):
            if match[0].lower().startswith("signed") and match[0].lower().endswith(
                "purchase order"
            ):
                continue  # The issuer may be the buyer.
            before = clause[: match.start()].strip()
            # Restrict attribution to an explicit recipient at the start of the clause.
            if not any(
                re.fullmatch(
                    re.escape(a)
                    + r"(?:,? (?:Inc\.|Corporation|Corp\.|plc))?(?: (?:has|was|today))?",
                    before,
                    re.I,
                )
                for a in aliases
            ):
                continue
            scale = {None: 1, "thousand": 1000, "million": 10**6, "billion": 10**9}[
                (match[2] or "").lower() or None
            ]
            amounts.add(int(Decimal(match[1].replace(",", "")) * scale))
    return sorted(amounts)


# Product references are deliberately restricted to the two verified issuer feeds.
# Other issuers retain descriptive stage labels without this eligibility flag.
PRODUCT = {
    "NVDA": r"(?:NVIDIA\s+(?:GB300(?: NVL72)?|RTX Spark|GPUs?|Vera Rubin(?: NVL72)?|Dynamo|CUDA|Blackwell)|Vera Rubin NVL72)",
    "AMD": r"(?:AMD\s+(?:EPYC|Instinct|Helios|Radeon|Ryzen|ROCm)|Helios(?= now running at Meta))",
}
PRODUCT_TAIL = r"(?:[™®]|\s+(?:SP7|MI[0-9A-Z]+|NVL72|CPU(?:-based)?|GPU(?:-based)?|server|processors?|systems?|platforms?|laptops?|racks?|rackscale|solutions?|chips?)){0,7}"


def _attribution(symbol, text_blocks):
    product = PRODUCT.get(symbol)
    if not product:
        return None, None
    brand = r"\b" + product + PRODUCT_TAIL + r"\b[™®]?"
    rules = (
        (
            "customer_deployment",
            (
                rf"{brand} (?:is )?now running at [a-z0-9]+",
                rf"\b(?:customers|enterprises) have (?:already )?deployed {brand}",
                rf"\b(?:initial|customer|production) deployment (?:pairs|uses|runs) {brand}",
                rf"\b(?:are|is) running (?:models|workloads)(?: and workloads)? on (?:the first |the |new )?{brand}",
                rf"\b(?:is now delivering production|is now live).{{1,95}}?powered by {brand}",
                rf"\b{symbol}-powered [a-z0-9 -]{{1,55}} opens? to (?:scientific )?users",
            ),
        ),
        (
            "shipment_started",
            (
                rf"{brand} (?:has shipped|have shipped|(?:(?:is|are) )?(?:now )?shipping)\b",
                rf"\bsystems powered by (?:[0-9a-z]+ Gen )?{brand} are (?:now )?shipping",
            ),
        ),
        (
            "generally_available",
            (
                rf"{brand} (?:is|are) (?:now )?generally available",
                rf"\b(?:announced|announces) (?:the )?general availability of (?:the )?(?:[0-9a-z]+ Gen )?{brand}",
            ),
        ),
    )
    for stage, patterns in rules:
        for text in text_blocks:
            for sentence in re.split(
                r"(?<=[.!?;])\s+|\s+(?:but|whereas|while)\s+", text, flags=re.I
            ):
                # Remove a descriptive appositive only, without bridging a different actor.
                normal = re.sub(
                    r", the (?:most|first|new) [^,.;:]{1,75},", "", sentence, flags=re.I
                )
                for pattern in patterns:
                    match = re.search(pattern, normal, re.I)
                    if not match:
                        continue
                    before = re.split(r"[,;:]", normal[: match.start()])[-1]
                    if FORECAST.search(
                        " ".join(before.split()[-8:])
                    ) or FORECAST.search(match[0]):
                        continue
                    return stage, _hash(sentence.encode())
    return None, None


def classify_technology(headline, symbol, security_name, *, official=False):
    if not headline or EXTERNAL.search(headline) or not TECH.search(headline):
        return None
    if not _subject(headline, _issuer_aliases(symbol, security_name), official):
        return None
    stages = _find_stages(headline)
    if not stages:
        return None
    result = _result(
        stages,
        stages,
        _contract_amounts([headline], _issuer_aliases(symbol, security_name)),
    )
    if official:
        level, digest = _attribution(symbol, [headline])
        result.update(
            operating_evidence_attributable=bool(level),
            attributable_stage=level,
            attributable_evidence_sha256=digest,
        )
    return result


def _result(headline_stages, stages, amounts):
    return {
        "stage": stages[0],
        "effective_stage": stages[0],
        "headline_stage": next(iter(headline_stages), None),
        "observed_stages": stages,
        "issuer_confirmed": True,
        "product_or_operating_evidence": any(
            s in stages
            for s in ("customer_deployment", "shipment_started", "generally_available")
        ),
        "contract_values_usd": amounts,
        "contract_value_usd": amounts[0] if len(amounts) == 1 else None,
        "direction": 0,
        "operating_evidence_attributable": False,
        "attributable_stage": None,
        "attributable_evidence_sha256": None,
    }


def assess_issuer_page(headline, symbol, paragraphs):
    if re.search(
        r"\b(?:to acquire|completes? (?:the )?acquisition|board appoints|CEO transition|supply chain commitments)\b",
        headline,
        re.I,
    ):
        return None
    title = classify_technology(headline, symbol, NAMES[symbol], official=True)
    is_financial = bool(FINANCIAL.search(headline))
    if not (
        title
        or is_financial
        or (
            TECH.search(headline)
            and _subject(headline, _issuer_aliases(symbol, NAMES[symbol]), True)
        )
    ):
        return None
    by_stage = {}
    for paragraph in paragraphs:
        # Explicit completed operational language may occur in a short bullet whose
        # product is named by the headline. General earnings prose needs its own anchor.
        if is_financial and not TECH.search(paragraph):
            continue
        for stage in _find_stages(paragraph):
            if stage == "product_announcement" and not TECH.search(paragraph):
                continue
            by_stage.setdefault(stage, _hash(paragraph.encode()))
    merged = {*(title or {}).get("observed_stages", []), *by_stage}
    if is_financial:
        # A routine financial release may contain several unrelated release highlights.
        # Retain independently evidenced operating milestones only.
        merged &= {
            "customer_deployment",
            "shipment_started",
            "generally_available",
            "research_result",
        }
    stages = [n for n, _ in STAGES if n in merged]
    if not stages:
        return None
    clauses = [
        s for paragraph in paragraphs for s in re.split(r"(?<=[.!?])\s+", paragraph)
    ]
    classifier = _result(
        (title or {}).get("observed_stages", []),
        stages,
        _contract_amounts(clauses, _issuer_aliases(symbol, NAMES[symbol])),
    )
    level, digest = _attribution(symbol, [headline, *paragraphs])
    return {
        **classifier,
        "operating_evidence_attributable": bool(level),
        "attributable_stage": level,
        "attributable_evidence_sha256": digest,
        "body_evidence_sha256": {k: by_stage[k] for k in stages if k in by_stage},
        "disclosure_type": "earnings_release" if is_financial else "technology_release",
    }


class ArticleText(HTMLParser):
    """Collect source paragraphs and summary bullets inside the issuer article only."""

    def __init__(self, symbol):
        super().__init__(convert_charrefs=True)
        self.symbol = symbol
        self.stack = []
        self.article_depth = None
        self.block_depth = None
        self.parts = []
        self.paragraphs = []
        self.ended = False

    def handle_starttag(self, tag, attrs):
        if tag in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            return
        self.stack.append(tag)
        if self.article_depth is None and not self.ended:
            if (
                self.symbol == "NVDA"
                and "article-body" in dict(attrs).get("class", "").split()
            ) or (self.symbol == "AMD" and tag == "article"):
                self.article_depth = len(self.stack)
        if (
            self.article_depth is not None
            and self.block_depth is None
            and tag in {"p", "li", "h2", "h3", "h4"}
        ):
            self.block_depth = len(self.stack)
            self.parts = []

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        depth = len(self.stack) - self.stack[::-1].index(tag)
        if self.block_depth is not None and depth <= self.block_depth:
            text = " ".join("".join(self.parts).split())
            if re.search(
                r"^(?:About (?:AMD|NVIDIA)|Supporting Resources|Certain statements in this (?:press release|release)|Forward.Looking Statements|Cautionary Statement)",
                text,
                re.I,
            ):
                self.ended = True
                self.article_depth = None
            if text and not self.ended:
                self.paragraphs.append(text)
            self.block_depth = None
        if self.article_depth is not None and depth <= self.article_depth:
            self.article_depth = None
        del self.stack[depth - 1 :]

    def handle_data(self, data):
        if self.block_depth is not None and not self.ended:
            self.parts.append(data)


def _fetch(url, timeout):
    # curl's total transfer deadline also bounds a server trickling bytes. The
    # subprocess timeout independently bounds DNS, connect and response handling.
    try:
        response = subprocess.run(
            [
                "curl",
                "--disable",
                "--proto",
                "=https",
                "--max-redirs",
                "0",
                "--max-time",
                str(timeout),
                "--max-filesize",
                str(MAX_BYTES),
                "--fail",
                "--silent",
                "--user-agent",
                "Quant.ai issuer disclosure research",
                url,
            ],
            capture_output=True,
            timeout=timeout,
            check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise OSError("Official page transfer unavailable") from exc
    if len(response.stdout) > MAX_BYTES:
        raise ValueError("Oversize issuer page")
    return response.stdout


def _record(db, entry, fetch, clock):
    symbol, url = entry["symbol"], entry["url"]
    parsed = urlsplit(url)
    if (
        symbol not in HOSTS
        or parsed.scheme != "https"
        or parsed.netloc != HOSTS[symbol]
    ):
        return None
    now = clock()
    available = entry["available_at_utc"]
    if max(
        _time(available),
        _time(entry["published_at_utc"]),
        _time(entry["first_received_at_utc"]),
    ) > _time(now):
        return None
    feed_kind = entry.get("observation_kind") or "unknown"
    previous = db.execute(
        "SELECT checked, payload FROM latest WHERE url=? AND feed_version=? AND classifier=?",
        (url, entry["version"], SCHEMA),
    ).fetchone()
    if previous and 0 <= (_time(now) - _time(previous[0])).total_seconds() < 3600:
        return json.loads(previous[1])
    # A new parser may reuse the same recent canonical source bytes; its classification
    # clock will still be new. A content refresh never moves the first receipt forward.
    prior_body = db.execute(
        "SELECT v.body, v.received, l.checked FROM latest l JOIN versions v ON v.id=json_extract(l.payload,'$.version') WHERE l.url=? AND l.feed_version=?",
        (url, entry["version"]),
    ).fetchone()
    if prior_body and 0 <= (_time(now) - _time(prior_body[2])).total_seconds() < 3600:
        body = zlib.decompress(prior_body[0])
        received = prior_body[1]
    else:
        body = fetch(url)
        received = clock()
    parser = ArticleText(symbol)
    parser.feed(body.decode("utf-8"))
    parser.close()
    if not parser.paragraphs:
        raise ValueError("Issuer article content missing")
    assessment = assess_issuer_page(entry["headline"], symbol, parser.paragraphs)
    raw_digest = _hash(body)
    body_version = _hash(
        json.dumps(
            parser.paragraphs, ensure_ascii=False, separators=(",", ":")
        ).encode()
    )
    identity = _hash(
        json.dumps(
            [symbol, url, entry["version"], SCHEMA, parser.paragraphs],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    )
    classified = clock()
    with db:
        db.execute(
            "INSERT OR IGNORE INTO versions VALUES (?,?,?,?,?)",
            (identity, raw_digest, received, classified, zlib.compress(body, 5)),
        )
        digest, first_seen, first_classified = db.execute(
            "SELECT raw_sha,received,ready FROM versions WHERE id=?", (identity,)
        ).fetchone()
        start = db.execute(
            "SELECT value FROM metadata WHERE key='activated'"
        ).fetchone()[0]
        body_kind = (
            feed_kind
            if _time(entry["published_at_utc"]) >= _time(start)
            else "initial_inventory"
        )
        # Body revisions are distinct even when the publisher did not update the feed.
        earlier = db.execute(
            "SELECT 1 FROM body_history WHERE url=? AND body_version<>?",
            (url, body_version),
        ).fetchone()
        if earlier:
            body_kind = "revised"
        db.execute(
            "INSERT OR IGNORE INTO body_history VALUES (?,?,?,?)",
            (url, body_version, first_seen, body_kind),
        )
        original_seen, body_kind = db.execute(
            "SELECT received,kind FROM body_history WHERE url=? AND body_version=?",
            (url, body_version),
        ).fetchone()
        result = {
            "feed_observation_kind": feed_kind,
            "body_observation_kind": body_kind,
            "symbol": symbol,
            "url": url,
            "published_at_utc": entry["published_at_utc"],
            "headline_first_received_at_utc": entry["first_received_at_utc"],
            "body_first_received_at_utc": original_seen,
            "classified_at_utc": first_classified,
            "available_at_utc": max(
                (available, first_seen, first_classified), key=_time
            ),
            "version": identity,
            "source_sha256": digest,
            "assessment": assessment,
        }
        db.execute(
            "INSERT OR REPLACE INTO latest VALUES (?,?,?,?,?)",
            (url, entry["version"], SCHEMA, classified, json.dumps(result)),
        )
    return result


def capture_technology(
    source_snapshot,
    archive,
    *,
    max_articles=30,
    max_seconds=25,
    fetch=None,
    clock=_clock,
):
    """Read official IR bodies, caching source revisions and genuine first-classification times."""
    archive = Path(archive)
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (archive / ".capture.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            latest = archive / "latest.json"
            prior = (
                json.loads(latest.read_bytes())
                if latest.exists()
                else {
                    "schema_version": SCHEMA,
                    "captured_at_utc": clock(),
                    "pages": [],
                    "errors": [],
                    "deferred": [],
                    "stage_counts": {},
                }
            )
            return {**prior, "partial": True, "concurrent_scan_in_progress": True}
        return _capture_locked(
            source_snapshot, archive, max_articles, max_seconds, fetch, clock
        )


def _capture_locked(source_snapshot, archive, max_articles, max_seconds, fetch, clock):
    rows, errors, deferred = [], [], []
    deadline = time.monotonic() + max_seconds
    with sqlite3.connect(archive / "technology.sqlite", timeout=40) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY, raw_sha TEXT, received TEXT, ready TEXT, body BLOB)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS latest(url TEXT PRIMARY KEY, feed_version TEXT, classifier TEXT, checked TEXT, payload TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS body_history(url TEXT, body_version TEXT, received TEXT, kind TEXT, PRIMARY KEY(url,body_version))"
        )
        db.execute("INSERT OR IGNORE INTO metadata VALUES ('activated',?)", (clock(),))
        db.commit()
        db.execute(
            "CREATE TABLE IF NOT EXISTS attempts(url TEXT PRIMARY KEY,feed_version TEXT,attempt TEXT,failed INTEGER)"
        )
        unique = {}
        for item in sorted(
            source_snapshot["issuer_news"],
            key=lambda r: r["published_at_utc"],
            reverse=True,
        ):
            if item["symbol"] in HOSTS:
                unique.setdefault(item["url"], item)
        selected = list(unique.values())[:max_articles]
        attempts = {
            row[0]: row[1:]
            for row in db.execute(
                "SELECT url,feed_version,attempt,failed FROM attempts"
            )
        }
        # Serve cache hits independently of the network budget. For unresolved URLs
        # rotate oldest/untried first, with revised publisher URLs treated as new.
        selected.sort(
            key=lambda i: (
                attempts.get(i["url"], (None, "", 0))[1]
                if attempts.get(i["url"], (None, "", 0))[0] == i["version"]
                else ""
            )
        )
        for item in selected:
            url = item["url"]
            now = clock()
            cached = db.execute(
                "SELECT checked,payload FROM latest WHERE url=? AND feed_version=? AND classifier=?",
                (url, item["version"], SCHEMA),
            ).fetchone()
            if cached and 0 <= (_time(now) - _time(cached[0])).total_seconds() < 3600:
                if _time(item["available_at_utc"]) <= _time(now):
                    rows.append(json.loads(cached[1]))
                continue
            attempt = attempts.get(url)
            delay = bool(
                attempt
                and attempt[0] == item["version"]
                and attempt[2]
                and 0 <= (_time(now) - _time(attempt[1])).total_seconds() < 300
            )
            remaining = deadline - time.monotonic()
            if delay or remaining <= 0.05:
                deferred.append(
                    {
                        "symbol": item["symbol"],
                        "url": url,
                        "reason": "retry_backoff" if delay else "time_budget",
                    }
                )
                continue
            failure = 0
            try:
                getter = fetch or (
                    lambda url: _fetch(
                        url, min(6, max(0.01, deadline - time.monotonic()))
                    )
                )
                row = _record(db, item, getter, clock)
                if row:
                    rows.append(row)
            except (OSError, ValueError, UnicodeError) as exc:
                failure = 1
                errors.append(
                    {"symbol": item["symbol"], "url": url, "type": type(exc).__name__}
                )
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO attempts VALUES (?,?,?,?)",
                    (url, item["version"], now, failure),
                )
    from scheduled_610_capture import atomic_json

    result = {
        "schema_version": SCHEMA,
        "captured_at_utc": clock(),
        "pages": rows,
        "errors": errors,
        "deferred": deferred,
        "partial": bool(errors or deferred or len(selected) < len(unique)),
        "stage_counts": dict(
            Counter(r["assessment"]["stage"] for r in rows if r["assessment"])
        ),
        "scope": "Each technology stage summarizes issuer-reported text. Sales, contract size and a profitable direction require separate evidence.",
    }
    atomic_json(archive / "latest.json", result)
    return result


if __name__ == "__main__":
    from scheduled_610_capture import atomic_json

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--snapshot",
        type=Path,
        default=Path.home()
        / "Library/Application Support/QuantAI/market-discovery/sources/latest.json",
    )
    p.add_argument(
        "--archive",
        type=Path,
        default=Path.home()
        / "Library/Application Support/QuantAI/market-discovery/archive/technology-disclosures",
    )
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = capture_technology(json.loads(args.snapshot.read_bytes()), args.archive)
    if args.output:
        atomic_json(args.output, result)
    print(
        json.dumps(
            {
                "captured_at": result["captured_at_utc"],
                "pages": len(result["pages"]),
                "errors": len(result["errors"]),
                "stages": result["stage_counts"],
            }
        )
    )
