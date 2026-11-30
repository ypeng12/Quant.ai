from datetime import date
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.opening_activity_decision import router
from backend.app.research.catalyst_clock import session_catalysts

app = FastAPI()
app.include_router(router)
client = TestClient(app)
url = "/api/research/opening_activity/catalyst-decision"


def fixture_version(key, updated, received, classified, *, eligible=True):
    prefix = "2026-11-20T"
    return dict(
        id="article",
        version_sha256=key * 64,
        headline_hash="f" * 64,
        created_at=prefix + "13:30:00Z",
        updated_at=prefix + updated,
        actual_received_at=prefix + received,
        classified_at=(prefix + classified if classified else None),
        assessments={
            "NVDA": dict(eligible=eligible, direction=1, event_type="reported_earnings")
        }
        if classified
        else {},
    )


def test_versions_retire_before_new_classification_and_older_deliveries_do_not_restore():
    session = date(2026, 11, 20)
    initial = fixture_version("a", "13:30:00Z", "13:31:00Z", "14:28:00Z")
    revised = fixture_version(
        "b", "14:37:00Z", "14:38:00Z", "14:48:00Z", eligible=False
    )
    stale = fixture_version("c", "13:32:00Z", "14:41:00Z", "14:42:00Z")
    versions = [revised, stale, initial]
    assert len(session_catalysts(versions, session, 0)) == 1
    assert "cancel_slot" not in session_catalysts(versions, session, 0)[0]
    assert session_catalysts(versions, session, 1) == []
    assert session_catalysts(versions, session, 4) == []
    pending = fixture_version("d", "14:37:00Z", "14:38:00Z", None)
    assert session_catalysts([initial, pending], session, 1) == []


def test_headline_reprints_compete_once_per_stock_after_revision_validity_check():
    session = date(2026, 11, 20)
    first = fixture_version("a", "13:30:00Z", "13:31:00Z", "14:28:00Z")
    copy = {
        **fixture_version("b", "14:33:00Z", "14:34:00Z", "14:35:00Z"),
        "id": "reprint",
    }
    outcome = session_catalysts([copy, first], session, 4)
    assert [e["id"] for e in outcome] == ["article"]
    withdrawn = fixture_version("c", "14:37:00Z", "14:38:00Z", None)
    assert [
        e["id"] for e in session_catalysts([copy, first, withdrawn], session, 4)
    ] == ["reprint"]


def body(cutoff=1):
    def bars(growing=False):
        return [
            dict(
                slot=i,
                open=100 + i if growing else 100,
                high=110,
                low=90,
                close=101 + i if growing else 100,
                volume=1500,
            )
            for i in range(cutoff + 1)
        ]

    return dict(
        session="2026-11-20",
        equity=50000,
        as_of_slot=cutoff,
        bars_by_symbol={s: bars(s == "NVDA") for s in ("NVDA", "TSLA", "SNDK")},
        benchmark_bars=bars(),
        opening_ratios=dict(NVDA=0.6, TSLA=0.5, SNDK=0.4) if cutoff >= 2 else None,
        versions=[fixture_version("a", "13:30:00Z", "13:31:00Z", "14:28:00Z")],
    )


def test_http_routing_closed_bars_actual_clocks_and_pending_fill():
    initial = client.post(url, json=body()).json()
    assert initial["selected_catalyst"]["symbol"] == "NVDA"
    assert initial["events"] == [] and initial["pending"]
    assert initial["strategy_id"] == "issuer_catalyst_released_cash_v2"
    variant = initial["event_priority_comparison"]
    assert variant["strategy_id"] == "issuer_catalyst_reaction_v1"
    assert (
        variant["events"] == []
        and variant["pending"]
        and variant["strategy_id"] != initial["strategy_id"]
    )
    after = client.post(url, json=body(2)).json()
    assert after["positions"]["NVDA"] > 0
    late = body()
    late["versions"][0]["classified_at"] = "2026-11-20T14:40:01Z"
    assert client.post(url, json=late).json()["eligible_news_versions"] == []
    bad = body()
    bad["benchmark_bars"].pop()
    assert client.post(url, json=bad).status_code == 422
    bad = body()
    bad["versions"][0]["classified_at"] = "2026-11-20T13:29:00Z"
    assert client.post(url, json=bad).status_code == 422


def test_concentration_is_opt_in_and_keeps_pending_separate_from_fills():
    base = client.post(url, json=body()).json()
    assert "strength_concentration" not in base
    enabled = client.post(url, json=dict(body(), compare_concentration=True))
    assert enabled.status_code == 200
    expanded = enabled.json()
    variant = expanded.pop("strength_concentration")
    assert expanded == base
    assert variant["fills"] == [] and variant["positions"] == {}
    filtered = variant["relative_strength_entries_only"]
    assert filtered["net_pnl"] == 0 and filtered["included_base_entries"] == 0
    assert "pending" not in filtered and not filtered["fills"]
    (queued,) = variant["pending"]
    assert queued["requested_signed_shares"] > queued["shares"] > 0
    assert queued["boost_budget_shares"] > 0
    after = client.post(url, json=dict(body(2), compare_concentration=True)).json()
    filled = after["strength_concentration"]
    assert filled["reference_net"] == after["net_pnl"]
    assert filled["fills"][0]["signed_shares"] > after["events"][0]["signed_shares"]
    assert sum(filled["positions"].values()) == filled["fills"][0]["signed_shares"]
    assert filled["offers"][0]["selected"]
    assert 0 < filled["fills"][0]["gross_at_fill"] <= 0.95
    filtered = filled["relative_strength_entries_only"]
    assert filtered["included_base_entries"] == 1 and filtered["skipped_base_entries"] == 0
    assert filtered["positions"] == filled["positions"]
    assert filtered["net_pnl"] == filled["net_pnl"]


def test_missing_opening_information_marks_optional_book_waiting():
    payload = body(-1)
    payload["versions"] = []
    result = client.post(url, json=dict(payload, compare_concentration=True))
    assert result.status_code == 200
    value = result.json()
    comparison = value["strength_concentration"]
    assert (
        value["state"].startswith("waiting")
        and comparison["state"] == "waiting_for_first_close"
    )
    assert (
        comparison["net_pnl"] is None
        and not comparison["pending"]
        and not comparison["fills"]
    )
    filtered = comparison["relative_strength_entries_only"]
    assert filtered["state"] == "waiting_for_first_close" and filtered["net_pnl"] is None
    assert filtered["included_base_entries"] is None and filtered["ending_equity"] is None


def test_dated_decisions_follow_the_exchange_early_close():
    payload = body(41)
    payload.update(session="2026-11-27", versions=[])
    for rows in [*payload["bars_by_symbol"].values(), payload["benchmark_bars"]]:
        for bar in rows:
            bar.update(open=100, high=101, low=99, close=100)
    result = client.post(url, json=payload)
    assert result.status_code == 200 and result.json()["state"] == "complete"
    assert client.post(url, json=dict(payload, session="2026-11-26")).status_code == 422
    for rows in [*payload["bars_by_symbol"].values(), payload["benchmark_bars"]]:
        rows.append(dict(rows[-1], slot=42))
    assert client.post(url, json=dict(payload, as_of_slot=42)).status_code == 422
