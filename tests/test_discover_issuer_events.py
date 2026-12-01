import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discover_issuer_events as discovery


def test_exchange_fields_and_security_types():
    data = b"Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\nABC|Alpha Common Stock|G|N|N|100|N|N\nADR|Delta American Depositary Shares|G|N|N|100|N|N\nLEV|Leveraged ETF|G|N|N|100|Y|N\nPFD|Alpha Preferred Common Stock|G|N|N|100|N|N\nFIC|Synthetic Common Stock|G|Y|N|100|N|N\nFile Creation Time: 1201202610:01|||||||"
    assert set(discovery.directory({"nasdaq": data})) == {"ABC", "ADR"}


def test_issuer_role_and_uncertain_content():
    c = lambda h: discovery.classify(h, "LDOS", "Leidos Holdings, Inc. Common Stock")
    assert c("Leidos Wins a $10 Million Contract") == ("contract_award", 1)
    assert c("Leidos, Inc. Raises Revenue Guidance") == ("guidance_raised", 1)
    for h in (
        "Leidos CEO Discusses How Rival Wins Contract",
        "Leidos Could Win Contract",
        "Leidos Schedules Its Earnings Call",
        "Leidos Cuts Guidance but Raises Profit Forecast",
        "Stifel Upgrades Leidos",
        "Analysts Predict Leidos Wins Contract",
    ):
        assert c(h)[1] == 0


def test_first_seen_versions_do_not_backdate_or_reset_across_polls():
    s = "LDOS"
    event = dict(
        symbol=s,
        id="example",
        version="2026-12-01T14:05:00Z",
        headline="Leidos Wins Contract",
        source="news",
    )
    t = datetime(2026, 12, 1, 15, tzinfo=UTC)
    with sqlite3.connect(":memory:") as db:
        first = discovery.register(db, [event], {s: "Leidos Common Stock"}, t)[0]
        repeated = discovery.register(
            db, [event], {s: "Leidos Common Stock"}, t + timedelta(minutes=8)
        )[0]
        revised = discovery.register(
            db,
            [dict(event, headline="Leidos Cuts Guidance")],
            {s: "Leidos Common Stock"},
            t + timedelta(minutes=9),
        )[0]
    assert first["first_classified"] == repeated["first_classified"] == t.isoformat()
    assert revised["first_classified"] != first["first_classified"]


def test_only_complete_post_decision_first_window_and_market_excess():
    op = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    event = dict(first_classified=(op + timedelta(seconds=48)).isoformat(), direction=1)
    step = timedelta(minutes=1)
    issuer = {op + i * step: dict(o=100, c=100.4) for i in range(6)}
    spy = {t: dict(o=100, c=100.05) for t in issuer}
    review = lambda end: discovery.check_window(
        event, issuer, spy, op, op + 390 * step, end
    )
    assert review(op + 5 * step)["state"] == "awaiting_first_window"
    r = review(op + 6 * step)
    assert r["state"] == "confirmed" and r["start"] == (op + step).isoformat()
    del issuer[op + 2 * step]
    assert review(op + 60 * step)["state"] == "incomplete_first_window"


def test_shortlist_expires_and_disagreement_is_explicit():
    t = datetime(2026, 12, 1, 15, tzinfo=UTC)
    event = dict(
        symbol="LDOS",
        timely_for_intraday=True,
        direction=1,
        id="article",
        source="wire",
        event_type="contract_award",
        first_classified=(t - timedelta(minutes=6)).isoformat(),
        review=dict(state="confirmed", end=t.isoformat(), excess_return=0.003),
    )
    assert discovery.issuer_selection([event, event], t)["symbol"] == "LDOS"
    assert discovery.issuer_selection([event], t + timedelta(minutes=11)) is None
    opposite = dict(event, direction=-1, review={"state": "unconfirmed"})
    assert discovery.issuer_selection([event, opposite], t) is None


def test_newer_official_earnings_and_missing_consensus():
    common = dict(
        available_at_utc="2026-12-01T15:00:00Z",
        observation_kind="initial_inventory",
        metrics={"revenue": {"yoy_pct": 103.0}, "operating_income": {"yoy_pct": 115.0}},
    )
    filing = dict(
        common,
        filing={"report_end": "2026-07-26", "url": "https://www.sec.gov/example"},
    )
    release = dict(
        common, report_end="2026-10-25", url="https://issuer.example/quarter"
    )
    r = discovery.financial_context(filing, release)
    assert r["source"] == "issuer_release" and r["period_end"] == "2026-10-25"
    assert r["operating_trend"] == "both_growing" and r["consensus_surprise"] is None
    assert discovery.financial_context(None, None) is None


def test_old_preopen_news_only_qualifies_for_the_opening_window():
    opening = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    event = {
        "published": (opening - timedelta(hours=7)).isoformat(),
        "first_classified": (opening + timedelta(minutes=45)).isoformat(),
    }
    assert not discovery.timely_for_intraday(event, opening)
    event["first_classified"] = opening.isoformat()
    assert discovery.timely_for_intraday(event, opening)


def test_history_resumes_fixed_bounds_and_never_backdates_receipt(monkeypatch):
    import json

    day = "2026-12-01"
    end = datetime(2026, 12, 1, 15, tzinfo=UTC)
    start = end - timedelta(hours=18)
    later = end + timedelta(minutes=5)
    first_observed = later + timedelta(seconds=15)
    symbol = "LDOS"
    names = {symbol: "Leidos Common Stock"}
    current = dict(token="first", seen=["first"], pages=1, articles=1)
    calls = []

    def read_page(_sources, left, right, token, _since, _label):
        calls.append((left, right, token))
        event = dict(
            symbol=symbol,
            headline="Leidos Wins Contract",
            source="test",
            id=str(len(calls)),
            version=start.isoformat(),
            published=start.isoformat(),
            received=first_observed.isoformat(),
        )
        return [event], "second" if token == "first" else None, 1

    monkeypatch.setattr(discovery, "news_page", read_page)
    monkeypatch.setattr(discovery, "stamp", lambda: first_observed)
    with sqlite3.connect(":memory:") as db:
        progress = discovery.news_history(
            db, None, day, start, end, names, current, [], 1
        )
        assert progress["complete_through"] is None and progress["more_pages"]
        progress = discovery.news_history(
            db, None, day, start, later, names, current, [], 2
        )
        assert calls == [
            (start, end, "first"),
            (start, end, "second"),
            (end, later, None),
        ]
        assert (
            progress["complete_through"] == later.isoformat()
            and not progress["more_pages"]
        )
        payloads = [
            json.loads(r[0]) for r in db.execute("SELECT payload FROM session_events")
        ]
        assert len(payloads) == 3
        for item in payloads:
            assert (
                item["first_classified"]
                == item["received"]
                == first_observed.isoformat()
            )


def test_history_cursor_reset_and_write_failure_preserve_latest(monkeypatch):
    from requests import HTTPError, Response

    end = datetime(2026, 12, 1, 15, tzinfo=UTC)
    start = end - timedelta(hours=18)
    day = "2026-12-01"
    names = {"LDOS": "Leidos Common Stock"}
    latest = dict(token="expired", seen=["expired"], pages=1, articles=1)
    ev = dict(
        symbol="LDOS",
        headline="Leidos Wins Contract",
        source="test",
        id="current",
        version=end.isoformat(),
        published=end.isoformat(),
        received=end.isoformat(),
    )

    def reject(*_args):
        response = Response()
        response.status_code = 400
        raise HTTPError(response=response)

    monkeypatch.setattr(discovery, "news_page", reject)
    with sqlite3.connect(":memory:") as db:
        progress = discovery.news_history(
            db, None, day, start, end, names, latest, [ev], 2
        )
        assert (
            progress["error"] == "cursor_reset" and progress["complete_through"] is None
        )
        assert db.execute("SELECT COUNT(*) FROM session_events").fetchone()[0] == 1
        db.execute("""CREATE TRIGGER fail_history BEFORE INSERT ON session_events
                   WHEN NEW.payload LIKE '%historical%' BEGIN SELECT RAISE(ABORT,'fault'); END""")

        def exhausted(_sources, left, right, token, _since, _label):
            assert (left, right, token) == (start, end, None)
            return [dict(ev, id="historical")], None, 1

        monkeypatch.setattr(discovery, "news_page", exhausted)
        progress = discovery.news_history(
            db, None, day, start, end, names, latest, [ev], 1
        )
        assert (
            progress["error"] == "IntegrityError"
            and progress["complete_through"] is None
        )
        assert db.execute("SELECT COUNT(*) FROM discovery").fetchone()[0] == 1
        db.execute("DROP TRIGGER fail_history")
        progress = discovery.news_history(
            db, None, day, start, end, names, latest, [ev], 1
        )
        assert progress["complete_through"] == end.isoformat()
        assert db.execute("SELECT COUNT(*) FROM session_events").fetchone()[0] == 2


def test_only_verified_regular_sandisk_row_overrides_when_issued_description():
    from datetime import date

    data = b"""Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares
SNDK|Sandisk Corporation - Common Stock When-Issued|Q|N|N|10|N|N
SNDKV|Sandisk Corporation - Common Stock When-Issued|Q|N|N|10|N|N
OTHER|Other Corporation - Common Stock When-Issued|Q|N|N|10|N|N
File Creation Time: 1201202610:01|||||||"""
    changes = []
    result = discovery.directory({"nasdaqlisted": data}, date(2026, 12, 1), changes)
    assert result == {"SNDK": "Sandisk Corporation - Common Stock"}
    assert [r["symbol"] for r in changes] == ["SNDK"]
    assert (
        changes[0]["raw_title"].endswith("When-Issued")
        and len(changes[0]["references"]) == 2
    )
    assert not discovery.directory({"nasdaqlisted": data}, date(2025, 2, 21))
    assert not discovery.directory(
        {"nasdaqlisted": data.replace(b"Sandisk Corporation", b"Other Corporation")}
    )
    assert not discovery.directory(
        {"nasdaqlisted": data.replace(b"|Q|N|N|10|N|N", b"|Q|Y|N|10|N|N")}
    )
