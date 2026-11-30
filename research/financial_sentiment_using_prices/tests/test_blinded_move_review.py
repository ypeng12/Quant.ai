"""Synthetic packet contracts; no fixture is a market event or human gold."""
from copy import deepcopy
from contextlib import redirect_stdout
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE))
from blinded_move_review import build_packet, main, restore_review
from move_attribution import evaluate_attributions, prepare_review


def encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fixtures():
    """Every identity, headline, event, reference and annotation here is synthetic."""
    detection = {"parameters": {}, "counts": {}, "moves": [
        {"move_id": "synthetic-original-event-a", "symbol": "TEST",
         "interval_start": "2023-02-06T14:30:00Z",
         "interval_end": "2023-02-07T14:30:00Z"},
        {"move_id": "synthetic-original-event-b", "symbol": "TEST",
         "interval_start": "2023-02-08T14:30:00Z",
         "interval_end": "2023-02-09T14:30:00Z"},
    ]}
    candidate = {
        "news_id": "synthetic-original-source-a", "symbols": ["TEST"],
        "entity_verified": True, "historical_availability_verified": True,
        "source_ref": "fixture://synthetic/source-a",
        "published_at": "2023-02-06T12:00:00Z",
        "version_at": "2023-02-06T12:00:00Z",
        "received_at": "2023-02-06T12:01:00Z",
        "headline": "Synthetic retained source A",
    }
    packet = prepare_review(detection, [candidate])
    evidence = {
        "schema_version": 1, "synthetic": True, "coverage": "not_audited",
        "artifacts": [{"artifact_id": "synthetic-archive",
                       "path": "synthetic-source.json",
                       "sha256": sha(b"synthetic retained bytes")}],
        "documents": [
            {"news_id": candidate["news_id"], "text": candidate["headline"],
             "text_kind": "headline_only", "source_ref": candidate["source_ref"],
             "reported_date": "2023-02-06", "published_at": candidate["published_at"],
             "version_at": candidate["version_at"], "received_at": candidate["received_at"],
             "entity_verified": True, "historical_availability_verified": True,
             "provenance_refs": ["synthetic-archive"]},
            {"news_id": "synthetic-original-source-outside-retrieval",
             "text": "Synthetic retrospective headline B",
             "text_kind": "headline_only", "source_ref": "fixture://synthetic/source-b",
             "reported_date": "2023-02-06", "published_at": None,
             "version_at": None, "received_at": "2026-11-01T12:00:00Z",
             "entity_verified": False, "historical_availability_verified": False,
             "provenance_refs": ["synthetic-archive"]},
        ],
    }
    return packet, evidence


def build(packet=None, evidence=None):
    base_packet, base_evidence = fixtures()
    raw_packet = encoded(base_packet if packet is None else packet)
    raw_evidence = encoded(base_evidence if evidence is None else evidence)
    return build_packet(raw_packet, raw_evidence,
                        packet_sha256=sha(raw_packet), evidence_sha256=sha(raw_evidence))


def synthetic_review(reviewer_packet, *, verdict="uncertain", ids=None):
    review = deepcopy(reviewer_packet["annotation_template"])
    review["reviewer"] = {
        "kind": "human", "independent": True, "blinded_to_predictions": True,
        "reviewer_id": "synthetic:contract-reviewer", "reviewed_at": "2026-11-02T00:00:00Z",
    }
    for item in review["cases"]:
        item.update(verdict=verdict, acceptable_news_ids=list(ids or []),
                    evidence_refs=["fixture://synthetic/coverage-audit"],
                    rationale="Synthetic test annotation, never actual human gold.")
    return review


class TestBlindedPacket(unittest.TestCase):
    def test_reproducible_projection_and_inputs_are_unchanged(self):
        packet, evidence = fixtures()
        before = deepcopy((packet, evidence))
        first = build(packet, evidence)
        self.assertEqual(first, build(packet, evidence))
        self.assertEqual((packet, evidence), before)
        reviewer, custodian = first
        self.assertEqual(set(custodian["case_id_map"].values()),
                         {item["move_id"] for item in packet["cases"]})
        self.assertEqual(set(custodian["news_id_map"].values()),
                         {item["news_id"] for item in evidence["documents"]})
        self.assertEqual(len(reviewer["cases"]), len(packet["cases"]))

    def test_custodian_predictions_rankings_answers_and_ids_do_not_leak(self):
        packet, evidence = fixtures()
        packet["model_output"] = {"answer": "SYNTHETIC_SECRET_MODEL_ANSWER"}
        for case in packet["cases"]:
            case.update(selected_news_id="SYNTHETIC_SECRET_SELECTION",
                        decision_status="SYNTHETIC_SECRET_DECISION",
                        correctness={"gold": "SYNTHETIC_SECRET_GOLD"},
                        raw_return=123.456, standardized_excess_move=999)
            case["candidates"] = [{"rank": 1, "nested": {"prediction": "SYNTHETIC_SECRET_RANK"}}]
        reviewer, _ = build(packet, evidence)
        serialized = json.dumps(reviewer)
        for token in ["SYNTHETIC_SECRET", "synthetic-original-event", "synthetic-original-source",
                      "selected_news_id", "decision_status", "excluded_news_counts", "candidate_ranking",
                      "correctness", "standardized_excess_move"]:
            self.assertNotIn(token, serialized)
        for case in reviewer["cases"]:
            self.assertEqual(set(case), {"move_id", "symbol", "interval_start", "interval_end",
                                        "evidence_cutoff", "evidence_window_start"})

    def test_candidate_selection_and_order_do_not_select_or_order_reviewer_corpus(self):
        packet, evidence = fixtures()
        first, _ = build(packet, evidence)
        packet["cases"].reverse()
        for case in packet["cases"]:
            case["candidates"] = []
            case["selected_news_id"] = "synthetic-original-source-outside-retrieval"
        evidence["documents"].reverse()
        second, _ = build(packet, evidence)
        self.assertEqual(first["cases"], second["cases"])
        self.assertEqual(first["source_documents"], second["source_documents"])
        self.assertEqual(len(first["source_documents"]), 2)
        self.assertEqual([item["news_id"] for item in first["source_documents"]],
                         sorted(item["news_id"] for item in first["source_documents"]))

    def test_unknown_historical_time_and_date_only_evidence_are_preserved(self):
        reviewer, custodian = build()
        identifier = next(key for key, original in custodian["news_id_map"].items()
                          if original == "synthetic-original-source-outside-retrieval")
        source = next(item for item in reviewer["source_documents"] if item["news_id"] == identifier)
        self.assertEqual(source["reported_date"], "2023-02-06")
        self.assertIsNone(source["published_at"])
        self.assertIsNone(source["version_at"])
        self.assertEqual(datetime.fromisoformat(source["received_at"].replace("Z", "+00:00")),
                         datetime.fromisoformat("2026-11-01T12:00:00+00:00"))
        self.assertFalse(source["historical_availability_verified"])
        self.assertFalse(source["entity_verified"])

    def test_template_has_no_human_claim_or_prefilled_verdict(self):
        reviewer, custodian = build()
        template = reviewer["annotation_template"]
        self.assertTrue(all(value is None for value in template["reviewer"].values()))
        self.assertTrue(all(item["verdict"] is None for item in template["cases"]))
        self.assertTrue(all(item["acceptable_news_ids"] == [] for item in template["cases"]))
        with self.assertRaises(ValueError):
            restore_review(template, custodian)

    def test_both_frozen_byte_hashes_are_required(self):
        packet, evidence = fixtures()
        raw_packet, raw_evidence = encoded(packet), encoded(evidence)
        for hashes in [("0" * 64, sha(raw_evidence)), (sha(raw_packet), "0" * 64)]:
            with self.subTest(hashes=hashes), self.assertRaises(ValueError):
                build_packet(raw_packet, raw_evidence,
                             packet_sha256=hashes[0], evidence_sha256=hashes[1])

    def test_json_nan_duplicate_keys_and_malformed_json_fail_closed(self):
        packet, evidence = fixtures()
        raw_packet, raw_evidence = encoded(packet), encoded(evidence)
        invalid = [b'{"cases": [], "cases": []}', b'{"cases": NaN}', b'{']
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                build_packet(raw, raw_evidence,
                             packet_sha256=sha(raw), evidence_sha256=sha(raw_evidence))
            with self.subTest(evidence=raw), self.assertRaises(ValueError):
                build_packet(raw_packet, raw,
                             packet_sha256=sha(raw_packet), evidence_sha256=sha(raw))

    def test_exported_scalar_fields_reject_nested_objects(self):
        for field in ["move_id", "symbol", "interval_start", "interval_end"]:
            packet, evidence = fixtures()
            packet["cases"][0][field] = {"hidden_prediction": "synthetic-answer"}
            with self.subTest(field=field), self.assertRaises(ValueError):
                build(packet, evidence)
        for field in ["news_id", "text", "source_ref", "reported_date", "published_at",
                      "version_at", "received_at", "text_kind", "entity_verified",
                      "historical_availability_verified"]:
            packet, evidence = fixtures()
            evidence["documents"][0][field] = {"hidden_prediction": "synthetic-answer"}
            with self.subTest(field=field), self.assertRaises(ValueError):
                build(packet, evidence)

    def test_source_schema_rejects_unknown_fields_and_nested_refs(self):
        for scope in ["root", "document", "artifact"]:
            packet, evidence = fixtures()
            target = evidence if scope == "root" else evidence["documents" if scope == "document" else "artifacts"][0]
            target["model_answer"] = "synthetic-answer"
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                build(packet, evidence)
        packet, evidence = fixtures()
        evidence["documents"][0]["provenance_refs"] = [{"model_answer": "synthetic-answer"}]
        with self.assertRaises(ValueError):
            build(packet, evidence)

    def test_duplicate_identities_and_invalid_exact_clocks_are_rejected(self):
        for group in ["cases", "documents", "artifacts"]:
            packet, evidence = fixtures()
            container = packet if group == "cases" else evidence
            container[group].append(deepcopy(container[group][0]))
            with self.subTest(group=group), self.assertRaises(ValueError):
                build(packet, evidence)
        for field, value in [("published_at", "2023-02-06"),
                             ("received_at", "2023-02-06T12:00:00"),
                             ("reported_date", "2023-02-30")]:
            packet, evidence = fixtures()
            evidence["documents"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                build(packet, evidence)
        packet, evidence = fixtures()
        packet["cases"][0]["interval_end"] = packet["cases"][0]["interval_start"]
        with self.assertRaises(ValueError):
            build(packet, evidence)


class TestRestoredHumanContract(unittest.TestCase):
    def test_synthetic_identity_cannot_label_non_synthetic_packet_even_with_opt_in(self):
        # All contents are fixtures; False exercises the production-mode boundary.
        packet, evidence = fixtures()
        evidence["synthetic"] = False
        reviewer, custodian = build(packet, evidence)
        for fixture_opt_in in [False, True]:
            for reviewer_id in ["synthetic:contract-reviewer", "SYNTHETIC:contract-reviewer",
                                "  synthetic:contract-reviewer  "]:
                review = synthetic_review(reviewer)
                review["reviewer"]["reviewer_id"] = reviewer_id
                before = deepcopy((review, custodian))
                with self.subTest(opt_in=fixture_opt_in, reviewer_id=reviewer_id):
                    with self.assertRaisesRegex(ValueError, "Synthetic reviewer identities"):
                        restore_review(review, custodian, allow_synthetic=fixture_opt_in)
                    self.assertEqual((review, custodian), before)

    def test_non_synthetic_packet_ordinary_identity_retains_declared_human_contract(self):
        # This validates schema behavior only, not a person's actual independence.
        packet, evidence = fixtures()
        evidence["synthetic"] = False
        reviewer, custodian = build(packet, evidence)
        review = synthetic_review(reviewer)
        review["reviewer"]["reviewer_id"] = "contract-reviewer-ordinary-id"
        before = deepcopy((review, custodian))
        restored = restore_review(review, custodian)
        self.assertNotIn("synthetic", restored)
        self.assertEqual(restored["reviewer"], review["reviewer"])
        self.assertEqual({row["move_id"] for row in restored["cases"]},
                         set(custodian["case_id_map"].values()))
        self.assertTrue(all(row["verdict"] == "uncertain" for row in restored["cases"]))
        self.assertEqual((review, custodian), before)

    def test_annotation_is_bound_to_the_exact_review_evidence_version(self):
        packet, evidence = fixtures()
        reviewer, old_custodian = build(packet, evidence)
        review = synthetic_review(reviewer)
        for revision in ["text", "provenance"]:
            revised = deepcopy(evidence)
            if revision == "text":
                revised["documents"][0]["text"] = "Synthetic revised retained text"
            else:
                revised["artifacts"][0]["sha256"] = "f" * 64
            _, new_custodian = build(packet, revised)
            self.assertNotEqual(old_custodian["review_packet_id"], new_custodian["review_packet_id"])
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                restore_review(review, new_custodian, allow_synthetic=True)
        restored = restore_review(review, old_custodian, allow_synthetic=True)
        self.assertEqual(len(restored["cases"]), 2)

    def test_uncertain_remains_nonconclusive_in_existing_evaluator(self):
        packet, _ = fixtures()
        reviewer, custodian = build()
        restored = restore_review(synthetic_review(reviewer), custodian, allow_synthetic=True)
        predictions = [{"move_id": item["move_id"], "decision": "unexplained",
                        "news_id": None, "method": "synthetic-contract",
                        "frozen_at": "2026-11-01T00:00:00Z"} for item in packet["cases"]]
        result = evaluate_attributions(packet, predictions, restored)
        self.assertEqual(result["human_reviewed_moves"], 2)
        self.assertEqual(result["uncertain_reviewed_moves"], 2)
        self.assertEqual(result["conclusive_reviewed_moves"], 0)
        self.assertIsNone(result["metrics"])

    def test_synthetic_reviews_require_explicit_opt_in(self):
        reviewer, custodian = build()
        with self.assertRaises(ValueError):
            restore_review(synthetic_review(reviewer), custodian)

    def test_restores_source_ids_and_preserves_external_retrieval_misses(self):
        reviewer, custodian = build()
        source_id = next(iter(custodian["news_id_map"]))
        review = synthetic_review(reviewer, verdict="attributed", ids=[source_id, "external:synthetic-missed-news"])
        restored = restore_review(review, custodian, allow_synthetic=True)
        for row in restored["cases"]:
            self.assertEqual(row["acceptable_news_ids"],
                             [custodian["news_id_map"][source_id], "external:synthetic-missed-news"])
            self.assertIn(row["move_id"], custodian["case_id_map"].values())

    def test_agent_or_unblinded_declarations_and_real_identity_on_fixture_are_rejected(self):
        reviewer, custodian = build()
        for field, value in [("kind", "assistant"), ("kind", "model"),
                             ("independent", False), ("blinded_to_predictions", False),
                             ("reviewer_id", "not-a-synthetic-reviewer")]:
            review = synthetic_review(reviewer)
            review["reviewer"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                restore_review(review, custodian, allow_synthetic=True)

    def test_invalid_verdict_and_explanation_or_evidence_contracts_are_rejected(self):
        reviewer, custodian = build()
        updates = [
            {"verdict": "cannot-assess"},
            {"verdict": "attributed", "acceptable_news_ids": []},
            {"verdict": "uncertain", "acceptable_news_ids": ["external:synthetic-news"]},
            {"evidence_refs": []}, {"rationale": ""},
            {"acceptable_news_ids": [{"answer": "synthetic-nested"}]},
            {"evidence_refs": [{"answer": "synthetic-nested"}]},
            {"move_id": "case-unknown"},
            {"verdict": "attributed", "acceptable_news_ids": ["source-unknown"]},
        ]
        for update in updates:
            review = synthetic_review(reviewer)
            review["cases"][0].update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                restore_review(review, custodian, allow_synthetic=True)
        review = synthetic_review(reviewer)
        review["cases"].append(deepcopy(review["cases"][0]))
        with self.assertRaises(ValueError):
            restore_review(review, custodian, allow_synthetic=True)


class TestPrivatePacketCLI(unittest.TestCase):
    def write_inputs(self, directory, *, artifact_path="synthetic-source.json"):
        packet, evidence = fixtures()
        evidence["artifacts"][0]["path"] = artifact_path
        packet_bytes, evidence_bytes = encoded(packet), encoded(evidence)
        packet_path = directory / "saved-packet.json"
        evidence_path = directory / "evidence.json"
        packet_path.write_bytes(packet_bytes)
        evidence_path.write_bytes(evidence_bytes)
        (directory / "synthetic-source.json").write_bytes(b"synthetic retained bytes")
        arguments = ["--packet", str(packet_path), "--evidence", str(evidence_path),
                     "--packet-sha256", sha(packet_bytes), "--evidence-sha256", sha(evidence_bytes)]
        return arguments, packet_bytes, evidence_bytes

    def run_cli(self, arguments, output):
        with redirect_stdout(io.StringIO()):
            return main([*arguments, "--output", str(output)])

    def test_private_separate_outputs_are_reproducible_hash_bound_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            inputs.mkdir()
            arguments, packet_bytes, evidence_bytes = self.write_inputs(inputs)
            output = root / "bundle-a"
            summary = self.run_cli(arguments, output)
            self.assertTrue(summary["synthetic"])
            self.assertFalse(summary["independent_human_gold_created"])
            for path in [output, output / "reviewer", output / "custodian"]:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
            for path in output.rglob("*"):
                if path.is_file() and path.name != ".gitignore":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            reviewer_files = {path.name for path in (output / "reviewer").iterdir()}
            self.assertEqual(reviewer_files, {"review_packet.json", ".gitignore"})
            self.assertEqual((output / "custodian/original_packet.json").read_bytes(), packet_bytes)
            self.assertEqual((output / "custodian/evidence.json").read_bytes(), evidence_bytes)
            manifest = json.loads((output / "custodian/manifest.json").read_bytes())
            self.assertTrue(manifest["artifact_hashes_verified"])
            for name, expected in manifest["outputs_sha256"].items():
                self.assertEqual(sha((output / name).read_bytes()), expected)
            snapshot = {str(path.relative_to(output)): path.read_bytes()
                        for path in output.rglob("*") if path.is_file()}
            second = root / "bundle-b"
            self.run_cli(arguments, second)
            self.assertEqual(snapshot, {str(path.relative_to(second)): path.read_bytes()
                                        for path in second.rglob("*") if path.is_file()})
            with self.assertRaises((ValueError, FileExistsError)):
                self.run_cli(arguments, output)
            self.assertEqual(snapshot, {str(path.relative_to(output)): path.read_bytes()
                                        for path in output.rglob("*") if path.is_file()})
            self.assertEqual((inputs / "saved-packet.json").read_bytes(), packet_bytes)
            self.assertEqual((inputs / "evidence.json").read_bytes(), evidence_bytes)

    def test_changed_provenance_artifact_is_rejected_before_output_creation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            arguments, _, _ = self.write_inputs(root)
            (root / "synthetic-source.json").write_bytes(b"synthetic changed artifact")
            output = root / "bundle"
            with self.assertRaises(ValueError):
                self.run_cli(arguments, output)
            self.assertFalse(output.exists())

    def test_missing_provenance_artifact_is_rejected_before_output_creation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            arguments, _, _ = self.write_inputs(root)
            (root / "synthetic-source.json").unlink()
            output = root / "bundle"
            with self.assertRaises((ValueError, FileNotFoundError)):
                self.run_cli(arguments, output)
            self.assertFalse(output.exists())

    def test_artifact_parent_escape_and_escaping_symlinks_are_rejected_before_output_creation(self):
        for mode in ["parent_escape", "external_symlink", "external_directory_symlink"]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                inputs = root / "inputs"
                inputs.mkdir()
                outside = root / "outside-source.json"
                outside.write_bytes(b"synthetic retained bytes")
                artifact_path = ("../outside-source.json" if mode == "parent_escape"
                                 else "linked-directory/outside-source.json" if mode == "external_directory_symlink"
                                 else "source-link.json")
                arguments, _, _ = self.write_inputs(inputs, artifact_path=artifact_path)
                if mode == "external_symlink":
                    (inputs / "source-link.json").symlink_to(outside)
                elif mode == "external_directory_symlink":
                    (inputs / "linked-directory").symlink_to(root, target_is_directory=True)
                output = root / "bundle"
                with self.assertRaises(ValueError):
                    self.run_cli(arguments, output)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
