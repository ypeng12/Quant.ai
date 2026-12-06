from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from observe_primary_disclosures import (
    price_response,
    register,
    select_disclosure,
    tech_events,
)
from observe_software_releases import collect_software_releases
from score_discovered_events import DISCLOSURE_POLICY, initialize

OPEN = datetime(2026, 12, 2, 14, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def test_stale_revision_or_unattributed_operation_cannot_start_a_tech_trade():
    page = dict(
        symbol="NVDA",
        url="https://example.org/company",
        published_at_utc=OPEN.isoformat(),
        available_at_utc=OPEN.isoformat(),
        body_first_received_at_utc=OPEN.isoformat(),
        version="v",
        feed_observation_kind="newly_observed",
        body_observation_kind="newly_observed",
        assessment=dict(
            effective_stage="customer_deployment",
            observed_stages=["customer_deployment"],
            operating_evidence_attributable=True,
            attributable_stage="customer_deployment",
            contract_value_usd=None,
        ),
    )

    def use(p):
        return tech_events({"pages": [p]}, OPEN, OPEN + MINUTE)[0]["research_eligible"]

    assert use(page)
    assert not use({**page, "body_observation_kind": "revised"})
    assert not use({**page, "feed_observation_kind": "initial_inventory"})
    assert not use(
        {
            **page,
            "assessment": {
                **page["assessment"],
                "operating_evidence_attributable": False,
            },
        }
    )


def test_after_hours_works_at_next_open_and_mixed_reactions_do_not_select():
    data = dict(
        id="sample",
        event_type="earnings",
        symbol="A",
        source="SEC",
        timely_for_intraday=True,
        first_classified=(OPEN - timedelta(hours=17)).isoformat(),
    )
    spy = {OPEN + i * MINUTE: {"o": 100.0, "c": 100.0} for i in range(5)}
    down = {k: {"o": 100.0, "c": 99.6} for k in spy}
    review, side = price_response(
        data, down, spy, OPEN, OPEN + 390 * MINUTE, OPEN + 5 * MINUTE
    )
    e = {**data, "direction": side, "review": review}
    assert side == -1 and select_disclosure([e], OPEN + 6 * MINUTE)["direction"] == -1
    assert select_disclosure([e, {**e, "direction": 1}], OPEN + 6 * MINUTE) is None
    assert select_disclosure([e], OPEN + 16 * MINUTE) is None
    assert (
        price_response(data, {}, spy, OPEN, OPEN + 390 * MINUTE, OPEN + 5 * MINUTE)[1]
        == 0
    )


def test_evidence_receipt_and_parallel_ledger_keep_original_times():
    d = dict(id="r", version="v", event_type="e")
    with sqlite3.connect(":memory:") as db:
        register(db, [d], OPEN)
        register(db, [d], OPEN + MINUTE)
        assert d["first_classified"] == OPEN.isoformat()
        initialize(db, OPEN, DISCLOSURE_POLICY)
        try:
            initialize(db, OPEN)
        except ValueError:
            pass
        else:
            raise AssertionError("Independent policies must not share a database")


def test_software_baseline_revision_and_prerelease_do_not_become_orders(tmp_path):
    import json

    class PublicReleases:
        def __init__(self):
            self.received = OPEN
            self.body = "A"

        def get(self, label, url, params):
            repo = url.split("/repos/")[1].split("/releases")[0]
            row = {
                "tag_name": "v2rc1",
                "name": "preview",
                "id": 1,
                "body": self.body,
                "draft": False,
                "html_url": f"https://github.com/{repo.lower()}/releases/tag/v2rc1",
                "published_at": OPEN.isoformat(),
                "prerelease": True,
            }
            return json.dumps([row]).encode(), self.received

    data = PublicReleases()
    first = collect_software_releases(tmp_path, data, OPEN)["feeds"]["amd/gaia"][
        "events"
    ][0]
    assert first["observation_kind"] == "initial_inventory" and first["direction"] == 0
    assert first["event_type"] == "software_prerelease"
    data.received = OPEN + 20 * MINUTE
    repeated = collect_software_releases(tmp_path, data, data.received)["feeds"][
        "amd/gaia"
    ]["events"][0]
    assert repeated["received"] == first["received"]
    data.received += 20 * MINUTE
    data.body = "revised"
    revised = collect_software_releases(tmp_path, data, data.received)["feeds"][
        "amd/gaia"
    ]["events"][0]
    assert (
        revised["observation_kind"] == "revised"
        and revised["received"] == data.received.isoformat()
    )
