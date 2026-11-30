"""Score issuer-led news headlines with the pinned 610 FinBERT snapshot."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

from event_extraction import COMPANY_NAMES, company_clauses, extract_article
from sentiment_model import FinBertTone

UNIVERSE = ("NVDA", "SNDK", "TSLA")
ALIASES = {
    symbol: r"\b(?:" + "|".join((symbol, *COMPANY_NAMES[symbol])) + r")\b"
    for symbol in UNIVERSE
}
ISSUER = {s: re.compile(r"^\s*(?:the\s+)?" + a, re.I) for s, a in ALIASES.items()}
MENTION = {s: re.compile(a, re.I) for s, a in ALIASES.items()}
SPECULATIVE = re.compile(
    r"[?？]|\b(?:can|could|might|may|would|if|rumou?r\w*|reportedly|whether|"
    r"expected\s+to|analysts?\s+expects?|unconfirmed|in\s+talks|sources?\s+(?:say|said))\b",
    re.I,
)
MOVE = (
    r"ris(?:e|es|ing)|rose|fall(?:s|ing)?|fell|gain\w*|los(?:e|es|ing)|lost|"
    r"jump\w*|surge\w*|soar\w*|slid(?:e|es|ing)?|slip\w*|drop\w*|"
    r"rall(?:y|ies|ied|ying)|dip\w*|climb\w*|plung\w*|tumb\w*|sink\w*|"
    r"sank|sunk|spik\w*|retreat\w*|rebound\w*|declin\w*|trad(?:e|es|ing)\s+(?:up|down|higher|lower)|"
    r"(?:end|close|open)\w*\s+(?:up|down|higher|lower)|up|down|higher|lower"
)
PRICE_MOVE = re.compile(
    rf"\b(?:shares?|stocks?|share\s+price)\s+(?:\w+\s+){{0,2}}(?:{MOVE})\b", re.I
)
DIRECT_MOVE = re.compile(
    rf"^\s+(?:{MOVE})\b\s+(?:by\s+)?(?:[\d.$]|after\b|amid\b|as\b|on\b)", re.I
)
FIELDS = ("id", "created_at", "updated_at", "actual_received_at", "source")
HERE = Path(__file__).resolve().parent


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def prepare(row):
    """Return exact first eligible 610 company clause, metadata, and exclusion reason."""
    headline = row["headline"]
    if row.get("headline_truncated"):
        return None, None, "headline_truncated"
    symbol = next((s for s in UNIVERSE if ISSUER[s].match(headline)), None)
    if symbol is None:
        return None, None, "issuer_not_leading"
    if symbol not in row["symbols"]:
        return None, None, "issuer_not_tagged"
    if any(MENTION[s].search(headline) for s in UNIVERSE if s != symbol):
        return None, None, "multiple_target_issuers"
    if SPECULATIVE.search(headline):
        return None, None, "speculative_or_question"
    remainder = headline[ISSUER[symbol].match(headline).end() :]
    if PRICE_MOVE.search(headline) or DIRECT_MOVE.match(remainder):
        return None, None, "share_price_commentary"
    clauses = company_clauses({"headline": headline}, symbol)
    if not clauses:
        return None, None, "no_610_company_clause"
    clause = clauses[0]
    event = extract_article(
        {
            "headline": clause,
            **{k: row[k] for k in ("id", "symbols", "created_at", "updated_at")},
        },
        symbol,
    )
    metadata = {k: row[k] for k in FIELDS}
    metadata.update(
        symbol=symbol,
        text_hash=digest(clause),
        headline_hash=digest(headline),
        event_type=event["event_type"],
        claim_kind=event["claim_kind"],
        company_clause_count=len(clauses),
    )
    return clause, metadata, None


def write_rows(path, rows):
    temporary = path.with_suffix(".tmp")
    with (
        temporary.open("wb") as out,
        gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as zipped,
    ):
        for row in rows:
            zipped.write(
                (json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n").encode()
            )
    temporary.replace(path)


def load_pinned_model(snapshot):
    model = FinBertTone(offline=True, cached_snapshot=snapshot)
    expected = json.loads((HERE / "finbert_2023_protocol.json").read_text())["finbert"]
    for key in (
        "model_id",
        "revision",
        "model_sha256",
        "tokenizer_sha256",
        "config_sha256",
    ):
        if model.metadata[key] != expected[key]:
            raise ValueError(f"Pinned 610 model mismatch: {key}")
    return model


def score_prepared(model, eligible):
    """Score issuer clauses prepared by this module with the same input checks."""
    predictions = model.predict([clause for clause, _ in eligible])
    if len(predictions) != len(eligible):
        raise ValueError("Incomplete prediction batch")
    scored = []
    for (_, meta), pred in zip(eligible, predictions):
        probs = pred["scores"]
        if (
            meta["text_hash"] != pred["input_sha256"]
            or abs(sum(probs.values()) - 1) > 1e-5
        ):
            raise ValueError("Inconsistent FinBERT result")
        scored.append(
            {
                **meta,
                **probs,
                "score": probs["positive"] - probs["negative"],
                "label": pred["label"],
                "token_count": pred["input_tokens"],
                "input_truncated": pred["truncated"],
            }
        )
    return scored


def run(input_path, output, snapshot, *, batch_size=8):
    if batch_size not in (1, 8):
        raise ValueError(
            "Use batch size 1 for individual inference or 8 for the original comparison"
        )
    with gzip.open(input_path, "rt") as source:
        rows = [json.loads(line) for line in source]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Expected unique article IDs")
    eligible, excluded = [], []
    for row in rows:
        clause, meta, reason = prepare(row)
        if reason:
            excluded.append({"id": row["id"], "reason": reason})
        else:
            eligible.append((clause, meta))
    model = load_pinned_model(snapshot)
    print(f"Running pinned model on {len(eligible)} eligible articles", flush=True)
    scored = []
    for offset in range(0, len(eligible), batch_size):
        scored.extend(score_prepared(model, eligible[offset : offset + batch_size]))
    output.mkdir(parents=True, exist_ok=True)
    scored_path, excluded_path = (
        output / "scored.jsonl.gz",
        output / "score_excluded.jsonl.gz",
    )
    write_rows(scored_path, scored)
    write_rows(excluded_path, excluded)
    receipt = {
        "research_status": "Retrospective publisher-time proxy. Historical arrival unobserved.",
        "scored_at": datetime.now(timezone.utc).isoformat(),
        "article_counts": {
            "input": len(rows),
            "eligible": len(scored),
            "excluded": len(excluded),
        },
        "by_symbol": dict(Counter(r["symbol"] for r in scored)),
        "by_label": dict(Counter(r["label"] for r in scored)),
        "by_reason": dict(Counter(r["reason"] for r in excluded)),
        "model": model.metadata,
        "inference_batch_size": batch_size,
        "input_sha256": sha256(input_path.read_bytes()).hexdigest(),
        "output_sha256": sha256(scored_path.read_bytes()).hexdigest(),
        "excluded_sha256": sha256(excluded_path.read_bytes()).hexdigest(),
        "code_sha256": {
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in (
                Path(__file__),
                HERE / "event_extraction.py",
                HERE / "sentiment_model.py",
            )
        },
        "text": "First verbatim 610 company clause of a tagged issuer-led headline. No summary or body input.",
        "probabilities": "All three text-tone probabilities are preserved, including neutral.",
    }
    temporary = output / "score_receipt.tmp"
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    temporary.replace(output / "score_receipt.json")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument(
        "--batch-size",
        type=int,
        choices=(1, 8),
        default=8,
        help="Use 1 for forward-compatible independent inference or 8 for the original comparison",
    )
    args = parser.parse_args()
    print(
        run(args.input, args.output, args.snapshot, batch_size=args.batch_size)[
            "article_counts"
        ]
    )
