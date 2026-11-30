from concurrent.futures import ThreadPoolExecutor

from research.financial_sentiment_using_prices.intraday_catalyst import (
    classify_catalyst,
)
from research.financial_sentiment_using_prices.opportunity_catalyst import (
    classify_opportunity_catalyst,
)


def article(text, *symbols, summary=""):
    return dict(headline=text, symbols=list(symbols), summary=summary)


def test_issuer_scope_and_real_evidence_hashes():
    from hashlib import sha256

    text = "Super Micro Computer reports quarterly earnings"
    clause = "Super Micro Computer reports EPS above consensus estimates."
    fact = classify_opportunity_catalyst(article(text, "SMCI", summary=clause), "SMCI")
    assert fact["eligible"] and fact["direction"] == 1
    assert fact["evidence_sha256"] == sha256(clause.encode()).hexdigest()
    assert fact["evidence_field"] == "summary"
    assert not classify_opportunity_catalyst(
        article("coin reports quarterly earnings", "COIN"), "COIN"
    )["eligible"]
    assert not classify_opportunity_catalyst(
        article("JP Morgan evaluates Apple's quarterly results", "AAPL"), "AAPL"
    )["eligible"]
    assert not classify_opportunity_catalyst(
        article("Google reports EPS above consensus estimates", "GOOGL"), "GOOGL"
    )["eligible"]
    assert not classify_opportunity_catalyst(
        article("Coinbase launches a new platform with Robinhood", "COIN", "HOOD"),
        "COIN",
    )["eligible"]
    assert classify_opportunity_catalyst(
        article("Taiwan Semiconductor Manufacturing reports quarterly results", "TSM"),
        "TSM",
    )["eligible"]


def test_original_kernel_remains_independent_under_concurrent_calls():
    row = article("Tesla reports quarterly results", "TSLA")
    expected = classify_catalyst(row, "TSLA")
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(
                classify_opportunity_catalyst,
                article("Netflix reports quarterly results", "NFLX"),
                "NFLX",
            )
            for _ in range(40)
        ]
        assert all(
            pool.map(
                lambda _: classify_opportunity_catalyst(row, "TSLA") == expected,
                range(40),
            )
        )
        assert all(f.result()["eligible"] for f in futures)
    assert classify_catalyst(row, "TSLA") == expected


def test_added_issuer_semantics_distinguish_economic_owner_and_object():
    examples = [
        (
            "BAC",
            "Bank of America raises Brent crude price forecast to $100 per barrel",
            "external_market_forecast",
        ),
        (
            "INTC",
            "Intel announces third-quarter 2026 earnings date",
            "preview_or_framework",
        ),
        (
            "AMZN",
            "Amazon announces second quarter 2026 financial results conference call",
            "preview_or_framework",
        ),
        (
            "CRM",
            "Salesforce launches recruitment drive for 1,000 junior employees",
            "nonproduct_announcement",
        ),
        (
            "MSFT",
            "Microsoft releases preliminary report on recent 365 service outage",
            "nonproduct_announcement",
        ),
    ]
    for stock, title, expected in examples:
        fact = classify_opportunity_catalyst(article(title, stock), stock)
        assert not fact["eligible"] and fact["event_type"] == expected
    fact = classify_opportunity_catalyst(
        article("Bank of America reports quarterly earnings", "BAC"), "BAC"
    )
    assert fact["eligible"]
