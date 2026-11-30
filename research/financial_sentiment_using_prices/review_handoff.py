"""Export only independently validated reviewer files, never the bundle parent.

This prepares a local artifact. It does not send it, authenticate a reviewer,
fill declarations/labels, evaluate attribution, or infer historical clocks.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import zipfile

try:
    from . import blinded_move_review as blind
    from . import whitelist_abstention as control
except ImportError:
    import blinded_move_review as blind
    import whitelist_abstention as control


MEMBERS = ("REVIEW_INSTRUCTIONS.txt", "review_packet.json")
BUNDLE_OUTPUTS = {"reviewer/review_packet.json", "custodian/original_packet.json",
                  "custodian/evidence.json", "custodian/generation_source.py",
                  "custodian/move_attribution_source.py"}
INSTRUCTIONS = """Independent human review packet

Open review_packet.json and copy its annotation_template into a separate review
file, retaining packet_id. Only a real independent human completes the reviewer
declaration, review time, evidence, rationale and verdicts after their review.
No declaration or answer has been supplied by this preparation tool.

Do not access model predictions, rankings or custodian/parent directories.
This package includes the entire declared retained source scope, not a selected
or ranked candidate list. Its coverage is incomplete. A headline is not a full
article. Vendor-reported dates, exact publication/version clocks and actual
capture receipt are distinct; unknown historical clocks remain unknown. A later
capture does not establish historical availability or company relevance.

Use uncertain (cannot assess) when evidence is inadequate. Missing evidence is
not unexplained truth. An unexplained verdict needs documented coverage review,
references and rationale. An attributed verdict needs supporting source IDs and
references; sources outside this package may be identified explicitly.

Software preparation does not establish reviewer independence or source truth.
Keep the original packet unchanged and return your completed review separately.
""".encode()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def checked_file(bundle, name):
    path = bundle / name
    if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(bundle)
            or path.stat().st_size > 64 * 1024 * 1024):
        raise ValueError("Require a materialized non-symlink bundle file: " + name)
    return path.read_bytes()


def reviewer_zip(packet_raw):
    files = {"review_packet.json": packet_raw, "REVIEW_INSTRUCTIONS.txt": INSTRUCTIONS}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in MEMBERS:
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100600 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, files[name])
    return stream.getvalue()


def export_handoff(bundle, baseline, registration_path, output, *, allow_synthetic=False):
    bundle, baseline, registration_path, output = map(Path, (bundle, baseline, registration_path, output))
    if bundle.is_symlink() or baseline.is_symlink() or output.exists():
        raise ValueError("Require materialized inputs and a new private handoff directory")
    bundle = bundle.resolve()
    output = output.resolve()
    for name in ["reviewer", "custodian"]:
        if (bundle / name).is_symlink() or not (bundle / name).is_dir():
            raise ValueError("Require separate non-symlink reviewer/custodian directories")
    if {p.name for p in (bundle / "reviewer").iterdir()} != {".gitignore", "review_packet.json"}:
        raise ValueError("Unexpected reviewer files; do not export a potentially contaminated directory")
    if checked_file(bundle, "reviewer/.gitignore") != b"*\n":
        raise ValueError("Unexpected reviewer metadata file")
    registration_raw = registration_path.read_bytes()
    registration = blind._json(registration_raw)
    implementations = {"builder_sha256": Path(blind.__file__),
                       "whitelist_sha256": Path(control.__file__),
                       "evaluator_sha256": Path(control.attribution.__file__)}
    implementation_raw = {key: p.read_bytes() for key, p in implementations.items()}
    for key, raw in implementation_raw.items():
        if blind.sha256(raw) != registration[key]:
            raise ValueError("Registered implementation changed: " + key)
    raw = {name: checked_file(bundle, name) for name in BUNDLE_OUTPUTS}
    manifest_raw = checked_file(bundle, "custodian/manifest.json")
    manifest = blind._json(manifest_raw)
    if set(manifest.get("outputs_sha256", {})) != BUNDLE_OUTPUTS:
        raise ValueError("Unexpected or missing custodian output paths")
    for name, data in raw.items():
        if blind.sha256(data) != manifest["outputs_sha256"][name]:
            raise ValueError("Bundle file hash mismatch: " + name)
    if (blind.sha256(raw["custodian/generation_source.py"]) != registration["builder_sha256"]
            or blind.sha256(raw["custodian/move_attribution_source.py"]) != registration["evaluator_sha256"]):
        raise ValueError("Bundle implementation differs from the registered version")
    reviewer, expected = blind.build_packet(raw["custodian/original_packet.json"], raw["custodian/evidence.json"],
        packet_sha256=registration["packet_sha256"], evidence_sha256=registration["evidence_sha256"])
    if (set(manifest) != set(expected) | {"outputs_sha256", "artifact_hashes_verified"}
            or any(manifest[key] != value for key, value in expected.items())
            or manifest["artifact_hashes_verified"] is not True):
        raise ValueError("Custodian identity/packet binding differs from the pinned source projection")
    reviewer_raw = raw["reviewer/review_packet.json"]
    if reviewer_raw != blind._encode(reviewer):
        raise ValueError("Reviewer fields, cohort, evidence or blank template differ from the safe projection")
    if reviewer["synthetic"] and not allow_synthetic:
        raise ValueError("Synthetic review packets are test-only and require explicit API opt-in")
    if (len(reviewer["cases"]) != registration["expected_cases"]
            or len(reviewer["source_documents"]) != registration["expected_sources"]
            or reviewer["coverage"] != registration["coverage"]
            or registration["archive_file_allowlist"] != list(MEMBERS)):
        raise ValueError("Registered cohort/source coverage or export allowlist differs")
    original = blind._json(raw["custodian/original_packet.json"])
    case_ids = [case["move_id"] for case in original["cases"]]
    baseline_raw = baseline.read_bytes()
    if blind.sha256(baseline_raw) != registration["baseline_sha256"]:
        raise ValueError("Frozen prediction hash mismatch")
    predictions = blind._json(baseline_raw)
    if not isinstance(predictions, list) or not predictions:
        raise ValueError("Require complete predictions frozen before handoff")
    frozen_at = predictions[0].get("frozen_at")
    control.validate_predictions(predictions, expected_case_ids=case_ids, frozen_at=frozen_at)
    prepared_at = utc_now()
    if control.attribution.aware(frozen_at) > control.attribution.aware(prepared_at):
        raise ValueError("Predictions must be frozen before packet preparation")
    archive_raw = reviewer_zip(reviewer_raw)
    module_raw = Path(__file__).read_bytes()
    # Recheck only files already read; no directory traversal or whole-parent copy.
    for name, data in raw.items():
        if checked_file(bundle, name) != data:
            raise ValueError("Bundle changed during handoff preparation")
    if (checked_file(bundle, "custodian/manifest.json") != manifest_raw
            or baseline.read_bytes() != baseline_raw or registration_path.read_bytes() != registration_raw
            or any(path.read_bytes() != implementation_raw[key] for key, path in implementations.items())):
        raise ValueError("Frozen inputs or implementation changed during handoff preparation")
    if any(p.resolve().is_relative_to(output) for p in [bundle, baseline, registration_path]):
        raise ValueError("Output would contain/overwrite an input")
    files = {"reviewer_only.zip": archive_raw, "handoff_registration.json": registration_raw,
             "handoff_source.py": module_raw, ".gitignore": b"*\n"}
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in files.items():
        with (output / name).open("xb") as stream:
            stream.write(data)
        (output / name).chmod(0o600)
    receipt = {"status": "prepared_not_released_not_reviewed", "prepared_at": prepared_at,
        "synthetic": reviewer["synthetic"], "cases": len(reviewer["cases"]),
        "sources": len(reviewer["source_documents"]), "coverage": reviewer["coverage"],
        "packet_sha256": registration["packet_sha256"], "evidence_sha256": registration["evidence_sha256"],
        "review_packet_id": expected["review_packet_id"], "reviewer_sha256": blind.sha256(reviewer_raw),
        "baseline_sha256": blind.sha256(baseline_raw), "baseline_frozen_at": frozen_at,
        "archive_sha256": blind.sha256(archive_raw), "archive_members": list(MEMBERS),
        "share_only": "reviewer_only.zip; never the bundle or handoff parent directories",
        "independent_human_gold_created": False, "reviewer_declaration_prefilled": False,
        "human_reviewed_moves": 0, "metrics": None, "false_attribution_rate": None,
        "independence_authenticated": False, "source_truth_or_historical_availability_inferred": False,
        "released_or_sent": False, "output_sha256": {name: blind.sha256(data) for name, data in files.items()}}
    (output / "custodian_receipt.json").write_bytes(blind._encode(receipt))
    (output / "custodian_receipt.json").chmod(0o600)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["bundle", "baseline", "registration", "output"]:
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    result = export_handoff(args.bundle, args.baseline, args.registration, args.output)
    print(json.dumps({key: result[key] for key in ["status", "cases", "sources", "archive_sha256",
        "archive_members", "independent_human_gold_created", "false_attribution_rate", "released_or_sent"]}))


if __name__ == "__main__":
    main()
