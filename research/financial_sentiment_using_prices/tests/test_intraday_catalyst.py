import hashlib
import pytest

from research.financial_sentiment_using_prices.intraday_catalyst import (
    classify_catalyst,
)


def assess(title, summary=""):
    return classify_catalyst(
        {"headline": title, "summary": summary, "symbols": ["TSLA"]}, "TSLA"
    )


@pytest.mark.parametrize(
    "title, kind",
    [
        ("Tesla launches a battery system", "product_release"),
        ("Tesla signs a definitive supply agreement", "signed_agreement"),
        (
            "Tesla completes its acquisition of a hardware startup",
            "completed_transaction",
        ),
        ("Tesla begins mass production of a truck", "production_update"),
        (
            "Tesla reports fiscal second quarter 2026 financial results",
            "financial_disclosure",
        ),
    ],
)
def test_issuer_action_needs_price_to_supply_direction(title, kind):
    event = assess(title)
    assert (event["eligible"], event["event_type"], event["direction"]) == (
        True,
        kind,
        0,
    )


@pytest.mark.parametrize(
    "title",
    [
        "NVIDIA Board Reinstates Jensen Huang as President, CEO and Board Director",
        "NVIDIA Reinstates Jensen Huang as President and CEO",
        "NVIDIA’s board of directors has reinstated Jensen Huang as chief executive officer.",
    ],
)
def test_reported_ceo_reinstatement_still_needs_market_direction(title):
    event = classify_catalyst({"symbols": ["NVDA"], "headline": title}, "NVDA")
    assert (event["eligible"], event["event_type"], event["direction"]) == (
        True,
        "ceo_reinstatement",
        0,
    )
    assert event["reason"] == "reported_issuer_action"
    assert event["evidence_field"] == "headline"
    assert event["evidence_sha256"] == hashlib.sha256(title.encode()).hexdigest()


@pytest.mark.parametrize(
    "title",
    [
        "Government Pushes NVIDIA to Reinstate Jensen Huang as CEO",
        "NVIDIA Board May Reinstate Jensen Huang as CEO",
        "NVIDIA Board Denies It Reinstated Jensen Huang as CEO",
        "NVIDIA Board Rejects Proposal to Reinstate Jensen Huang as CEO",
        "Analyst: NVIDIA Reinstates Jensen Huang as CEO",
        "NVIDIA Reinstates Jensen Huang as CEO, Analyst Claims",
        "NVIDIA Reinstates Jensen Huang as CEO, Sources Say",
        "NVIDIA's Former CEO Jensen Huang Joins Another Company as CEO",
        "NVIDIA Reinstates Jensen Huang as CEO of Its Robotics Subsidiary",
        "NVIDIA and Tesla Reinstate Jensen Huang as CEO",
        "NVIDIA Reinstates Tesla Director Jane Smith as CEO",
        "NVIDIA CEO Reinstates Jane Smith as Chief Financial Officer",
        "NVIDIA Reinstates Its Plan to Appoint Jensen Huang as CEO",
        "NVIDIA Appoints Jane Smith as Its New CEO",
    ],
)
def test_other_leadership_headlines_do_not_trigger_a_reinstatement(title):
    event = classify_catalyst({"symbols": ["NVDA"], "headline": title}, "NVDA")
    assert not event["eligible"]
    assert event["direction"] == 0


@pytest.mark.parametrize(
    "title",
    [
        "Lawmakers open an investigation into Tesla",
        "A broker reports Tesla revenue above estimates",
        "Tesla announces its earnings conference call date",
        "Tesla may launch new battery systems",
        "Tesla eyes a merger with a startup",
        "Tesla signs an agreement to acquire a startup",
        "Tesla shares rise after a product launch",
        "Tesla never signs the new supply agreement",
        "Tesla and NVIDIA launch a new GPU platform",
        "Tesla's supplier launches a battery system",
        "Tesla earnings forecast rises",
        "Tesla EPS estimates",
        "Tesla unveils its long-term financial model",
    ],
)
def test_context_and_unconfirmed_actions_are_ineligible(title):
    assert not assess(title)["eligible"]


@pytest.mark.parametrize(
    "title, expected, reference",
    [
        ("Tesla reports EPS of $0.80 vs $1.00 consensus", -1, "analyst_estimates"),
        ("Tesla reports Q2 revenue above analyst estimates", 1, "analyst_estimates"),
        (
            "Tesla raises its fiscal 2026 revenue guidance to $400 million",
            1,
            "prior_issuer_guidance",
        ),
        ("Tesla cuts its fiscal 2026 earnings guidance", -1, "prior_issuer_guidance"),
        (
            "Tesla increases fiscal 2026 capex guidance to $25 billion",
            0,
            "prior_issuer_guidance",
        ),
        ("Tesla issues revenue guidance below analyst expectations", 0, None),
        ("Tesla reports revenue of $1 billion vs $999 million consensus", 0, None),
    ],
)
def test_comparison_type_and_units_control_sign(title, expected, reference):
    result = assess(title)
    assert result["eligible"] and (result["direction"], result["reference"]) == (
        expected,
        reference,
    )


def test_owned_summary_can_supply_comparison_and_period_without_a_target_transfer():
    headline = "Tesla reports Q2 2026 results"
    clause = "Tesla reported second-quarter 2026 earnings per share of $0.33, missing analyst expectations of $0.51."
    result = assess(headline, clause)
    assert result["direction"] == -1 and result["evidence_field"] == "summary"
    assert result["evidence_sha256"] == hashlib.sha256(clause.encode()).hexdigest()
    assert result["fiscal_event_key"] == "TSLA:2026Q2:earnings_comparison"
    assert assess(headline, "An analyst says its EPS beat estimates.")["direction"] == 0
    assert (
        assess(
            headline,
            "NVIDIA revenue beat estimates while Tesla reported financial results.",
        )["direction"]
        == 0
    )


def test_unsettled_or_conflicting_metrics_do_not_select_a_side():
    assert not assess("Tesla EPS beats estimates but revenue misses estimates")[
        "eligible"
    ]
    result = assess(
        "Tesla EPS beats analyst estimates",
        "Tesla reported revenue below expectations.",
    )
    assert result["event_type"] == "mixed_fundamentals" and not result["eligible"]
