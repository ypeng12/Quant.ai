from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intraday_event_status import event_status


def test_claim_status_is_issuer_scoped_and_distinct_from_tone():
    assert (
        event_status(
            {"headline": "NVIDIA eyes acquisition of a software company"}, "NVDA"
        )
        == "pending_transaction"
    )
    assert (
        event_status(
            {"headline": "NVIDIA completes its acquisition of a software company"},
            "NVDA",
        )
        is None
    )
    assert (
        event_status({"headline": "Lawmakers open inquiry into NVIDIA sales"}, "NVDA")
        == "regulatory_inquiry"
    )
    assert event_status(
        {"headline": "California Attorney General launches investigation into NVIDIA"},
        "NVDA",
    ) == "regulatory_inquiry"
    assert (
        event_status(
            {
                "headline": "Lawmakers open inquiry into another firm. Tesla reports earnings."
            },
            "TSLA",
        )
        is None
    )
