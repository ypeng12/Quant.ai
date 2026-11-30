"""Build a private, model-blinded review bundle from a pinned, saved cohort.

No detection, retrieval, ranking, labeling, network or evaluation is performed.
The evidence corpus is supplied independently of model candidate selection.
Hashes bind bytes, not the truth of a source or a reviewer's independence.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re

try:
    from .move_attribution import aware, finite, identity
except ImportError:
    from move_attribution import aware, finite, identity


EVIDENCE_FIELDS = {"schema_version", "synthetic", "coverage", "artifacts", "documents"}
DOCUMENT_FIELDS = {"news_id", "text", "text_kind", "source_ref", "reported_date",
    "published_at", "version_at", "received_at", "entity_verified",
    "historical_availability_verified", "provenance_refs"}
REVIEWER_FIELDS = {"kind", "independent", "blinded_to_predictions", "reviewer_id", "reviewed_at"}
LABEL_FIELDS = {"move_id", "verdict", "acceptable_news_ids", "evidence_refs", "rationale"}
INSTRUCTIONS = [
    "Annotate independently without seeing model predictions, rankings or custodian files.",
    "The source corpus is not a ranked or eligible candidate list; coverage is a custodian declaration.",
    "Reported dates, exact publication/version clocks and actual receipt are distinct. Unknown clocks stay unknown.",
    "Later capture does not prove historical availability; a headline is not a full article.",
    "Use uncertain (cannot assess) when historical evidence is inadequate. Missing evidence is not unexplained gold.",
    "Use attributed only with acceptable source IDs and supporting references; external source IDs may be added.",
    "Use unexplained only after a documented coverage review, with evidence references and rationale.",
    "Leave nothing inferred from model output. Complete your own reviewer declaration only after independent human review.",
]


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Require a lowercase SHA-256 digest")
    return value


def _object(value, fields, name):
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("Unexpected or missing fields in " + name)
    return value


def _list(value, name):
    if not isinstance(value, list):
        raise ValueError("Require a list: " + name)
    return value


def _strings(value, name, *, nonempty=False):
    values = _list(value, name)
    for item in values:
        identity(item, name)
    if len(set(values)) != len(values) or (nonempty and not values):
        raise ValueError("Require distinct, nonempty " + name)
    return values


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("Nonfinite JSON constant: " + value)

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)


def _encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode()


def _opaque(prefix, original):
    # Identity order is independent of candidate order, model scores and answers.
    return prefix + sha256(original.encode())


def _clock(value):
    return None if value is None else aware(value).isoformat()


def build_packet(packet_bytes, evidence_bytes, *, packet_sha256, evidence_sha256):
    """Project pinned input bytes; the CLI additionally verifies local artifacts.

    The caller must obtain both expected digests from frozen custodian records,
    not invent a cohort from a count or substitute a detector rerun. Original
    model/candidate fields are never copied into the reviewer projection.
    """
    for raw, expected in [(packet_bytes, packet_sha256), (evidence_bytes, evidence_sha256)]:
        if not isinstance(raw, bytes) or sha256(raw) != _digest(expected):
            raise ValueError("Frozen input hash mismatch")
    packet, evidence = _json(packet_bytes), _json(evidence_bytes)
    if not isinstance(packet, dict) or type(packet.get("schema_version")) is not int or packet["schema_version"] != 1:
        raise ValueError("Require a saved move_review_packet schema version 1")
    _object(evidence, EVIDENCE_FIELDS, "evidence corpus")
    if type(evidence["schema_version"]) is not int or evidence["schema_version"] != 1:
        raise ValueError("Unknown evidence schema version")
    if (type(evidence["synthetic"]) is not bool or not isinstance(evidence["coverage"], str)
            or evidence["coverage"] not in {"not_audited", "incomplete", "audited"}):
        raise ValueError("Require explicit synthetic and coverage status")
    artifacts = {}
    for item in _list(evidence["artifacts"], "artifacts"):
        _object(item, {"artifact_id", "path", "sha256"}, "artifact")
        key = identity(item["artifact_id"], "artifact identity")
        relative = Path(identity(item["path"], "artifact path"))
        if key in artifacts or relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError("Require distinct artifacts with relative paths inside the evidence directory")
        _digest(item["sha256"])
        artifacts[key] = dict(item)
    if not artifacts:
        raise ValueError("Require retained provenance artifacts, even for an empty corpus")
    documents, news_map = [], {}
    for item in _list(evidence["documents"], "documents"):
        _object(item, DOCUMENT_FIELDS, "source document")
        original = identity(item["news_id"], "news identity")
        key = _opaque("source-", original)
        if key in news_map:
            raise ValueError("Duplicate source identity")
        news_map[key] = original
        identity(item["text"], "retained source text")
        identity(item["source_ref"], "source reference")
        if not isinstance(item["text_kind"], str) or item["text_kind"] not in {"headline_only", "full_text"}:
            raise ValueError("Require explicit text kind")
        reported = item["reported_date"]
        if reported is not None and (not isinstance(reported, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", reported)):
            raise ValueError("Require an ISO reported date or null")
        if reported is not None:
            date.fromisoformat(reported)
        for field in ["entity_verified", "historical_availability_verified"]:
            if type(item[field]) is not bool:
                raise ValueError("Require explicit Boolean " + field)
        refs = _strings(item["provenance_refs"], "provenance references", nonempty=True)
        if not set(refs) <= set(artifacts):
            raise ValueError("Unknown provenance reference")
        clocks = {field: _clock(item[field]) for field in ["published_at", "version_at", "received_at"]}
        times = list(clocks.values())
        order = "incomplete" if None in times else "consistent" if times == sorted(times) else "inconsistent"
        if item["historical_availability_verified"] and order != "consistent":
            raise ValueError("Verified availability requires consistent exact publication/version/receipt clocks")
        documents.append({"news_id": key, "text": item["text"], "text_kind": item["text_kind"],
            "source_ref": item["source_ref"], "reported_date": reported, **clocks,
            **{field + "_precision": "unknown" if value is None else "timezone_aware" for field, value in clocks.items()},
            "entity_verified": item["entity_verified"],
            "historical_availability_verified": item["historical_availability_verified"],
            "clock_order_status": order, "text_sha256": sha256(item["text"].encode())})
    cases, case_map = [], {}
    hours = finite(packet.get("preceding_hours"), "preceding window", positive=True)
    for item in _list(packet.get("cases"), "saved cases"):
        if not isinstance(item, dict):
            raise ValueError("Require case objects")
        original = identity(item.get("move_id"), "move identity")
        key = _opaque("case-", original)
        if key in case_map:
            raise ValueError("Duplicate move identity")
        case_map[key] = original
        symbol = item.get("symbol")
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z0-9.^_-]{1,32}", symbol):
            raise ValueError("Require a scalar ticker symbol")
        start, end = aware(item.get("interval_start")), aware(item.get("interval_end"))
        if end <= start:
            raise ValueError("Move interval must have positive duration")
        try:
            lower = start - timedelta(hours=hours)
        except OverflowError as exc:
            raise ValueError("Preceding window is out of range") from exc
        cases.append({"move_id": key, "symbol": symbol, "interval_start": start.isoformat(),
            "interval_end": end.isoformat(), "evidence_cutoff": start.isoformat(),
            "evidence_window_start": lower.isoformat()})
    if not cases:
        raise ValueError("Require a nonempty saved cohort")
    cases.sort(key=lambda row: row["move_id"])
    documents.sort(key=lambda row: row["news_id"])
    reviewer = {"schema_version": 1, "synthetic": evidence["synthetic"],
        "coverage": evidence["coverage"], "instructions": list(INSTRUCTIONS),
        "provenance_status": "Custodian-supplied source fields; hashes do not independently authenticate their meaning.",
        "cases": cases, "source_documents": documents}
    review_packet_id = sha256(_encode({"projection": reviewer,
        "packet_sha256": packet_sha256, "evidence_sha256": evidence_sha256}))
    reviewer["annotation_template"] = {"packet_id": review_packet_id,
        "reviewer": dict.fromkeys(sorted(REVIEWER_FIELDS)),
        "cases": [{"move_id": c["move_id"], "verdict": None, "acceptable_news_ids": [],
                   "evidence_refs": [], "rationale": None} for c in cases]}
    custodian = {"schema_version": 1, "synthetic": evidence["synthetic"],
        "packet_sha256": packet_sha256, "evidence_sha256": evidence_sha256,
        "reviewer_sha256": sha256(_encode(reviewer)), "review_packet_id": review_packet_id,
        "case_id_map": case_map, "news_id_map": news_map,
        "artifacts": list(artifacts.values()), "independent_human_gold_created": False}
    return reviewer, custodian


def restore_review(review, custodian, *, allow_synthetic=False):
    """Map an explicitly completed human review into the existing evaluator schema.

    This does not authenticate identity, grade labels, or freeze predictions.
    The evaluator still checks prediction coverage and pre-review freeze times.
    Synthetic conversion is opt-in solely for tests and remains marked synthetic.
    The synthetic: reviewer namespace is never valid on a non-synthetic packet,
    even with fixture opt-in; ordinary identities remain declared, not authenticated.
    """
    _object(review, {"packet_id", "reviewer", "cases"}, "completed review")
    if _digest(review["packet_id"]) != custodian["review_packet_id"]:
        raise ValueError("Review is not bound to this frozen reviewer packet")
    person = _object(review["reviewer"], REVIEWER_FIELDS, "reviewer declaration")
    if person["kind"] != "human" or person["independent"] is not True or person["blinded_to_predictions"] is not True:
        raise ValueError("Require an independent, blinded human declaration; model/assistant labels are not gold")
    identity(person["reviewer_id"], "reviewer identity")
    aware(person["reviewed_at"])
    if not custodian["synthetic"] and person["reviewer_id"].strip().casefold().startswith("synthetic:"):
        raise ValueError("Synthetic reviewer identities cannot label a non-synthetic packet")
    if custodian["synthetic"] and (not allow_synthetic or not person["reviewer_id"].startswith("synthetic:")):
        raise ValueError("Synthetic reviews are test-only and require explicit opt-in and synthetic: identity")
    seen, labels = set(), []
    for item in _list(review["cases"], "reviewed cases"):
        _object(item, LABEL_FIELDS, "review label")
        key = identity(item["move_id"], "review case identity")
        if key not in custodian["case_id_map"] or key in seen:
            raise ValueError("Unknown or duplicate reviewed move")
        seen.add(key)
        verdict = item["verdict"]
        if not isinstance(verdict, str) or verdict not in {"attributed", "unexplained", "uncertain"}:
            raise ValueError("Require an explicit verdict; uncertain means cannot assess")
        ids = _strings(item["acceptable_news_ids"], "acceptable source identities")
        if (verdict == "attributed") != bool(ids):
            raise ValueError("Verdict and acceptable source identities disagree")
        _strings(item["evidence_refs"], "evidence references", nonempty=True)
        identity(item["rationale"], "review rationale")
        restored = []
        for source in ids:
            if source.startswith("source-") and source not in custodian["news_id_map"]:
                raise ValueError("Unknown blinded source identity")
            restored.append(custodian["news_id_map"].get(source, source))
        if len(set(restored)) != len(restored):
            raise ValueError("Duplicate restored source identity")
        labels.append({**deepcopy(item), "move_id": custodian["case_id_map"][key], "acceptable_news_ids": restored})
    result = {"reviewer": deepcopy(person), "cases": labels}
    if custodian["synthetic"]:
        result["synthetic"] = True
    return result


def _read(path):
    if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Require a local file no larger than 64 MiB")
    return path.read_bytes()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["packet", "evidence", "output"]:
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ["packet-sha256", "evidence-sha256"]:
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    packet_path, evidence_path, output = args.packet.resolve(), args.evidence.resolve(), args.output.resolve()
    packet_bytes, evidence_bytes = _read(packet_path), _read(evidence_path)
    reviewer, custodian = build_packet(packet_bytes, evidence_bytes,
        packet_sha256=args.packet_sha256, evidence_sha256=args.evidence_sha256)
    # Artifact paths are custodian-only and cannot escape the retained evidence directory.
    inputs = {packet_path: args.packet_sha256, evidence_path: args.evidence_sha256}
    for artifact in custodian["artifacts"]:
        path = (evidence_path.parent / artifact["path"]).resolve()
        if not path.is_relative_to(evidence_path.parent) or sha256(_read(path)) != artifact["sha256"]:
            raise ValueError("Retained provenance artifact missing, outside evidence directory or hash changed")
        inputs[path] = artifact["sha256"]
    if output.exists() or any(path.is_relative_to(output) for path in inputs):
        raise ValueError("Output must be a new directory separate from input artifacts")
    module_path = Path(__file__)
    dependency_path = module_path.with_name("move_attribution.py")
    documents = {"reviewer/review_packet.json": _encode(reviewer),
        "custodian/original_packet.json": packet_bytes, "custodian/evidence.json": evidence_bytes,
        "custodian/generation_source.py": module_path.read_bytes(),
        "custodian/move_attribution_source.py": dependency_path.read_bytes()}
    custodian["artifact_hashes_verified"] = True
    custodian["outputs_sha256"] = {name: sha256(raw) for name, raw in documents.items()}
    documents["custodian/manifest.json"] = _encode(custodian)
    for path, expected in inputs.items():
        if sha256(_read(path)) != expected:
            raise ValueError("Input changed during packet construction")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ["reviewer", "custodian"]:
        (output / name).mkdir(mode=0o700)
        (output / name / ".gitignore").write_text("*\n")
    (output / ".gitignore").write_text("*\n")
    for name, raw in documents.items():
        with (output / name).open("xb") as stream:
            stream.write(raw)
        (output / name).chmod(0o600)
    summary = {"cases": len(reviewer["cases"]), "sources": len(reviewer["source_documents"]),
        "synthetic": reviewer["synthetic"], "independent_human_gold_created": False}
    print(json.dumps(summary))
    return summary


if __name__ == "__main__":
    main()
