"""Point-in-time issuer headline novelty for the participation-sizing research ledger."""

from __future__ import annotations

import gzip
import json
import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import groupby, islice
from pathlib import Path

if __package__:
    from . import capture_opening_sentiment as capture
    from . import observed_opening_sentiment as observed
    from .research_opening_sentiment import COMMON, direction, instant, market_open
else:
    import capture_opening_sentiment as capture
    import observed_opening_sentiment as observed
    from research_opening_sentiment import COMMON, direction, instant, market_open


DEFAULT_ARCHIVE = Path(__file__).resolve().parents[1] / ".local_backups"
LOOKBACK = 10
AGE = timedelta(hours=4)
STEP = timedelta(minutes=5)


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _clause_key(text):
    # Preserve numbers, signs, punctuation and word order. Do not fit on future text.
    normal = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return sha256(normal.encode()).hexdigest()


@dataclass
class Version:
    article_id: str
    version: str
    published: datetime
    updated: datetime
    received: datetime
    symbol: str | None
    clause_key: str | None
    scored: datetime | None = None
    score: float | None = None
    sign: int = 0
    retired: datetime | None = field(default=None, init=False)
    prior_count: int = field(default=0, init=False)
    repeated_id: str | None = field(default=None, init=False)


class NewsTimeline:
    """Freeze novelty at first text availability; make the score usable after review."""

    def __init__(self, versions, clock, *, end=None):
        self.clock = clock
        self.end = end
        self.by_symbol = defaultdict(list)
        self.last_received = sorted(v.received for v in versions)
        current = {}
        by_issuer = defaultdict(dict)
        events = sorted((replace(v) for v in versions), key=lambda v: v.received)
        for at, group in groupby(events, key=lambda v: v.received):
            batch = {}
            for v in group:
                if not v.published <= v.updated <= v.received or (
                    v.scored and v.scored < v.received
                ):
                    raise ValueError("Invalid headline source or inference chronology")
                rank = (v.updated, v.received, v.version)
                if v.article_id not in batch or rank > batch[v.article_id][0]:
                    batch[v.article_id] = (rank, v)
            accepted = []
            for ident, (rank, v) in batch.items():
                previous = current.get(ident)
                if previous is not None:
                    if rank <= (previous.updated, previous.received, previous.version):
                        continue
                    previous.retired = at
                    if previous.symbol:
                        by_issuer[previous.symbol].pop(ident, None)
                current[ident] = v
                if v.symbol and v.clause_key:
                    accepted.append(v)
            # Every simultaneous arrival sees the same pre-batch history. The ID
            # tie-break orders earlier co-arrivals only for later observations.
            for v in accepted:
                prior = list(islice(reversed(by_issuer[v.symbol].values()), LOOKBACK))
                v.prior_count = len(prior)
                v.repeated_id = next(
                    (p.article_id for p in prior if p.clause_key == v.clause_key), None
                )
            for v in sorted(accepted, key=lambda x: x.article_id):
                by_issuer[v.symbol][v.article_id] = v
                self.by_symbol[v.symbol].append(v)
        self.times = {
            s: [v.received for v in rows] for s, rows in self.by_symbol.items()
        }

    def card(self, at, symbol):
        times = self.times.get(symbol, ())
        first = bisect_left(times, at - AGE)
        last = bisect_right(times, at)
        relevant = [
            v
            for v in self.by_symbol.get(symbol, ())[first:last]
            if v.published >= at - AGE and (v.retired is None or at < v.retired)
        ]
        reviewed = [v for v in relevant if v.scored is not None and v.scored <= at]
        result = dict(
            clock=self.clock,
            sign=0,
            source_id=None,
            version=None,
            issuer_clause_sha256=None,
            available_at=None,
            first_available_at=None,
            prior_compared=0,
            matched_prior_id=None,
        )
        if self.end and at > self.end:
            return dict(result, state="unknown_coverage")
        if not reviewed:
            if not self.last_received or at < self.last_received[0]:
                state = "unknown_coverage"
            elif self.clock == "observed" and bisect_left(
                self.last_received, at - AGE
            ) == bisect_right(self.last_received, at):
                state = "unknown_coverage"
            else:
                state = "no_eligible"
            return dict(result, state=state)
        # This matches the existing latest-headline selector: vendor revision
        # time dominates. Conflicting signs tied on revision time abstain.
        newest = max(v.updated for v in reviewed)
        tied = [v for v in reviewed if v.updated == newest]
        if {v.sign for v in tied} >= {-1, 1}:
            return dict(
                result,
                state="conflict",
                conflicting_ids=sorted(v.article_id for v in tied),
            )
        v = max(tied, key=lambda r: (r.published, r.article_id, r.version))
        if v.repeated_id is not None:
            state = "repeated"
        elif not v.sign:
            state = "neutral"
        elif v.prior_count < LOOKBACK:
            state = "insufficient_history"
        else:
            state = "fresh"
        return dict(
            result,
            state=state,
            sign=v.sign if state == "fresh" else 0,
            raw_sign=v.sign,
            score=v.score,
            source_id=v.article_id,
            version=v.version,
            issuer_clause_sha256=v.clause_key,
            available_at=v.scored.isoformat(),
            first_available_at=v.received.isoformat(),
            prior_compared=v.prior_count,
            matched_prior_id=v.repeated_id,
        )


def _checked_clause(raw, score):
    clause, meta, _ = capture.prepare(raw)
    if score is not None:
        if not clause or any(
            meta[k] != score[k]
            for k in (
                "symbol",
                "headline_hash",
                "text_hash",
                "id",
                "actual_received_at",
                "created_at",
                "updated_at",
                "source",
            )
        ):
            raise ValueError("Scored issuer clause differs from its raw version")
        if not (-1 <= score["score"] <= 1):
            raise ValueError("Invalid FinBERT score")
    return (meta["symbol"], _clause_key(clause)) if clause else (None, None)


def _observed_timeline(score_dir):
    if score_dir is None or not Path(score_dir).exists():
        return NewsTimeline([], "observed"), {"state": "missing_forward_archive"}
    directory = Path(score_dir)
    raw_dir = directory.parent.parent / "versions"
    if not raw_dir.is_dir():
        raise ValueError("Missing raw versions for the selected score pipeline")
    rows = observed.load_observations(directory)
    versions, raw_hashes = [], {}
    for row in rows:
        key = row["version_sha256"]
        path = raw_dir / (key + ".json")
        raw_hashes[path.name] = _digest(path)
        packet = json.loads(path.read_bytes())
        raw = packet["article"]
        identity = {
            k: raw.get(k)
            for k in (
                "id",
                "created_at",
                "updated_at",
                "source",
                "author",
                "url",
                "headline",
                "summary",
                "content",
            )
        }
        identity.update(id=str(raw["id"]), symbols=sorted(set(raw["symbols"])))
        if sha256(capture.encoded(identity)).hexdigest() != key or str(
            raw["id"]
        ) != str(row["id"]):
            raise ValueError("Forward raw article does not match the source version")
        received, updated, published = map(
            instant,
            (packet["actual_received_at"], raw["updated_at"], raw["created_at"]),
        )
        if (received, updated) != (row["received"], row["updated"]):
            raise ValueError("Forward raw and reviewed news clocks differ")
        text = " ".join(raw["headline"].split())
        normalized = dict(
            raw,
            id=str(raw["id"]),
            actual_received_at=packet["actual_received_at"],
            headline=text[:768],
            headline_truncated=len(text) > 768,
        )
        scored = row if row.get("status") == "scored" else None
        symbol, clause_key = _checked_clause(normalized, scored)
        versions.append(
            Version(
                str(raw["id"]),
                key,
                published,
                updated,
                received,
                symbol,
                clause_key,
                row["reviewed"] if scored else None,
                scored["score"] if scored else None,
                direction(scored) if scored else 0,
            )
        )
    receipt = dict(
        pipeline=directory.name,
        versions=len(versions),
        raw_sha256=raw_hashes,
        score_sha256={p.name: _digest(p) for p in sorted(directory.glob("*.json"))},
    )
    return NewsTimeline(versions, "observed"), receipt


def _proxy_timeline(base):
    score_dir = base / "single_inference/sources/news"
    score_path, raw_path = score_dir / "scored.jsonl.gz", base / "news/news.jsonl.gz"
    manifest = json.loads((score_dir / "score_receipt.json").read_bytes())
    hashes = dict(raw_sha256=_digest(raw_path), score_sha256=_digest(score_path))
    if (hashes["raw_sha256"], hashes["score_sha256"]) != (
        manifest["input_sha256"],
        manifest["output_sha256"],
    ):
        raise ValueError(
            "Historical headlines or scores differ from the single-inference manifest"
        )
    with gzip.open(score_path, "rt") as f:
        scores = {str(row["id"]): row for row in map(json.loads, f)}
    if len(scores) != manifest["n_scored"]:
        raise ValueError("Duplicate or missing archived headline scores")
    seen, versions = set(), []
    with gzip.open(raw_path, "rt") as f:
        for raw in map(json.loads, f):
            ident = str(raw["id"])
            if ident in seen:
                raise ValueError(
                    "Historical data require versioned replay for repeated article IDs"
                )
            seen.add(ident)
            updated, published = instant(raw["updated_at"]), instant(raw["created_at"])
            score = scores.pop(ident, None)
            symbol, key = _checked_clause(raw, score)
            if bool(symbol) != bool(score):
                raise ValueError(
                    "Historical eligibility differs from the archived scored universe"
                )
            available = updated + STEP
            versions.append(
                Version(
                    ident,
                    score["headline_hash"] if score else "",
                    published,
                    updated,
                    available,
                    symbol,
                    key,
                    available if score else None,
                    score["score"] if score else None,
                    direction(score) if score else 0,
                )
            )
    if scores or len(versions) != manifest["n_input"]:
        raise ValueError("Incomplete historical news reconstruction")
    scope = json.loads((base / "news/capture_scope.json").read_bytes())
    return NewsTimeline(versions, "vendor_proxy", end=instant(scope["end"])), dict(
        **hashes,
        raw_articles=len(versions),
        scored=manifest["n_scored"],
        capture_scope_sha256=_digest(base / "news/capture_scope.json"),
        score_receipt_sha256=_digest(score_dir / "score_receipt.json"),
    )


def _cutoff(day, slot):
    if type(slot) is not int or not 0 <= slot <= 77:
        raise ValueError("Expected a completed five-minute slot in [0, 77]")
    return market_open(str(day)) + STEP * (slot + 1)


def build_observed_participation_news(score_dir, day, *, as_of_slot=77):
    """Return only completed decision-slot cards from a locally captured forward archive."""
    if type(as_of_slot) is not int or not -1 <= as_of_slot <= 77:
        raise ValueError("Invalid observed cutoff")
    timeline, receipt = _observed_timeline(score_dir)
    cards = {
        (sym, i): timeline.card(_cutoff(day, i), sym)
        for i in range(as_of_slot + 1)
        for sym in sorted(COMMON)
    }
    return cards, receipt


def build_participation_news(days, archive=DEFAULT_ARCHIVE):
    """Return evidence(clock, day, symbol, completed_slot) for the frozen research data."""
    sessions = {str(d) for d in days}
    base = Path(archive) / "quant-sentiment-overlay-20261120"
    proxy, proxy_receipt = _proxy_timeline(base)
    report = base / "observed_at_close_final.json"
    pipeline = json.loads(report.read_bytes())["financial_sentiment"]["pipeline"]
    strict, strict_receipt = _observed_timeline(
        Path(archive) / "opening-sentiment-forward/scores" / pipeline
    )
    timelines = {"observed": strict, "vendor_proxy": proxy}

    def evidence(clock, day, symbol, decision_slot):
        if str(day) not in sessions or symbol not in COMMON:
            raise ValueError("Unknown replay date or issuer")
        return timelines[clock].card(_cutoff(day, decision_slot), symbol)

    return evidence, {
        "vendor_proxy": proxy_receipt,
        "observed": strict_receipt,
        "observed_pipeline_receipt_sha256": _digest(report),
        "lookback_distinct_issuer_articles": LOOKBACK,
        "headline_age_hours": 4,
    }
