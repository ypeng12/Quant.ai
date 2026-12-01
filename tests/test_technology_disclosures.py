import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from technology_disclosures import (
    ArticleText,
    assess_issuer_page,
    capture_technology,
    classify_technology,
)


def test_stage_and_issuer_assignment():
    assert (
        classify_technology(
            "AMD and Meta Advance Strategic Partnership to Power AI",
            "AMD",
            "Advanced Micro Devices",
            official=True,
        )["stage"]
        == "collaboration"
    )
    assert (
        classify_technology(
            "AMD Analyst Predicts Tesla Launches New AI Chip",
            "AMD",
            "Advanced Micro Devices",
        )
        is None
    )
    assert (
        classify_technology(
            "NVIDIA Showcases New CPU Platform", "AMD", "Advanced Micro Devices"
        )
        is None
    )
    assert (
        classify_technology("Delta Launches Flight Service", "DAL", "Delta Air Lines")
        is None
    )
    assert (
        classify_technology(
            "NVIDIA Launches New Computing Platform", "NVDA", "NVIDIA Corporation"
        )["stage"]
        == "product_announcement"
    )


def test_technology_inside_earnings_and_distinct_no_contract_amount():
    r = assess_issuer_page(
        "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027",
        "NVDA",
        [
            "Quarterly revenue was $115.8 billion.",
            "The computing platform has shipped.",
        ],
    )
    assert (
        r["headline_stage"] is None
        and r["stage"] == "shipment_started"
        and r["contract_value_usd"] is None
        and r["direction"] == 0
    )
    assert (
        assess_issuer_page(
            "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027",
            "NVDA",
            ["Net income was $55 billion."],
        )
        is None
    )


def test_collaboration_vs_customer_deployment_and_future_roadmap():
    r = assess_issuer_page(
        "Cerebras and NVIDIA Collaborate to Accelerate Agentic Inference",
        "NVDA",
        [
            "The solution will be available in the cloud this year.",
            "Deployments in customers’ data centers have also begun.",
            "Supplier X signed a $150 million contract.",
        ],
    )
    assert (
        r["headline_stage"] == "collaboration" and r["stage"] == "customer_deployment"
    )
    assert "future_roadmap" in r["observed_stages"] and r["contract_value_usd"] is None
    forecast = assess_issuer_page(
        "Cerebras and NVIDIA Collaborate to Accelerate Agentic Inference",
        "NVDA",
        [
            "NVIDIA plans to deploy GPU systems in 2027.",
            "The new chip has not shipped.",
        ],
    )
    assert not forecast["product_or_operating_evidence"]


def test_amount_requires_attributed_executed_contract():
    c = assess_issuer_page(
        "NVIDIA Launches Next Computing Platform",
        "NVDA",
        ["NVIDIA received a $1.5 billion purchase order."],
    )
    assert c["contract_value_usd"] == 1_500_000_000
    c = assess_issuer_page(
        "NVIDIA Launches Next Computing Platform",
        "NVDA",
        [
            "NVIDIA plans to receive a $6 billion purchase order.",
            "NVIDIA signed a contract worth up to $7 billion.",
            "NVIDIA paid $3 billion for computing equipment.",
            "NVIDIA signed a $1 billion purchase order.",
        ],
    )
    assert not c["contract_values_usd"]


def test_parser_excludes_crosslinks_and_boilerplate():
    p = ArticleText("NVDA")
    p.feed(
        '<p>Unrelated visitor text.</p><div class="article-body"><p>A <b>computing</b> milestone.</p><p>About NVIDIA</p><p>2027 models are now shipping.</p></div><p>NAV</p>'
    )
    assert p.paragraphs == ["A computing milestone."]


def test_repeated_observations_keep_receipts_and_ignore_future_items(tmp_path):
    url = "https://nvidianews.nvidia.com/news/example"
    entry = dict(
        symbol="NVDA",
        url=url,
        headline="NVIDIA Launches Its Computing Platform",
        published_at_utc="2026-11-30T20:00:00Z",
        available_at_utc="2026-12-01T15:01:00Z",
        first_received_at_utc="2026-12-01T15:00:00Z",
        version="receipt-a",
        observation_kind="initial_inventory",
    )
    invalid = {**entry, "url": "https://example.com/untrusted"}
    future = {**entry, "url": url + "2", "available_at_utc": "2026-12-02T18:00:00Z"}
    snapshot = dict(issuer_news=[entry, invalid, future])
    clock = ["2026-12-01T16:00:00Z"]
    calls = []

    def fetch(u):
        calls.append(u)
        return b'<div class="article-body"><p>The computing platform has shipped.</p></div>'

    first = capture_technology(snapshot, tmp_path, clock=lambda: clock[0], fetch=fetch)
    clock[0] = "2026-12-01T16:05:00Z"
    second = capture_technology(snapshot, tmp_path, clock=lambda: clock[0], fetch=fetch)
    assert (
        calls == [url]
        and len(first["pages"]) == 1
        and second["pages"] == first["pages"]
    )
    r = second["pages"][0]
    assert (
        r["feed_observation_kind"] == r["body_observation_kind"] == "initial_inventory"
    )
    assert (
        r["classified_at_utc"]
        == r["body_first_received_at_utc"]
        == "2026-12-01T16:00:00Z"
    )
    assert r["assessment"]["stage"] == "shipment_started"
    assert json.loads((tmp_path / "latest.json").read_bytes()) == second


def test_old_article_body_edit_is_timestamped_as_revision(tmp_path):
    url = "https://nvidianews.nvidia.com/news/release"
    row = dict(
        symbol="NVDA",
        url=url,
        headline="NVIDIA Launches Its Computing Platform",
        published_at_utc="2026-11-30T20:00:00Z",
        available_at_utc="2026-12-01T15:01:00Z",
        first_received_at_utc="2026-12-01T15:00:00Z",
        version="v1",
        observation_kind="initial_inventory",
    )
    clock = ["2026-12-01T16:00:00Z"]
    paragraph = ["The chip is a prototype."]

    def run():
        return capture_technology(
            {"issuer_news": [row]},
            tmp_path,
            clock=lambda: clock[0],
            fetch=lambda _: (
                '<div class="article-body"><p>' + paragraph[0] + "</p></div>"
            ).encode(),
        )["pages"][0]

    old = run()
    clock[0] = "2026-12-01T17:01:00Z"
    paragraph[0] = "The computing platform has shipped."
    new = run()
    assert old["body_observation_kind"] == "initial_inventory"
    assert (
        new["version"] != old["version"] and new["body_observation_kind"] == "revised"
    )
    assert (
        new["feed_observation_kind"] == "initial_inventory"
        and new["classified_at_utc"] == clock[0]
    )
    clock[0] = "2026-12-01T18:02:00Z"
    repeated = run()
    assert repeated["classified_at_utc"] == new["classified_at_utc"]


def test_operating_evidence_must_identify_issuer_product_in_same_statement():
    title = "AMD and Rival Collaborate on a New Computing Platform"
    split = assess_issuer_page(
        title, "AMD", ["AMD EPYC was discussed.", "Rival processors are now shipping."]
    )
    assert (
        split["product_or_operating_evidence"]
        and not split["operating_evidence_attributable"]
    )
    mixed = assess_issuer_page(
        title,
        "AMD",
        [
            "Rival's processors are now shipping; AMD EPYC processors are expected to launch next year."
        ],
    )
    assert not mixed["operating_evidence_attributable"]
    positive = assess_issuer_page(
        title,
        "AMD",
        [
            "6th Gen AMD EPYC SP7 CPU-based platforms are now shipping from server vendors."
        ],
    )
    assert (
        positive["operating_evidence_attributable"]
        and positive["attributable_stage"] == "shipment_started"
    )
    assert len(positive["attributable_evidence_sha256"]) == 64
    assert not assess_issuer_page(
        title, "AMD", ["Rival is now delivering production AI powered by Rival chips."]
    )["operating_evidence_attributable"]


def test_partner_system_must_name_the_issuer_hardware():
    title = "Cerebras and NVIDIA Collaborate to Accelerate Agentic Inference"
    r = assess_issuer_page(
        title,
        "NVDA",
        ["Initial deployment pairs NVIDIA GB300 NVL72 racks and Cerebras systems."],
    )
    assert (
        r["operating_evidence_attributable"]
        and r["attributable_stage"] == "customer_deployment"
    )
    r = assess_issuer_page(
        title,
        "NVDA",
        [
            "Customers have deployed rival chips. NVIDIA GB300 NVL72 racks are planned for 2027."
        ],
    )
    assert not r["operating_evidence_attributable"]


def test_network_budget_and_backoff_do_not_hide_cached_issuers(tmp_path):
    e = dict(
        symbol="NVDA",
        headline="NVIDIA Launches a Computing Platform",
        published_at_utc="2026-12-01T15:00:00Z",
        available_at_utc="2026-12-01T15:01:00Z",
        first_received_at_utc="2026-12-01T15:01:00Z",
        version="v1",
        observation_kind="initial_inventory",
    )
    urls = ["https://nvidianews.nvidia.com/news/" + name for name in ("A", "B", "C")]
    clock = ["2026-12-01T16:30:00Z"]
    calls = []

    def fetch(url):
        calls.append(url)
        if url == urls[0]:
            raise OSError("timeout")
        return b'<div class="article-body"><p>The computing platform has shipped.</p></div>'

    def run(urls, seconds):
        return capture_technology(
            {"issuer_news": [dict(e, url=u) for u in urls]},
            tmp_path,
            fetch=fetch,
            clock=lambda: clock[0],
            max_seconds=seconds,
        )

    first = run(urls[:2], 10)
    assert first["partial"] and len(first["pages"]) == 1
    second = run(urls, 0)
    assert len(second["pages"]) == 1 and {r["reason"] for r in second["deferred"]} == {
        "retry_backoff",
        "time_budget",
    }
    run(urls, 10)
    assert calls == urls
    clock[0] = "2026-12-01T16:36:00Z"
    run(urls, 10)
    assert calls == [*urls, urls[0]]
