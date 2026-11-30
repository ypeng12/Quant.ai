"""Synthetic source-extraction contracts; not historical availability evidence."""
import csv
from copy import deepcopy
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest

from research.financial_sentiment_using_prices import retained_source_projection as p
from research.financial_sentiment_using_prices.blinded_move_review import build_packet


FIELDS = ["Date", "Article_title", "Stock_symbol", "Url", "Article"]
RECEIVED = "2026-11-04T19:17:55.267388+00:00"


def csv_bytes(rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(FIELDS)
    writer.writerows(rows)
    return stream.getvalue().encode()


def fixture(raw=None):
    raw = raw if raw is not None else csv_bytes([
        ["2009-04-29 03:00:00 UTC", "synthetic same title", "A", "https://invalid.test/1", ""],
        ["2016-01-01 04:00:00 UTC", "synthetic other ticker", "AA", "https://invalid.test/2", ""],
        ["2020-06-05 06:30:54 UTC", "synthetic same title", "A", "https://invalid.test/3", ""]])
    records, partial = p.parse_prefix(raw)
    protocol = {"symbol": "A", "source": "synthetic:fnspid", "revision": "a" * 40,
                "source_date_start": "2016-01-01", "source_date_end_exclusive": "2020-06-06"}
    protocol_raw = p.encode(protocol)
    manifest = {"source": protocol["source"], "revision": protocol["revision"],
                "protocol_sha256": p.digest(protocol_raw),
                "files_sha256": {"protocol.json": p.digest(protocol_raw), "news_prefix.csv": p.digest(raw)},
                "prefix_rows": len(records), "partial_trailing_record_discarded": partial,
                "requests": [{"file": "news_prefix.csv", "status": 206, "sha256": p.digest(raw),
                              "retained_bytes": len(raw), "content_range": f"bytes 0-{len(raw)-1}/999999",
                              "started_at": "2026-11-04T19:17:54+00:00", "response_received_at": RECEIVED}]}
    manifest_raw = p.encode(manifest)
    pins = {"capture/news_prefix.csv": p.digest(raw), "capture/manifest.json": p.digest(manifest_raw),
            "capture/protocol.json": p.digest(protocol_raw)}
    return raw, manifest_raw, protocol_raw, pins


def project(f=None):
    raw, manifest, protocol, pins = f or fixture()
    return p.project_sources(raw, manifest, protocol, pins=pins)


def disk_fixture(root):
    raw, manifest, protocol, pins = fixture()
    evidence, rows, audit = project()
    d = evidence["documents"][1]
    normalized = [{"headline": d["text"], "url": d["source_ref"], "symbol": "A",
                   "source_date": d["reported_date"], "reported_timestamp": rows["rows"][1]["raw_vendor_date_string"],
                   "source_row_index": 2, "response_received_at": RECEIVED,
                   "historical_availability_verified": False}]
    packet = {"schema_version": 1, "preceding_hours": 72,
              "cases": [{"move_id": "synthetic-case", "symbol": "A", "interval_start": "2020-01-02T14:30:00Z",
                         "interval_end": "2020-01-03T14:30:00Z"}]}
    files = {"capture/news_prefix.csv": raw, "capture/manifest.json": manifest, "capture/protocol.json": protocol,
             "capture/news.json": p.encode(normalized), "capture/prices_000.json": b"{}\n",
             "capture/calendar.json": b"{}\n", "attribution_review/move_review_packet.json": p.encode(packet),
             "attribution_review/evaluation_receipt.json": b"{}\n"}
    for name, value in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    reg = {"scope": audit["scope"], "coverage": "incomplete", "expected_saved_case_count": 1,
           "input_sha256": {name: p.digest(value) for name, value in files.items()}}
    regpath = root.parent / "registration.json"
    regpath.write_bytes(p.encode(reg))
    return regpath, reg, files


class ProjectionTests(unittest.TestCase):
    def test_scope_includes_old_dates_and_all_distinct_rows_not_similar_tickers(self):
        evidence, rows, audit = project()
        self.assertEqual([d["news_id"] for d in evidence["documents"]], ["A:0", "A:2"])
        self.assertEqual(audit["reported_date_min"], "2009-04-29")
        self.assertEqual(audit["other_symbol_records"], 1)
        self.assertEqual(len(rows["rows"]), 2)  # Same title is not deduplicated.

    def test_vendor_clock_is_verbatim_and_never_promoted(self):
        evidence, rows, audit = project()
        self.assertEqual(rows["rows"][1]["raw_vendor_date_string"], "2020-06-05 06:30:54 UTC")
        for d in evidence["documents"]:
            self.assertIsNone(d["published_at"])
            self.assertIsNone(d["version_at"])
            self.assertEqual(d["received_at"], RECEIVED)
            self.assertIs(d["entity_verified"], False)
            self.assertIs(d["historical_availability_verified"], False)
        self.assertEqual(audit["coverage"], "incomplete")

    def test_deterministic_bytes_and_archive_bound_row_identity(self):
        first, second = project(), project()
        self.assertEqual(p.encode(first), p.encode(second))
        records, _ = p.parse_prefix(fixture()[0])
        self.assertEqual(first[1]["rows"][1]["decoded_row_sha256"], p.digest(p.encode(records[2][1])))
        self.assertEqual(first[1]["rows"][1]["source_archive_sha256"], p.digest(fixture()[0]))

    def test_multiline_title_preserves_record_ordinal_and_text(self):
        raw = csv_bytes([["2010-01-01", "synthetic\nmultiline", "AA", "x", ""],
                         ["2010-01-02", "synthetic A", "A", "y", ""]])
        evidence, rows, _ = project(fixture(raw))
        self.assertEqual(evidence["documents"][0]["news_id"], "A:1")
        self.assertEqual(rows["rows"][0]["source_row_index"], 1)

    def test_incomplete_unquoted_tail_not_promoted_to_complete_row(self):
        raw = fixture()[0] + b"2020-06-06,partial,A,x,"
        records, partial = p.parse_prefix(raw)
        self.assertTrue(partial)
        self.assertEqual(len(records), 3)

    def test_incomplete_quoted_multiline_tail_is_discarded(self):
        raw = fixture()[0] + b'2020-06-06,"partial\n'
        self.assertEqual(len(p.parse_prefix(raw)[0]), 3)
        self.assertTrue(p.parse_prefix(raw)[1])

    def test_malformed_complete_record_and_duplicate_columns_rejected(self):
        for raw in [fixture()[0] + b"too,few\n", b"Date,Date,Article_title,Stock_symbol,Url\n"]:
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                p.parse_prefix(raw)

    def test_each_pinned_input_rejects_tampering(self):
        f = list(fixture())
        for index in range(3):
            changed = f.copy()
            changed[index] += b" "
            with self.subTest(input=index), self.assertRaisesRegex(ValueError, "hash mismatch"):
                project(changed)

    def test_actual_receipt_must_be_aware_and_follow_request(self):
        for receipt in ["2010-01-01T00:00:00+00:00", "2026-11-04", None]:
            raw, manifest, protocol, pins = fixture()
            m = p.load(manifest)
            m["requests"][0]["response_received_at"] = receipt
            manifest = p.encode(m)
            pins["capture/manifest.json"] = p.digest(manifest)
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                project((raw, manifest, protocol, pins))

    def test_unparseable_reported_date_is_retained_as_unknown(self):
        raw = csv_bytes([["unknown vendor string", "synthetic title", "A", "x", ""]])
        evidence, rows, audit = project(fixture(raw))
        self.assertIsNone(evidence["documents"][0]["reported_date"])
        self.assertEqual(rows["rows"][0]["raw_vendor_date_string"], "unknown vendor string")
        self.assertEqual(audit["unknown_reported_dates"], 1)

    def test_empty_scoped_text_is_not_silently_dropped(self):
        raw = csv_bytes([["2010-01-01", " ", "A", "x", ""]])
        with self.assertRaisesRegex(ValueError, "silently omitted"):
            project(fixture(raw))

    def test_existing_blind_builder_accepts_synthetic_projection_contract(self):
        evidence, _, _ = project()
        evidence["synthetic"] = True  # These fixture rows are explicitly synthetic.
        packet = {"schema_version": 1, "preceding_hours": 72, "cases": [{"move_id": "synthetic-case",
                  "symbol": "A", "interval_start": "2020-01-02T14:30:00Z", "interval_end": "2020-01-03T14:30:00Z"}]}
        pb, eb = p.encode(packet), p.encode(evidence)
        reviewer, custodian = build_packet(pb, eb, packet_sha256=p.digest(pb), evidence_sha256=p.digest(eb))
        self.assertEqual(len(reviewer["source_documents"]), 2)
        self.assertEqual(len(reviewer["cases"]), 1)
        self.assertIs(custodian["independent_human_gold_created"], False)
        self.assertTrue(all(c["verdict"] is None for c in reviewer["annotation_template"]["cases"]))

    def test_private_freeze_copies_sources_and_preserves_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            regpath, _, files = disk_fixture(root)
            out = Path(tmp) / "projection"
            receipt = p.freeze(root, regpath, out)
            self.assertEqual(receipt["source_count"], 2)
            self.assertEqual(receipt["cohort_count"], 1)
            for name, raw in files.items():
                self.assertEqual((root / name).read_bytes(), raw)
                self.assertEqual((out / "sources" / name).read_bytes(), raw)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
            for path in out.rglob("*"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
            self.assertFalse((out / "reviewer").exists())
            with self.assertRaisesRegex(ValueError, "new private"):
                p.freeze(root, regpath, out)

    def test_source_tamper_rejected_before_creating_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            regpath, _, _ = disk_fixture(root)
            (root / "capture/news_prefix.csv").write_bytes(b"changed")
            out = Path(tmp) / "projection"
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                p.freeze(root, regpath, out)
            self.assertFalse(out.exists())

    def test_normalized_mapping_mismatch_not_silently_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            regpath, reg, files = disk_fixture(root)
            n = p.load(files["capture/news.json"])
            n[0]["reported_timestamp"] = "invented"
            raw = p.encode(n)
            (root / "capture/news.json").write_bytes(raw)
            reg["input_sha256"]["capture/news.json"] = p.digest(raw)
            regpath.write_bytes(p.encode(reg))
            with self.assertRaisesRegex(ValueError, "raw provenance"):
                p.freeze(root, regpath, Path(tmp) / "projection")

    def test_registered_candidate_filter_cannot_change_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            regpath, reg, _ = disk_fixture(root)
            reg["scope"]["candidate_filter"] = "eligible only"
            regpath.write_bytes(p.encode(reg))
            with self.assertRaisesRegex(ValueError, "scope differs"):
                p.freeze(root, regpath, Path(tmp) / "projection")


if __name__ == "__main__":
    unittest.main()
