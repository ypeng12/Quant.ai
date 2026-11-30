"""Synthetic issuer-filter and inference-input regressions."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intraday_headline_tone import digest, prepare, run, write_rows  # noqa: E402


def article(headline, symbol="NVDA", **extra):
    return {
        "id": "example",
        "headline": headline,
        "summary": "Tesla loses the entire company.",
        "symbols": [symbol],
        "created_at": "2026-10-02T10:00:00Z",
        "updated_at": "2026-10-03T10:00:00Z",
        "actual_received_at": "2026-11-20T12:00:00Z",
        "source": "synthetic",
        **extra,
    }


class IntradayHeadlineToneTests(unittest.TestCase):
    def test_inference_batch_size_is_applied_and_recorded(self):
        class Model:
            metadata = {"model_id": "fixture"}

            def __init__(self):
                self.batches = []

            def predict(self, texts):
                self.batches.append(len(texts))
                return [
                    dict(
                        scores=dict(positive=0.1, negative=0.2, neutral=0.7),
                        input_sha256=digest(text),
                        label="neutral",
                        input_tokens=4,
                        truncated=False,
                    )
                    for text in texts
                ]

        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "news.jsonl.gz"
            write_rows(
                source,
                [article("Nvidia releases results", id=str(i)) for i in range(9)],
            )
            for options, expected_size in [({}, 8), ({"batch_size": 1}, 1)]:
                model = Model()
                with patch(
                    "intraday_headline_tone.load_pinned_model", return_value=model
                ):
                    receipt = run(source, root / str(expected_size), None, **options)
                self.assertEqual(receipt["inference_batch_size"], expected_size)
                self.assertEqual(
                    model.batches, [8, 1] if expected_size == 8 else [1] * 9
                )

    def test_only_first_literal_company_clause_is_scored(self):
        headline = "Nvidia launches a chip while Nvidia announces a contract."
        clause, meta, reason = prepare(article(headline))
        self.assertIsNone(reason)
        self.assertEqual(clause, "Nvidia launches a chip")
        self.assertEqual(meta["company_clause_count"], 2)
        self.assertEqual(meta["event_type"], "product")
        self.assertEqual(meta["text_hash"], digest(clause))
        self.assertEqual(meta["headline_hash"], digest(headline))
        self.assertEqual(meta["actual_received_at"], "2026-11-20T12:00:00Z")
        self.assertNotIn("headline", meta)
        self.assertNotIn("summary", meta)

    def test_issuer_filter(self):
        for headline, tag, reason in [
            ("The NVDA board nominates a director", "NVDA", None),
            ("SNDK releases quarterly results", "SNDK", None),
            ("TSLA reports quarterly revenue", "TSLA", None),
            ("Tesla opens a factory", "NVDA", "issuer_not_tagged"),
            ("Nvidian research notes are discussed", "NVDA", "issuer_not_leading"),
            ("Another firm beats Nvidia", "NVDA", "issuer_not_leading"),
            (
                "Nvidia launches a chip while Tesla closes a factory",
                "NVDA",
                "multiple_target_issuers",
            ),
            ("Nvidia could file a claim", "NVDA", "speculative_or_question"),
            ("Nvidia announces a contract?", "NVDA", "speculative_or_question"),
            ("Nvidia Shares Rise After Earnings", "NVDA", "share_price_commentary"),
            ("Nvidia Falls 5% After Earnings", "NVDA", "share_price_commentary"),
        ]:
            with self.subTest(headline=headline):
                self.assertEqual(prepare(article(headline, tag))[2], reason)
        self.assertEqual(
            prepare(article("NVDA reports results", headline_truncated=True))[2],
            "headline_truncated",
        )


if __name__ == "__main__":
    unittest.main()
