"""Synthetic export contracts; no actual human review or gold is created."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from research.financial_sentiment_using_prices import review_handoff as h


def fixture(tmp):
    root = Path(tmp)
    packet = {"schema_version": 1, "preceding_hours": 72, "cases": [
        {"move_id": "synthetic-one", "symbol": "TEST", "interval_start": "2023-02-06T14:30:00Z",
         "interval_end": "2023-02-07T14:30:00Z", "raw_return": 999,
         "candidates": [{"model_score": 123, "secret": "SYNTHETIC_MODEL_SECRET"}]},
        {"move_id": "synthetic-two", "symbol": "TEST", "interval_start": "2023-02-07T14:30:00Z",
         "interval_end": "2023-02-08T14:30:00Z", "selected_news_id": "SYNTHETIC_MODEL_SECRET"}]}
    evidence = {"schema_version": 1, "synthetic": True, "coverage": "incomplete",
        "artifacts": [{"artifact_id": "raw", "path": "raw.csv", "sha256": h.blind.sha256(b"synthetic\n")}],
        "documents": [{"news_id": "synthetic-source", "text": "Synthetic retained title",
            "text_kind": "headline_only", "source_ref": "https://invalid.test/synthetic",
            "reported_date": "2023-02-05", "published_at": None, "version_at": None,
            "received_at": "2026-11-04T12:00:00Z", "entity_verified": False,
            "historical_availability_verified": False, "provenance_refs": ["raw"]}]}
    p, e = root / "packet.json", root / "evidence.json"
    p.write_bytes(h.blind._encode(packet))
    e.write_bytes(h.blind._encode(evidence))
    (root / "raw.csv").write_bytes(b"synthetic\n")
    bundle = root / "bundle"
    with redirect_stdout(io.StringIO()):
        h.blind.main(['--packet', str(p), '--evidence', str(e), '--packet-sha256', h.blind.sha256(p.read_bytes()),
                      '--evidence-sha256', h.blind.sha256(e.read_bytes()), '--output', str(bundle)])
    predictions = [{"move_id": c["move_id"], "decision": "abstain", "news_id": None,
                    "method": h.control.METHOD_ID, "frozen_at": "2026-11-15T12:00:00Z",
                    "abstention_reason": "insufficient_verified_pre_move_evidence"} for c in packet["cases"]]
    baseline = root / 'predictions.json'
    baseline.write_bytes(h.blind._encode(predictions))
    registration = {"packet_sha256": h.blind.sha256(p.read_bytes()), "evidence_sha256": h.blind.sha256(e.read_bytes()),
        "baseline_sha256": h.blind.sha256(baseline.read_bytes()),
        "builder_sha256": h.blind.sha256(Path(h.blind.__file__).read_bytes()),
        "evaluator_sha256": h.blind.sha256(Path(h.control.attribution.__file__).read_bytes()),
        "whitelist_sha256": h.blind.sha256(Path(h.control.__file__).read_bytes()),
        "expected_cases": 2, "expected_sources": 1, "coverage": "incomplete",
        "archive_file_allowlist": list(h.MEMBERS)}
    reg = root / 'registration.json'
    reg.write_bytes(h.blind._encode(registration))
    return bundle, baseline, reg


def export(bundle, baseline, reg, out, **kwargs):
    with patch.object(h, 'utc_now', return_value='2026-11-16T12:00:00Z'):
        return h.export_handoff(bundle, baseline, reg, out, allow_synthetic=True, **kwargs)


def resign_reviewer(bundle, transform):
    path = bundle / 'reviewer/review_packet.json'
    reviewer = json.loads(path.read_bytes())
    transform(reviewer)
    raw = h.blind._encode(reviewer)
    path.write_bytes(raw)
    mpath = bundle / 'custodian/manifest.json'
    manifest = json.loads(mpath.read_bytes())
    manifest['reviewer_sha256'] = h.blind.sha256(raw)
    manifest['outputs_sha256']['reviewer/review_packet.json'] = h.blind.sha256(raw)
    mpath.write_bytes(h.blind._encode(manifest))


def repin_baseline(baseline, reg, transform):
    rows = json.loads(baseline.read_bytes())
    transform(rows)
    baseline.write_bytes(h.blind._encode(rows))
    registration = json.loads(reg.read_bytes())
    registration['baseline_sha256'] = h.blind.sha256(baseline.read_bytes())
    reg.write_bytes(h.blind._encode(registration))


class TestReviewerHandoff(unittest.TestCase):
    def test_archive_contains_only_safe_reviewer_files_with_complete_blank_cohort(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            out = Path(tmp) / 'out'
            result = export(bundle, baseline, reg, out)
            with zipfile.ZipFile(out / 'reviewer_only.zip') as z:
                self.assertEqual(z.namelist(), list(h.MEMBERS))
                packet_raw = z.read('review_packet.json')
                self.assertEqual(packet_raw, (bundle / 'reviewer/review_packet.json').read_bytes())
                self.assertNotIn(b'SYNTHETIC_MODEL_SECRET', packet_raw)
                reviewer = json.loads(packet_raw)
                self.assertEqual(len(reviewer['cases']), 2)
                self.assertEqual(len(reviewer['source_documents']), 1)
                self.assertTrue(all(v is None for v in reviewer['annotation_template']['reviewer'].values()))
                self.assertTrue(all(c['verdict'] is None and c['rationale'] is None for c in reviewer['annotation_template']['cases']))
                self.assertNotIn('case_id_map', reviewer)
                self.assertNotIn('baseline_sha256', reviewer)
                self.assertTrue(all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in z.infolist()))
            self.assertIsNone(result['false_attribution_rate'])
            self.assertIsNone(result['metrics'])
            self.assertFalse(result['released_or_sent'])

    def test_custodian_prediction_files_are_never_copied_or_read_into_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            (bundle / 'custodian/predictions.json').write_text('SYNTHETIC_PRIVATE_PREDICTIONS')
            out = Path(tmp) / 'out'
            export(bundle, baseline, reg, out)
            with zipfile.ZipFile(out / 'reviewer_only.zip') as z:
                self.assertFalse(any('custodian' in n or 'predictions' in n for n in z.namelist()))
                self.assertTrue(all(b'SYNTHETIC_PRIVATE_PREDICTIONS' not in z.read(n) for n in z.namelist()))

    def test_unexpected_reviewer_file_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            (bundle / 'reviewer/predictions.json').write_text('SYNTHETIC_SECRET')
            out = Path(tmp) / 'out'
            with self.assertRaisesRegex(ValueError, 'Unexpected reviewer files'): export(bundle, baseline, reg, out)
            self.assertFalse(out.exists())

    def test_symlink_reviewer_file_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            path = bundle / 'reviewer/review_packet.json'
            outside = Path(tmp) / 'outside.json'
            outside.write_bytes(path.read_bytes())
            path.unlink()
            path.symlink_to(outside)
            out = Path(tmp) / 'out'
            with self.assertRaisesRegex(ValueError, 'non-symlink'): export(bundle, baseline, reg, out)
            self.assertFalse(out.exists())

    def test_resigned_model_fields_still_rejected_by_independent_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            resign_reviewer(bundle, lambda r: r['cases'][0].update(model_score=999, predictions='SYNTHETIC_SECRET'))
            with self.assertRaises(ValueError): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_prefilled_human_declaration_or_verdict_rejected_even_if_rehashed(self):
        for kind in ['reviewer', 'verdict']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                bundle, baseline, reg = fixture(tmp)
                def mutate(r):
                    if kind == 'reviewer': r['annotation_template']['reviewer']['kind'] = 'human'
                    else: r['annotation_template']['cases'][0]['verdict'] = 'unexplained'
                resign_reviewer(bundle, mutate)
                with self.assertRaises(ValueError): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_missing_duplicate_or_unknown_case_preserves_no_false_complete_packet(self):
        for kind in ['missing', 'duplicate', 'unknown']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                bundle, baseline, reg = fixture(tmp)
                def mutate(r):
                    if kind == 'missing': r['cases'].pop()
                    if kind == 'duplicate': r['cases'][1] = deepcopy(r['cases'][0])
                    if kind == 'unknown': r['cases'][0]['move_id'] = 'case-unknown'
                resign_reviewer(bundle, mutate)
                with self.assertRaises(ValueError): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_clock_invention_or_source_removal_rejected(self):
        for kind in ['clock', 'source']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                bundle, baseline, reg = fixture(tmp)
                def mutate(r):
                    if kind == 'clock': r['source_documents'][0]['published_at'] = '2023-02-05T00:00:00Z'
                    else: r['source_documents'].clear()
                resign_reviewer(bundle, mutate)
                with self.assertRaises(ValueError): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_baseline_requires_complete_unique_original_case_order(self):
        for kind in ['missing', 'duplicate', 'extra', 'reordered']:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                bundle, baseline, reg = fixture(tmp)
                def mutate(rows):
                    if kind == 'missing': rows.pop()
                    if kind == 'duplicate': rows.append(deepcopy(rows[0]))
                    if kind == 'extra': rows.append({**rows[0], 'move_id': 'extra'})
                    if kind == 'reordered': rows.reverse()
                repin_baseline(baseline, reg, mutate)
                with self.assertRaises(ValueError): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_baseline_must_precede_preparation(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            repin_baseline(baseline, reg, lambda rows: [r.update(frozen_at='2026-11-17T00:00:00Z') for r in rows])
            with self.assertRaisesRegex(ValueError, 'before packet preparation'): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_reviewer_archive_is_independent_of_baseline_time_and_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            first = export(bundle, baseline, reg, Path(tmp) / 'first')
            repin_baseline(baseline, reg, lambda rows: [r.update(frozen_at='2026-11-15T13:00:00Z',
                abstention_reason='method_cannot_make_causal_claim') for r in rows])
            second = export(bundle, baseline, reg, Path(tmp) / 'second')
            self.assertEqual(first['archive_sha256'], second['archive_sha256'])
            self.assertNotEqual(first['baseline_sha256'], second['baseline_sha256'])

    def test_existing_output_not_overwritten_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            out = Path(tmp) / 'out'
            export(bundle, baseline, reg, out)
            before = {p.name: p.read_bytes() for p in out.iterdir()}
            with self.assertRaises(ValueError): export(bundle, baseline, reg, out)
            self.assertEqual(before, {p.name: p.read_bytes() for p in out.iterdir()})
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in out.iterdir()))

    def test_changed_prediction_pin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            baseline.write_bytes(b'[]')
            with self.assertRaisesRegex(ValueError, 'prediction hash mismatch'): export(bundle, baseline, reg, Path(tmp) / 'out')

    def test_synthetic_opt_in_is_not_enabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            with self.assertRaisesRegex(ValueError, 'test-only'):
                h.export_handoff(bundle, baseline, reg, Path(tmp) / 'out')

    def test_custodian_path_injection_is_rejected_without_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle, baseline, reg = fixture(tmp)
            path = bundle / 'custodian/manifest.json'
            manifest = json.loads(path.read_bytes())
            manifest['outputs_sha256']['../outside.json'] = '0' * 64
            path.write_bytes(h.blind._encode(manifest))
            with self.assertRaisesRegex(ValueError, 'output paths'): export(bundle, baseline, reg, Path(tmp) / 'out')


if __name__ == '__main__':
    unittest.main()
