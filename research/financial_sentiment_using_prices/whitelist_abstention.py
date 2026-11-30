"""Offline, typed whitelist inputs and a frozen noncausal abstention control.

Never detect/reselect moves, infer missing clocks, consume gold, or claim causes.
Deterministic content is separate from each run's actual preparation time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

try:
    from . import move_attribution as attribution
except ImportError:
    import move_attribution as attribution


METHOD_ID = "strict-clock-abstention-control-v1"
CASE_FIELDS = ("move_id", "symbol", "interval_start", "interval_end")
SOURCE_FIELDS = ("news_id", "declared_vendor_symbol", "source_ref", "entity_verified",
                 "historical_availability_verified", "published_at", "version_at", "received_at")
ROW_FIELDS = {"move_id", "decision", "news_id", "method", "frozen_at", "abstention_reason"}
REASONS = {"insufficient_verified_pre_move_evidence", "method_cannot_make_causal_claim"}


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("Duplicate JSON key")
            value[key] = item
        return value
    def invalid(value):
        raise ValueError("Nonfinite JSON constant")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def string(value, name, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError("Require a scalar string: " + name)
    return value


def ordered_ids(rows, field, expected, name):
    if not isinstance(rows, list) or not isinstance(expected, list):
        raise ValueError("Require identity lists: " + name)
    ids = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Require identity objects: " + name)
        ids.append(string(row.get(field), name))
    for value in expected:
        string(value, "expected " + name)
    if len(set(expected)) != len(expected) or len(set(ids)) != len(ids) or ids != expected:
        raise ValueError("Missing, duplicate, extra or reordered identities: " + name)
    return ids


def whitelist_inputs(packet, evidence, *, source_symbol, expected_case_ids, expected_source_ids):
    """Construct all admitted containers anew; no recursive dictionary passthrough.

    Expected identities must come from separately pinned custodian inputs. Extra
    outcome/gold fields are discarded. Nested values in scalar slots fail rather
    than carrying labels through an allowed field name.
    """
    if (not isinstance(packet, dict) or type(packet.get("schema_version")) is not int
            or packet["schema_version"] != 1 or not isinstance(evidence, dict)
            or type(evidence.get("schema_version")) is not int or evidence["schema_version"] != 1):
        raise ValueError("Require saved packet and evidence schema version 1")
    source_symbol = string(source_symbol, "declared vendor symbol")
    ordered_ids(packet.get("cases"), "move_id", expected_case_ids, "cases")
    ordered_ids(evidence.get("documents"), "news_id", expected_source_ids, "sources")
    if not expected_case_ids:
        raise ValueError("Require the nonempty frozen cohort")
    hours = attribution.finite(packet.get("preceding_hours"), "preceding hours", positive=True)
    cases = []
    for row in packet["cases"]:
        case = {key: string(row.get(key), "case " + key) for key in CASE_FIELDS}
        if case["symbol"] != source_symbol:
            raise ValueError("Case symbol differs from the independently frozen source scope")
        if attribution.aware(case["interval_end"]) <= attribution.aware(case["interval_start"]):
            raise ValueError("Require a positive, exact event interval")
        cases.append(case)
    sources = []
    for row in evidence["documents"]:
        source = {"news_id": string(row.get("news_id"), "news identity"),
                  "declared_vendor_symbol": source_symbol,
                  "source_ref": string(row.get("source_ref"), "source reference", empty=True)}
        for key in ["entity_verified", "historical_availability_verified"]:
            if type(row.get(key)) is not bool:
                raise ValueError("Require explicit Boolean " + key)
            source[key] = row[key]
        for key in ["published_at", "version_at", "received_at"]:
            if key not in row:
                raise ValueError("Missing explicit clock field: " + key)
            value = row[key]
            # No parsing, replacement or promotion of unknown/date-only clocks.
            source[key] = None if value is None else string(value, key)
        sources.append(source)
    return {"preceding_hours": hours, "cases": cases, "sources": sources}


def generate_content(inputs):
    """No outcome input and no causal model: always explicitly withhold judgment."""
    if (not isinstance(inputs, dict) or set(inputs) != {"preceding_hours", "cases", "sources"}
            or not isinstance(inputs["cases"], list) or not isinstance(inputs["sources"], list)):
        raise ValueError("Unexpected method input container")
    expected_cases = [c["move_id"] for c in inputs["cases"]]
    expected_sources = [s["news_id"] for s in inputs["sources"]]
    # Revalidate the typed whitelist, including for callers bypassing extraction.
    for case in inputs["cases"]:
        if set(case) != set(CASE_FIELDS):
            raise ValueError("Unexpected case method fields")
    for source in inputs["sources"]:
        if set(source) != set(SOURCE_FIELDS):
            raise ValueError("Unexpected source method fields")
    symbol = inputs["cases"][0]["symbol"] if inputs["cases"] else ""
    rebuilt = whitelist_inputs({"schema_version": 1, "preceding_hours": inputs["preceding_hours"],
                               "cases": inputs["cases"]},
                              {"schema_version": 1, "documents": inputs["sources"]},
                              source_symbol=symbol, expected_case_ids=expected_cases,
                              expected_source_ids=expected_sources)
    if rebuilt != inputs or any(s["declared_vendor_symbol"] != symbol for s in inputs["sources"]):
        raise ValueError("Method input differs from the typed whitelist")
    news = [{"news_id": s["news_id"], "symbols": [s["declared_vendor_symbol"]],
             **{key: s[key] for key in ["source_ref", "entity_verified", "historical_availability_verified",
                                       "published_at", "version_at", "received_at"]}}
            for s in inputs["sources"]]
    # Reuse strict eligibility on the saved identity/window projection; no detector.
    screened = attribution.prepare_review({"moves": inputs["cases"], "counts": {}, "parameters": {}},
                                          news, preceding_hours=inputs["preceding_hours"])
    decisions, screening = [], []
    for case in screened["cases"]:
        count = len(case["candidates"])
        reason = "method_cannot_make_causal_claim" if count else "insufficient_verified_pre_move_evidence"
        decisions.append({"move_id": case["move_id"], "decision": "abstain", "news_id": None,
                          "method": METHOD_ID, "abstention_reason": reason})
        screening.append({"move_id": case["move_id"], "eligible_source_count": count,
                          "excluded_news_counts": case["excluded_news_counts"]})
    return decisions, screening, screened


def validate_predictions(rows, *, expected_case_ids, frozen_at):
    attribution.aware(frozen_at)
    ordered_ids(rows, "move_id", expected_case_ids, "prediction coverage/order")
    for row in rows:
        if (set(row) != ROW_FIELDS or row["decision"] != "abstain" or row["news_id"] is not None
                or row["method"] != METHOD_ID or not isinstance(row["abstention_reason"], str)
                or row["abstention_reason"] not in REASONS or row["frozen_at"] != frozen_at):
            raise ValueError("Prediction differs from the registered abstention contract")
        attribution.aware(row["frozen_at"])


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def freeze(root, registration_path, output):
    root, registration_path, output = Path(root).resolve(), Path(registration_path).resolve(), Path(output).resolve()
    registration_raw = registration_path.read_bytes()
    generation_raw = Path(__file__).read_bytes()
    registration = load(registration_raw)
    kinds = {"packet", "evidence", "source_rows", "scope_audit", "method_protocol", "output_contract",
             "nov9_receipt", "nov10_receipt"}
    if set(registration["inputs"]) != kinds or output.exists():
        raise ValueError("Require all pinned inputs and a new private output directory")
    blobs, paths = {}, {}
    for kind, ref in registration["inputs"].items():
        path = (root / ref["path"]).resolve()
        if not path.is_relative_to(root) or path.is_relative_to(output):
            raise ValueError("Input path escapes root or would be overwritten")
        raw = path.read_bytes()
        if digest(raw) != ref["sha256"]:
            raise ValueError("Frozen input hash mismatch: " + kind)
        blobs[kind], paths[kind] = raw, path
    dependency = Path(attribution.__file__).resolve()
    dependency_raw = dependency.read_bytes()
    if digest(dependency_raw) != registration["expected_evaluator_sha256"]:
        raise ValueError("Strict eligibility/evaluator implementation changed")
    packet, evidence = load(blobs["packet"]), load(blobs["evidence"])
    rows, scope = load(blobs["source_rows"]), load(blobs["scope_audit"])
    protocol, contract = load(blobs["method_protocol"]), load(blobs["output_contract"])
    expected_cases = contract["row_schema"]["properties"]["move_id"]["enum"]
    expected_sources = [row["news_id"] for row in rows["rows"]]
    if (protocol["method_id"] != METHOD_ID or registration["fixed_method_id"] != METHOD_ID
            or protocol["allowed_future_method_inputs"] != {"case": list(CASE_FIELDS), "packet": ["preceding_hours"],
                                                           "source": list(SOURCE_FIELDS)}
            or set(protocol["output_row_exact_fields"]) != ROW_FIELDS
            or scope["scope"] != {"symbol": registration["source_symbol"],
                                   "selector": "all_complete_exact_symbol_rows_in_retained_prefix",
                                   "date_filter": None, "candidate_filter": None}
            or len(expected_cases) != registration["expected_case_count"]
            or len(expected_sources) != registration["expected_source_count"]
            or scope["normalized_rows_verified"] != registration["expected_old_normalized_count"]
            or protocol["fixed_cohort_count"] != len(expected_cases)
            or protocol["source_rows"] != len(expected_sources)):
        raise ValueError("Method, scope or identity counts differ from the frozen contract")
    properties = contract["row_schema"]["properties"]
    if (set(properties) != ROW_FIELDS or set(contract["row_schema"]["required"]) != ROW_FIELDS
            or contract["row_schema"]["additionalProperties"] is not False
            or properties["decision"] != {"const": "abstain"} or properties["news_id"] != {"type": "null"}
            or properties["method"] != {"const": METHOD_ID}
            or set(properties["abstention_reason"]["enum"]) != REASONS
            or contract["expected_case_count"] != len(expected_cases)):
        raise ValueError("Output schema differs from the registered abstention contract")
    for key, kind in [("saved_packet_sha256", "packet"), ("source_evidence_sha256", "evidence"),
                      ("source_rows_sha256", "source_rows"), ("nov9_validation_receipt_sha256", "nov9_receipt")]:
        if protocol["input_pins"][key] != digest(blobs[kind]):
            raise ValueError("Method protocol input binding differs")
    inputs = whitelist_inputs(packet, evidence, source_symbol=registration["source_symbol"],
                              expected_case_ids=expected_cases, expected_source_ids=expected_sources)
    decisions, screening, screened = generate_content(inputs)
    content = {"whitelisted_inputs.json": encode(inputs), "decision_payload.json": encode(decisions)}
    # Actual run time is generated here, never inferred from source/historical dates.
    frozen_at = utc_now()
    predictions = [{**row, "frozen_at": frozen_at} for row in decisions]
    validate_predictions(predictions, expected_case_ids=expected_cases, frozen_at=frozen_at)
    evaluation = attribution.evaluate_attributions(screened, predictions)
    assert evaluation["metrics"] is None and evaluation["human_reviewed_moves"] == 0
    files = {**content, "predictions.json": encode(predictions), "screening.json": encode(screening),
             "evaluation.json": encode(evaluation), "execution_registration.json": registration_raw,
             "method_protocol.json": blobs["method_protocol"], "output_contract.json": blobs["output_contract"],
             "generation_source.py": generation_raw, "eligibility_evaluator_source.py": dependency_raw,
             ".gitignore": b"*\n"}
    for kind, path in paths.items():
        if path.read_bytes() != blobs[kind]:
            raise ValueError("Input changed during freeze: " + kind)
    if (registration_path.read_bytes() != registration_raw or dependency.read_bytes() != dependency_raw
            or Path(__file__).read_bytes() != generation_raw):
        raise ValueError("Registration or implementation changed during freeze")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, raw in files.items():
        with (output / name).open("xb") as stream:
            stream.write(raw)
        (output / name).chmod(0o600)
    receipt = {"status": "frozen_noncausal_abstention_control_awaiting_independent_review",
               "method_id": METHOD_ID, "frozen_at": frozen_at,
               "analysis_kind": registration["analysis_kind"],
               "content_sha256": {name: digest(raw) for name, raw in content.items()},
               "run_files_sha256": {name: digest(raw) for name, raw in files.items()},
               "input_sha256": {kind: digest(raw) for kind, raw in blobs.items()},
               "cases": len(predictions), "sources": len(inputs["sources"]),
               "eligible_source_counts": [c["eligible_source_count"] for c in screening],
               "abstained_cases": len(predictions), "unexplained_claims": 0, "attribution_claims": 0,
               "human_gold_created": False, "human_reviewed_moves": 0, "metrics": None,
               "false_attribution_rate": None, "source_coverage": "incomplete",
               "historical_clocks_or_availability_inferred": False,
               "causal_prediction_model": False, "alpha_evidence": False}
    (output / "manifest.json").write_bytes(encode(receipt))
    (output / "manifest.json").chmod(0o600)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["root", "registration", "output"]:
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    receipt = freeze(args.root, args.registration, args.output)
    print(json.dumps({key: receipt[key] for key in ["status", "cases", "sources", "abstained_cases",
        "attribution_claims", "unexplained_claims", "false_attribution_rate", "content_sha256"]}))


if __name__ == "__main__":
    main()
