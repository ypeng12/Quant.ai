"""Synthetic negative/round-trip checks; no market forecasts or human gold."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from research.financial_sentiment_using_prices import whitelist_abstention as w


CASE_IDS = ["synthetic-one", "synthetic-two"]
SOURCE_IDS = ["synthetic-news-0", "synthetic-news-1"]


def data():
    packet = {"schema_version": 1, "preceding_hours": 72, "cases": [
        {"move_id": CASE_IDS[0], "symbol": "TEST", "interval_start": "2023-02-06T14:30:00Z",
         "interval_end": "2023-02-07T14:30:00Z", "raw_return": .9},
        {"move_id": CASE_IDS[1], "symbol": "TEST", "interval_start": "2023-02-07T14:30:00Z",
         "interval_end": "2023-02-08T14:30:00Z", "raw_return": -.9}]}
    evidence = {"schema_version": 1, "documents": [
        {"news_id": key, "text": "SYNTHETIC HEADLINE NOT A METHOD INPUT", "reported_date": "2023-02-05",
         "source_ref": "https://invalid.test/" + key, "entity_verified": False,
         "historical_availability_verified": False, "published_at": None, "version_at": None,
         "received_at": "2026-11-04T19:17:55.267388+00:00"} for key in SOURCE_IDS]}
    return packet, evidence


def project(packet=None, evidence=None):
    p, e = data()
    return w.whitelist_inputs(p if packet is None else packet, e if evidence is None else evidence,
                              source_symbol="TEST", expected_case_ids=CASE_IDS,
                              expected_source_ids=SOURCE_IDS)


def eligible_source(**changes):
    return {"entity_verified": True, "historical_availability_verified": True,
            "published_at": "2023-02-05T10:00:00Z", "version_at": "2023-02-05T11:00:00Z",
            "received_at": "2023-02-05T12:00:00Z", **changes}


def fixture(tmp):
    root = Path(tmp) / "root"
    root.mkdir()
    packet, evidence = data()
    rows = {"rows": [{"news_id": key} for key in SOURCE_IDS]}
    scope = {"scope": {"symbol": "TEST", "selector": "all_complete_exact_symbol_rows_in_retained_prefix",
                       "date_filter": None, "candidate_filter": None}, "normalized_rows_verified": 0}
    values = {"packet": packet, "evidence": evidence, "source_rows": rows, "scope_audit": scope,
              "nov9_receipt": {"synthetic": True}, "nov10_receipt": {"synthetic": True}}
    protocol = {"method_id": w.METHOD_ID,
                "allowed_future_method_inputs": {"case": list(w.CASE_FIELDS), "packet": ["preceding_hours"],
                                                  "source": list(w.SOURCE_FIELDS)},
                "output_row_exact_fields": sorted(w.ROW_FIELDS), "fixed_cohort_count": 2, "source_rows": 2,
                "input_pins": {key: w.digest(w.encode(values[kind])) for key, kind in [
                    ("saved_packet_sha256", "packet"), ("source_evidence_sha256", "evidence"),
                    ("source_rows_sha256", "source_rows"), ("nov9_validation_receipt_sha256", "nov9_receipt")]}}
    values["method_protocol"] = protocol
    values["output_contract"] = {"expected_case_count": 2, "row_schema": {
        "required": sorted(w.ROW_FIELDS), "additionalProperties": False, "properties": {
            "move_id": {"type": "string", "enum": CASE_IDS}, "decision": {"const": "abstain"},
            "news_id": {"type": "null"}, "method": {"const": w.METHOD_ID},
            "frozen_at": {"type": "string"}, "abstention_reason": {"enum": sorted(w.REASONS)}}}}
    inputs = {}
    for kind, value in values.items():
        raw = w.encode(value)
        name = kind + ".json"
        (root / name).write_bytes(raw)
        inputs[kind] = {"path": name, "sha256": w.digest(raw)}
    registration = {"inputs": inputs, "expected_evaluator_sha256": w.digest(Path(w.attribution.__file__).read_bytes()),
                    "fixed_method_id": w.METHOD_ID, "source_symbol": "TEST", "expected_case_count": 2,
                    "expected_source_count": 2, "expected_old_normalized_count": 0,
                    "analysis_kind": "synthetic_contract_fixture"}
    regpath = Path(tmp) / "registration.json"
    regpath.write_bytes(w.encode(registration))
    return root, regpath, registration


class TestTypedWhitelist(unittest.TestCase):
    def test_recursive_unknown_label_metadata_is_discarded_and_inputs_are_not_mutated(self):
        p, e = data()
        expected = project()
        p["gold"] = {"nested": [{"target": "SYNTHETIC_GOLD_LEAK"}]}
        p["cases"][0].update(candidates=[{"selected_news_id": "SYNTHETIC_GOLD_LEAK"}],
                              metadata={"future": {"raw_return": "SYNTHETIC_GOLD_LEAK"}})
        e["documents"][0].update(text="SYNTHETIC_GOLD_LEAK", provenance_refs=[{"verdict": "SYNTHETIC_GOLD_LEAK"}])
        before = deepcopy((p, e))
        actual = project(p, e)
        self.assertEqual(actual, expected)
        self.assertNotIn(b"SYNTHETIC_GOLD_LEAK", w.encode(actual))
        self.assertEqual((p, e), before)

    def test_nested_values_cannot_hide_in_allowed_scalar_fields(self):
        for location, key in [("case", "symbol"), ("case", "interval_start"), ("source", "source_ref"),
                              ("source", "published_at"), ("source", "entity_verified")]:
            p, e = data()
            row = p["cases"][0] if location == "case" else e["documents"][0]
            row[key] = {"gold": "SYNTHETIC_GOLD_LEAK"}
            with self.subTest(location=location, key=key), self.assertRaises(ValueError):
                project(p, e)

    def test_case_missing_duplicate_extra_and_reordered_ids_rejected(self):
        for change in ["missing", "duplicate", "extra", "reordered"]:
            p, e = data()
            if change == "missing": p["cases"].pop()
            if change == "duplicate": p["cases"].append(deepcopy(p["cases"][0]))
            if change == "extra": p["cases"].append({**p["cases"][0], "move_id": "extra"})
            if change == "reordered": p["cases"].reverse()
            with self.subTest(change=change), self.assertRaises(ValueError): project(p, e)

    def test_source_missing_duplicate_extra_and_reordered_ids_rejected(self):
        for change in ["missing", "duplicate", "extra", "reordered"]:
            p, e = data()
            if change == "missing": e["documents"].pop()
            if change == "duplicate": e["documents"].append(deepcopy(e["documents"][0]))
            if change == "extra": e["documents"].append({**e["documents"][0], "news_id": "extra"})
            if change == "reordered": e["documents"].reverse()
            with self.subTest(change=change), self.assertRaises(ValueError): project(p, e)

    def test_unknown_clocks_preserved_and_all_events_abstain(self):
        inputs = project()
        decisions, screening, _ = w.generate_content(inputs)
        self.assertEqual([d["move_id"] for d in decisions], CASE_IDS)
        self.assertTrue(all(s["published_at"] is None and s["version_at"] is None for s in inputs["sources"]))
        self.assertTrue(all(s["received_at"] == "2026-11-04T19:17:55.267388+00:00" for s in inputs["sources"]))
        self.assertTrue(all(d["decision"] == "abstain" and d["news_id"] is None for d in decisions))
        self.assertTrue(all(d["abstention_reason"] == "insufficient_verified_pre_move_evidence" for d in decisions))
        self.assertEqual([s["eligible_source_count"] for s in screening], [0, 0])

    def test_date_only_or_missing_exact_clock_is_not_promoted(self):
        for clock in [None, "2023-02-05", "2023-02-05T10:00:00"]:
            p, e = data()
            e["documents"][0].update(eligible_source(published_at=clock))
            inputs = project(p, e)
            self.assertEqual(inputs["sources"][0]["published_at"], clock)
            _, screening, _ = w.generate_content(inputs)
            self.assertEqual(screening[0]["eligible_source_count"], 0)

    def test_received_equal_to_move_start_is_excluded(self):
        p, e = data()
        e["documents"][0].update(eligible_source(received_at=p["cases"][0]["interval_start"]))
        decisions, screening, _ = w.generate_content(project(p, e))
        self.assertEqual(screening[0]["eligible_source_count"], 0)
        self.assertEqual(decisions[0]["abstention_reason"], "insufficient_verified_pre_move_evidence")
        self.assertEqual(screening[1]["eligible_source_count"], 1)
        self.assertEqual(decisions[1]["abstention_reason"], "method_cannot_make_causal_claim")

    def test_preceding_lower_bound_inclusive_and_one_second_before_excluded(self):
        for clock, count in [("2023-02-03T14:30:00Z", 1), ("2023-02-03T14:29:59Z", 0)]:
            p, e = data()
            e["documents"][0].update(eligible_source(published_at=clock))
            _, screening, _ = w.generate_content(project(p, e))
            with self.subTest(clock=clock): self.assertEqual(screening[0]["eligible_source_count"], count)

    def test_inconsistent_clock_order_is_excluded(self):
        p, e = data()
        e["documents"][0].update(eligible_source(version_at="2023-02-05T09:00:00Z"))
        _, screening, _ = w.generate_content(project(p, e))
        self.assertEqual(screening[0]["eligible_source_count"], 0)

    def test_eligible_source_still_does_not_create_a_causal_prediction(self):
        p, e = data()
        e["documents"][0].update(eligible_source())
        decisions, screening, _ = w.generate_content(project(p, e))
        self.assertEqual([s["eligible_source_count"] for s in screening], [1, 1])
        self.assertTrue(all(d["decision"] == "abstain" and d["abstention_reason"] == "method_cannot_make_causal_claim" for d in decisions))

    def test_direct_generator_rejects_extra_case_source_and_root_fields(self):
        for location in ["case", "source", "root"]:
            inputs = project()
            row = inputs["cases"][0] if location == "case" else inputs["sources"][0] if location == "source" else inputs
            row["gold"] = {"verdict": "SYNTHETIC_GOLD_LEAK"}
            with self.subTest(location=location), self.assertRaises(ValueError): w.generate_content(inputs)

    def test_detector_is_never_called(self):
        with patch.object(w.attribution, "detect_moves", side_effect=AssertionError("Do not reselect")):
            w.generate_content(project())

    def test_output_coverage_order_and_label_fields_are_validated(self):
        decisions, _, _ = w.generate_content(project())
        at = "2026-11-15T12:00:00Z"
        valid = [{**d, "frozen_at": at} for d in decisions]
        w.validate_predictions(valid, expected_case_ids=CASE_IDS, frozen_at=at)
        for change in ["missing", "duplicate", "extra", "reordered", "gold", "unexplained"]:
            rows = deepcopy(valid)
            if change == "missing": rows.pop()
            if change == "duplicate": rows.append(deepcopy(rows[0]))
            if change == "extra": rows.append({**rows[0], "move_id": "extra"})
            if change == "reordered": rows.reverse()
            if change == "gold": rows[0]["verdict"] = "unexplained"
            if change == "unexplained": rows[0]["decision"] = "unexplained"
            with self.subTest(change=change), self.assertRaises(ValueError):
                w.validate_predictions(rows, expected_case_ids=CASE_IDS, frozen_at=at)


class TestFrozenControl(unittest.TestCase):
    def test_content_hashes_ignore_run_time_while_predictions_record_actual_run_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, reg, _ = fixture(tmp)
            at1, at2 = "2026-11-15T12:00:00+00:00", "2026-11-15T12:00:01+00:00"
            with patch.object(w, "utc_now", side_effect=[at1, at2]):
                first = w.freeze(root, reg, Path(tmp) / "first")
                second = w.freeze(root, reg, Path(tmp) / "second")
            self.assertEqual(first["content_sha256"], second["content_sha256"])
            self.assertNotEqual(first["run_files_sha256"]["predictions.json"], second["run_files_sha256"]["predictions.json"])
            self.assertEqual([first["frozen_at"], second["frozen_at"]], [at1, at2])
            inputs = json.loads((Path(tmp) / "first/whitelisted_inputs.json").read_bytes())
            self.assertTrue(all(s["published_at"] is None and s["version_at"] is None for s in inputs["sources"]))
            self.assertNotEqual(inputs["sources"][0]["received_at"], at1)

    def test_no_gold_metrics_are_unavailable_and_inputs_private_hashes_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, reg, registration = fixture(tmp)
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            out = Path(tmp) / "out"
            receipt = w.freeze(root, reg, out)
            self.assertEqual(receipt["cases"], 2)
            self.assertEqual(receipt["abstained_cases"], 2)
            self.assertEqual(receipt["unexplained_claims"], 0)
            self.assertIsNone(receipt["false_attribution_rate"])
            self.assertIsNone(receipt["metrics"])
            evaluation = json.loads((out / "evaluation.json").read_bytes())
            self.assertIsNone(evaluation["metrics"])
            self.assertEqual(evaluation["human_reviewed_moves"], 0)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
            for path in out.iterdir():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            for name, h in receipt["run_files_sha256"].items(): self.assertEqual(w.digest((out / name).read_bytes()), h)
            snapshot = {p.name: p.read_bytes() for p in out.iterdir()}
            with self.assertRaises(ValueError): w.freeze(root, reg, out)
            self.assertEqual(snapshot, {p.name: p.read_bytes() for p in out.iterdir()})

    def test_tampered_input_rejected_before_any_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, reg, _ = fixture(tmp)
            (root / "packet.json").write_bytes(b"{}")
            out = Path(tmp) / "out"
            with self.assertRaisesRegex(ValueError, "hash mismatch"): w.freeze(root, reg, out)
            self.assertFalse(out.exists())

    def test_repinning_scope_does_not_permit_an_outcome_field_in_method_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, reg, registration = fixture(tmp)
            protocol = json.loads((root / "method_protocol.json").read_bytes())
            protocol["allowed_future_method_inputs"]["case"].append("raw_return")
            raw = w.encode(protocol)
            (root / "method_protocol.json").write_bytes(raw)
            registration["inputs"]["method_protocol"]["sha256"] = w.digest(raw)
            reg.write_bytes(w.encode(registration))
            with self.assertRaisesRegex(ValueError, "frozen contract"): w.freeze(root, reg, Path(tmp) / "out")

    def test_source_path_escape_rejected_before_reading_outside_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, reg, registration = fixture(tmp)
            registration["inputs"]["packet"]["path"] = "../outside.json"
            reg.write_bytes(w.encode(registration))
            with self.assertRaisesRegex(ValueError, "escapes root"): w.freeze(root, reg, Path(tmp) / "out")


if __name__ == "__main__":
    unittest.main()
