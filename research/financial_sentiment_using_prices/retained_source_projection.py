"""Freeze the complete retained company corpus; never infer historical clocks.

Offline only. The saved cohort binds the audit, never the source selection.
This is an incomplete retrospective corpus, not predictions or human gold.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True,
                       allow_nan=False) + "\n").encode()


def load(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    def invalid(value):
        raise ValueError("Nonfinite JSON constant")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def exact_clock(value):
    if not isinstance(value, str):
        raise ValueError("Require actual aware capture receipt")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Capture receipt must be timezone aware")
    return parsed


def parse_prefix(raw):
    """Keep record ordinals, including quoted multiline records, not line numbers.

    Conservatively omit an unterminated final record. Malformed complete records
    fail the entire projection rather than silently thinning the source scope.
    """
    reader = csv.reader(io.StringIO(raw.decode("utf-8")), strict=True)
    try:
        header = next(reader)
    except StopIteration as exc:
        raise ValueError("Missing CSV header") from exc
    if (len(set(header)) != len(header) or any(not x for x in header)
            or not {"Date", "Article_title", "Stock_symbol", "Url"} <= set(header)):
        raise ValueError("Unexpected or duplicate CSV columns")
    parsed, partial = [], False
    try:
        for index, fields in enumerate(reader):
            parsed.append((index, fields))
    except csv.Error as exc:
        if str(exc) != "unexpected end of data":
            raise ValueError("Malformed CSV, not a truncated final record") from exc
        partial = True
    if not partial and parsed and not raw.endswith((b"\n", b"\r")):
        parsed.pop()
        partial = True
    if any(len(fields) != len(header) for _, fields in parsed):
        raise ValueError("Malformed complete CSV record")
    return [(index, dict(zip(header, fields))) for index, fields in parsed], partial


def project_sources(prefix_raw, manifest_raw, protocol_raw, *, pins):
    """Pure deterministic projection; no cohort, candidate, price or label input."""
    blobs = {"capture/news_prefix.csv": prefix_raw, "capture/manifest.json": manifest_raw,
             "capture/protocol.json": protocol_raw}
    for name, raw in blobs.items():
        if digest(raw) != pins.get(name):
            raise ValueError("Frozen input hash mismatch: " + name)
    manifest, protocol = load(manifest_raw), load(protocol_raw)
    symbol = protocol["symbol"]
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}", symbol):
        raise ValueError("Require an exact registered company ticker")
    if (manifest.get("source") != protocol.get("source")
            or manifest.get("revision") != protocol.get("revision")):
        raise ValueError("Source revision does not match the registered capture")
    if (manifest.get("protocol_sha256") != digest(protocol_raw)
            or manifest.get("files_sha256", {}).get("protocol.json") != digest(protocol_raw)
            or manifest.get("files_sha256", {}).get("news_prefix.csv") != digest(prefix_raw)):
        raise ValueError("Capture manifest does not bind source bytes")
    requests = [r for r in manifest["requests"] if r.get("file") == "news_prefix.csv"]
    if len(requests) != 1:
        raise ValueError("Require one retained prefix receipt")
    receipt = requests[0]
    if (receipt.get("status") not in (200, 206) or receipt.get("sha256") != digest(prefix_raw)
            or receipt.get("retained_bytes") != len(prefix_raw)):
        raise ValueError("Prefix receipt does not match retained bytes")
    received = receipt["response_received_at"]
    if exact_clock(received) < exact_clock(receipt["started_at"]):
        raise ValueError("Receipt predates the actual request")
    match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", receipt.get("content_range", ""))
    if not match or int(match[1]) + 1 != len(prefix_raw) or int(match[2]) < len(prefix_raw):
        raise ValueError("Require an audited retained byte range starting at zero")
    records, partial = parse_prefix(prefix_raw)
    if (manifest.get("prefix_rows") != len(records)
            or manifest.get("partial_trailing_record_discarded") is not partial):
        raise ValueError("Parser counts disagree with the original capture")
    artifacts = [{"artifact_id": key, "path": "sources/" + name, "sha256": digest(raw)}
                 for key, name, raw in [("csv-prefix", "capture/news_prefix.csv", prefix_raw),
                     ("capture-manifest", "capture/manifest.json", manifest_raw),
                     ("capture-protocol", "capture/protocol.json", protocol_raw)]]
    documents, provenance = [], []
    prefix_sha256 = digest(prefix_raw)
    blank_dates = 0
    for index, row in records:
        if row["Stock_symbol"] != symbol:
            continue
        # Do not deduplicate titles, filter on dates, or consult model eligibility.
        if not row["Article_title"].strip():
            raise ValueError("Scoped empty text cannot be silently omitted")
        reported_date = row["Date"][:10]
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", reported_date):
                raise ValueError("Not a reported ISO date")
            date.fromisoformat(reported_date)
        except ValueError:
            reported_date = None
            blank_dates += 1
        news_id = f"{symbol}:{index}"
        source_ref = row["Url"] or f"urn:fnspid:{prefix_sha256}:record:{index}"
        document = {"news_id": news_id, "text": row["Article_title"],
                    "text_kind": "headline_only", "source_ref": source_ref,
                    "reported_date": reported_date, "published_at": None, "version_at": None,
                    "received_at": received, "entity_verified": False,
                    "historical_availability_verified": False,
                    "provenance_refs": [a["artifact_id"] for a in artifacts]}
        documents.append(document)
        provenance.append({"news_id": news_id, "source_row_index": index,
                           "position_kind": "zero_based_csv_record_after_header_not_line_or_byte_offset",
                           "source": manifest["source"], "revision": manifest["revision"],
                           "source_archive_sha256": prefix_sha256,
                           "decoded_row_sha256": digest(encode(row)),
                           "text_sha256": digest(row["Article_title"].encode()),
                           "raw_vendor_date_string": row["Date"], "reported_date": reported_date,
                           "vendor_exact_clock_status": "unverified_not_promoted_to_publication_clock"})
    if not documents:
        raise ValueError("Registered exact ticker absent from retained prefix")
    evidence = {"schema_version": 1, "synthetic": False, "coverage": "incomplete",
                "artifacts": artifacts, "documents": documents}
    audit = {"scope": {"symbol": symbol,
                       "selector": "all_complete_exact_symbol_rows_in_retained_prefix",
                       "date_filter": None, "candidate_filter": None},
             "complete_retained_records": len(records), "scoped_records": len(documents),
             "other_symbol_records": len(records) - len(documents),
             "partial_trailing_record_discarded": partial,
             "retained_bytes": len(prefix_raw), "dataset_reported_bytes": int(match[2]),
             "reported_date_min": min((d["reported_date"] for d in documents if d["reported_date"]), default=None),
             "reported_date_max": max((d["reported_date"] for d in documents if d["reported_date"]), default=None),
             "unknown_reported_dates": blank_dates, "actual_received_at": received,
             "published_at_known": 0, "version_at_known": 0,
             "verified_historical_availability": 0, "independent_entity_verification": 0,
             "coverage": "incomplete", "selection_independent_of_model_candidates": True,
             "limitations": ["Already inspected retrospective development data, not a blind test",
                 "Complete only for the declared retained exact-ticker prefix scope; not company, market or event coverage",
                 "Other-company spillovers and sources outside the prefix are not covered",
                 "Reported vendor timestamp strings are not verified publication/version clocks",
                 "Later capture is not historical availability; vendor ticker is not independent entity relevance",
                 "Only headlines are projected; no missing body is generated",
                 "Missing evidence and zero eligible candidates are not unexplained truth",
                 "No cost or return evidence is created; assumed scenarios are not verified borrowing/impact charges"]}
    return evidence, {"schema_version": 1, "rows": provenance}, audit


def freeze(run, registration_path, output):
    run, registration_path, output = Path(run).resolve(), Path(registration_path).resolve(), Path(output).resolve()
    registration_raw = registration_path.read_bytes()
    registration = load(registration_raw)
    pins = registration["input_sha256"]
    required = {"capture/manifest.json", "capture/news_prefix.csv", "capture/protocol.json",
                "capture/news.json", "capture/prices_000.json", "capture/calendar.json",
                "attribution_review/move_review_packet.json", "attribution_review/evaluation_receipt.json"}
    if set(pins) != required:
        raise ValueError("Require all eight registered original provenance artifacts")
    if output.exists():
        raise ValueError("Require a new private output directory")
    inputs = {}
    for name, expected in pins.items():
        path = (run / name).resolve()
        if not path.is_relative_to(run) or path.is_relative_to(output):
            raise ValueError("Input path escapes run or would be overwritten")
        raw = path.read_bytes()
        if digest(raw) != expected:
            raise ValueError("Frozen input hash mismatch: " + name)
        inputs[name] = raw
    evidence, rows, audit = project_sources(inputs["capture/news_prefix.csv"],
        inputs["capture/manifest.json"], inputs["capture/protocol.json"], pins=pins)
    if registration["scope"] != audit["scope"] or registration["coverage"] != "incomplete":
        raise ValueError("Registration scope differs from the independent selector")
    packet = load(inputs["attribution_review/move_review_packet.json"])
    cases = packet["cases"]
    ids = [c["move_id"] for c in cases]
    if (packet.get("schema_version") != 1 or len(ids) != registration["expected_saved_case_count"]
            or len(set(ids)) != len(ids) or any(c["symbol"] != audit["scope"]["symbol"] for c in cases)):
        raise ValueError("Saved cohort identity/count/company mismatch")
    source_by_index = {r["source_row_index"]: d for r, d in zip(rows["rows"], evidence["documents"])}
    row_by_index = {r["source_row_index"]: r for r in rows["rows"]}
    normalized = load(inputs["capture/news.json"])
    seen = set()
    for row in normalized:
        index = row["source_row_index"]
        if index in seen or index not in source_by_index:
            raise ValueError("Missing or duplicate normalized source row")
        seen.add(index)
        d = source_by_index[index]
        original = row_by_index[index]
        if (row["headline"] != d["text"] or row["url"] != d["source_ref"]
                or row["symbol"] != audit["scope"]["symbol"] or row["source_date"] != d["reported_date"]
                or row["reported_timestamp"] != original["raw_vendor_date_string"]
                or row["response_received_at"] != d["received_at"]
                or row["historical_availability_verified"] is not False):
            raise ValueError("Normalized source does not match retained raw provenance")
    audit.update(saved_cohort_count=len(ids), saved_cohort_sha256=pins["attribution_review/move_review_packet.json"],
                 ordered_saved_ids_sha256=digest(encode(ids)), normalized_rows_verified=len(normalized),
                 ordered_saved_ids_encoding="ASCII indent-2 JSON plus final newline",
                 real_reviewer_packet_created=False, predictions_created=False, human_gold_created=False)
    existing = {a["path"] for a in evidence["artifacts"]}
    for name, raw in sorted(inputs.items()):
        if "sources/" + name not in existing:
            evidence["artifacts"].append({"artifact_id": name.replace("/", ":"),
                                          "path": "sources/" + name, "sha256": digest(raw)})
    files = {"source_evidence.json": encode(evidence), "source_rows.json": encode(rows),
             "scope_audit.json": encode(audit), "registration.json": registration_raw,
             "generation_source.py": Path(__file__).read_bytes(), ".gitignore": b"*\n",
             **{"sources/" + name: raw for name, raw in inputs.items()}}
    for name, raw in inputs.items():
        if (run / name).read_bytes() != raw:
            raise ValueError("Source changed during projection")
    if registration_path.read_bytes() != registration_raw:
        raise ValueError("Registration changed during projection")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, raw in files.items():
        target = output / name
        parents = list(target.relative_to(output).parents)[:-1]
        for parent in reversed(parents):
            (output / parent).mkdir(mode=0o700, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
        target.chmod(0o600)
    receipt = {"status": "retained_source_projection_frozen_not_human_review",
               "completed_at": datetime.now(timezone.utc).isoformat(),
               "output_sha256": {name: digest(raw) for name, raw in files.items()},
               "input_sha256": pins, "source_count": len(evidence["documents"]),
               "cohort_count": len(ids), "coverage": "incomplete", "predictions_created": False,
               "human_gold_created": False, "reviewer_packet_created": False}
    (output / "manifest.json").write_bytes(encode(receipt))
    (output / "manifest.json").chmod(0o600)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["run", "registration", "output"]:
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    receipt = freeze(args.run, args.registration, args.output)
    print(json.dumps({k: receipt[k] for k in ["status", "source_count", "cohort_count", "coverage"]}))


if __name__ == "__main__":
    main()
