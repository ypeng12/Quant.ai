"""Synthetic explicit-abstention contracts; no real cohort predictions or gold."""
from copy import deepcopy
import unittest

from research.financial_sentiment_using_prices.move_attribution import (
    evaluate_attributions, prepare_review,
)


def source(**changes):
    row = {"news_id": "synthetic-source", "symbols": ["TEST"], "entity_verified": True,
           "historical_availability_verified": True, "published_at": "2023-02-05T10:00:00Z",
           "version_at": "2023-02-05T11:00:00Z", "received_at": "2023-02-05T12:00:00Z",
           "source_ref": "https://invalid.test/synthetic", "headline": "Synthetic fixture"}
    return {**row, **changes}


def packet(news=None):
    moves = [{"move_id": "synthetic-one", "symbol": "TEST", "interval_start": "2023-02-06T14:30:00Z",
              "interval_end": "2023-02-07T14:30:00Z"},
             {"move_id": "synthetic-two", "symbol": "TEST", "interval_start": "2023-02-07T14:30:00Z",
              "interval_end": "2023-02-08T14:30:00Z"}]
    return prepare_review({"moves": moves, "counts": {}, "parameters": {}},
                          [source()] if news is None else news)


def predictions():
    return [{"move_id": key, "decision": "abstain", "news_id": None,
             "method": "synthetic:strict-clock-abstention-control-v1",
             "frozen_at": "2026-11-10T12:00:00Z",
             "abstention_reason": "method_cannot_make_causal_claim"}
            for key in ["synthetic-one", "synthetic-two"]]


def gold(verdicts):
    return {"reviewer": {"kind": "human", "independent": True, "blinded_to_predictions": True,
                         "reviewer_id": "synthetic:fixture-only", "reviewed_at": "2026-11-11T12:00:00Z"},
            "cases": [{"move_id": key, "verdict": verdict,
                       "acceptable_news_ids": ["synthetic-source"] if verdict == "attributed" else [],
                       "evidence_refs": ["synthetic:coverage-fixture"], "rationale": "Synthetic contract only"}
                      for key, verdict in zip(["synthetic-one", "synthetic-two"], verdicts)]}


class TestExplicitAbstention(unittest.TestCase):
    def test_missing_clocks_stay_ineligible_but_explicit_abstention_is_valid(self):
        for changes in [{"published_at": None}, {"version_at": None}, {"received_at": None},
                        {"published_at": "2023-02-05"}, {"historical_availability_verified": False},
                        {"entity_verified": False}]:
            with self.subTest(changes=changes):
                p = packet([source(**changes)])
                self.assertTrue(all(not c["candidates"] for c in p["cases"]))
                rows = predictions()
                for row in rows:
                    row["abstention_reason"] = "insufficient_verified_pre_move_evidence"
                result = evaluate_attributions(p, rows)
                self.assertEqual(result["model_abstained_fraction"], 1)
                self.assertEqual(result["model_unexplained_fraction"], 0)
                self.assertIsNone(result["metrics"])

    def test_strict_received_cutoff_is_not_relaxed(self):
        p = packet([source(received_at="2023-02-06T14:30:00Z")])
        self.assertEqual(p["cases"][0]["candidates"], [])
        self.assertEqual(p["cases"][0]["excluded_news_counts"], {"not_received_before_move_start": 1})
        evaluate_attributions(p, predictions())

    def test_eligible_candidate_does_not_turn_abstention_into_a_causal_claim(self):
        p = packet()
        self.assertTrue(all(c["candidates"] for c in p["cases"]))
        result = evaluate_attributions(p, predictions())
        self.assertEqual(result["status"], "awaiting_independent_human_review")
        self.assertEqual(result["predictions"], 2)
        self.assertIsNone(result["metrics"])

    def test_abstention_cannot_select_a_source(self):
        for selected in ["synthetic-source", "", "unknown"]:
            rows = predictions()
            rows[0]["news_id"] = selected
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                evaluate_attributions(packet(), rows)

    def test_reason_is_explicit_nonempty_scalar(self):
        for reason in [None, "", " ", {"verdict": "unexplained"}]:
            rows = predictions()
            rows[0]["abstention_reason"] = reason
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                evaluate_attributions(packet(), rows)

    def test_label_and_outcome_fields_rejected_from_explicit_abstention_rows(self):
        for field in ["verdict", "acceptable_news_ids", "reviewer", "gold", "raw_return", "target", "rationale"]:
            rows = predictions()
            rows[0][field] = "SYNTHETIC_LABEL_LEAK"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "exact output fields"):
                evaluate_attributions(packet(), rows)

    def test_missing_output_or_required_field_rejected(self):
        rows = predictions()
        with self.assertRaises(ValueError):
            evaluate_attributions(packet(), rows[:1])
        for field in list(rows[0]):
            changed = deepcopy(rows)
            del changed[0][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                evaluate_attributions(packet(), changed)

    def test_duplicate_unknown_and_duplicate_packet_ids_rejected(self):
        rows = predictions()
        for bad in [rows + [deepcopy(rows[0])], [rows[0], {**rows[1], "move_id": "unknown"}]]:
            with self.subTest(rows=bad), self.assertRaises(ValueError):
                evaluate_attributions(packet(), bad)
        p = packet()
        p["cases"].append(deepcopy(p["cases"][0]))
        with self.assertRaises(ValueError):
            evaluate_attributions(p, rows)

    def test_human_verdict_names_are_not_prediction_decisions(self):
        for decision in ["uncertain", "unassessed", None]:
            rows = predictions()
            rows[0]["decision"] = decision
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                evaluate_attributions(packet(), rows)

    def test_packet_embedded_labels_do_not_create_gold_or_metrics(self):
        p = packet()
        p["human_review"] = gold(["unexplained", "unexplained"])
        for c in p["cases"]:
            c.update(verdict="unexplained", gold=True, raw_return=999999, selected_news_id="synthetic-source")
        result = evaluate_attributions(p, predictions())
        self.assertIsNone(result["metrics"])
        self.assertEqual(result["human_reviewed_moves"], 0)
        self.assertEqual(result, evaluate_attributions(packet(), predictions()))

    def test_abstention_never_matches_unexplained_gold_or_gains_selective_accuracy(self):
        result = evaluate_attributions(packet(), predictions(), gold(["unexplained", "unexplained"]))
        m = result["metrics"]
        self.assertEqual(result["model_unexplained_fraction"], 0)
        self.assertEqual(m["decision_accuracy_on_reviewed"], 0)
        self.assertEqual(m["abstained_on_reviewed_conclusive"], 2)
        self.assertEqual(m["decision_coverage_on_reviewed_conclusive"], 0)
        self.assertIsNone(m["decision_accuracy_on_assertive_reviewed"])
        self.assertIsNone(m["false_attribution_rate_among_claims"])

    def test_mixed_decisions_have_explicit_full_and_selective_denominators(self):
        rows = predictions()
        rows[0] = {k: v for k, v in rows[0].items() if k != "abstention_reason"}
        rows[0].update(decision="attributed", news_id="synthetic-source")
        result = evaluate_attributions(packet(), rows, gold(["attributed", "unexplained"]))
        m = result["metrics"]
        self.assertEqual(result["model_abstained_fraction"], .5)
        self.assertEqual(m["decision_accuracy_on_reviewed"], .5)
        self.assertEqual(m["assertive_decisions_on_reviewed_conclusive"], 1)
        self.assertEqual(m["decision_coverage_on_reviewed_conclusive"], .5)
        self.assertEqual(m["decision_accuracy_on_assertive_reviewed"], 1)

    def test_legacy_unexplained_contract_and_accuracy_are_preserved(self):
        rows = [{**{k: v for k, v in r.items() if k != "abstention_reason"}, "decision": "unexplained"}
                for r in predictions()]
        result = evaluate_attributions(packet(), rows, gold(["unexplained", "unexplained"]))
        self.assertEqual(result["model_unexplained_fraction"], 1)
        self.assertEqual(result["model_abstained_fraction"], 0)
        self.assertEqual(result["metrics"]["decision_accuracy_on_reviewed"], 1)
        self.assertEqual(result["metrics"]["decision_coverage_on_reviewed_conclusive"], 1)

    def test_uncertain_gold_is_still_not_conclusive(self):
        result = evaluate_attributions(packet(), predictions(), gold(["uncertain", "uncertain"]))
        self.assertEqual(result["conclusive_reviewed_moves"], 0)
        self.assertEqual(result["uncertain_reviewed_moves"], 2)
        self.assertIsNone(result["metrics"])

    def test_real_freeze_clock_is_required_and_cannot_follow_review(self):
        for clock in [None, "2026-11-10", "2026-11-10T12:00:00", "2027-01-01T00:00:00Z"]:
            rows = predictions()
            rows[0]["frozen_at"] = clock
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                evaluate_attributions(packet(), rows, gold(["unexplained", "unexplained"]))

    def test_method_is_required(self):
        for method in [None, "", {}]:
            rows = predictions()
            rows[0]["method"] = method
            with self.subTest(method=method), self.assertRaises(ValueError):
                evaluate_attributions(packet(), rows)

    def test_inputs_are_not_mutated(self):
        p, rows, review = packet(), predictions(), gold(["uncertain", "unexplained"])
        original = deepcopy((p, rows, review))
        evaluate_attributions(p, rows, review)
        self.assertEqual((p, rows, review), original)

    def test_attributed_explanation_still_requires_eligible_source(self):
        rows = predictions()
        rows[0] = {k: v for k, v in rows[0].items() if k != "abstention_reason"}
        rows[0].update(decision="attributed", news_id="synthetic-source")
        with self.assertRaises(ValueError):
            evaluate_attributions(packet([source(version_at=None)]), rows)


if __name__ == "__main__":
    unittest.main()
