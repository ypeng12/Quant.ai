from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from backend.app.research.issuer_watchlist import rank_issuers
from backend.app.research.opportunity_rotation import PANEL

NY = ZoneInfo("America/New_York")
OPEN = datetime(2026, 11, 27, 9, 30, tzinfo=NY)
CLOSE = OPEN.replace(hour=13, minute=0)


def bar(op, close, volume=1_000_000):
    return op, max(op, close), min(op, close), close, volume


def test_only_signed_liquid_issuer_with_post_classification_bar_is_eligible():
    flat = {i: bar(100, 100) for i in range(6)}
    names = {s: flat for s in PANEL}
    names["NVDA"] = {i: bar(100 + i, 101 + i, 2_000_000) for i in range(6)}
    names["MARA"] = {i: bar(2, 2.1, 8_000_000) for i in range(6)}
    fact = {
        "id": "test",
        "eligible": True,
        "direction": 1,
        "event_type": "earnings_comparison",
        "received_at": OPEN.isoformat(),
        "classified_at": OPEN + timedelta(minutes=2),
    }

    def lookup(facts, at=OPEN + timedelta(minutes=30)):
        result = rank_issuers(
            names,
            flat,
            5,
            OPEN,
            CLOSE,
            at,
            {"NVDA": facts, "MARA": facts},
            {"complete_captures": 1},
        )
        return result["candidates"], {r["symbol"]: r for r in result["rows"]}

    candidates, rows = lookup([fact])
    assert candidates == ["NVDA"] and rows["NVDA"]["direction"] == "long"
    assert "price_below_5" in rows["MARA"]["reasons"]
    assert lookup([dict(fact, classified_at=OPEN + timedelta(minutes=27))])[0] == []
    assert lookup([fact, dict(fact, direction=-1)])[0] == []
    future = dict(fact, direction=-1, classified_at=OPEN + timedelta(minutes=31))
    assert lookup([fact, future])[0] == ["NVDA"]
    assert lookup([fact], CLOSE - timedelta(minutes=5))[0] == []
    unsigned = dict(fact, direction=0, event_type="ceo_reinstatement")
    result = rank_issuers(
        names,
        flat,
        5,
        OPEN,
        CLOSE,
        OPEN + timedelta(minutes=30),
        {"NVDA": [unsigned]},
        {"complete_captures": 0},
    )
    assert result["candidates"] == [] and result["price_confirmed_event_watch"] == [
        "NVDA"
    ]
    for extra in (
        [dict(fact, direction=-1)],
        [dict(unsigned, classified_at=OPEN + timedelta(minutes=28))],
    ):
        signals = extra if extra[0]["direction"] == 0 else [unsigned, *extra]
        result = rank_issuers(
            names,
            flat,
            5,
            OPEN,
            CLOSE,
            OPEN + timedelta(minutes=30),
            {"NVDA": signals},
            {"complete_captures": 1},
        )
        assert result["price_confirmed_event_watch"] == []
    delayed, rows = lookup([fact], OPEN + timedelta(hours=2))
    assert not delayed and rows["NVDA"]["delayed_signed_observation"]
    assert "consolidated_price_older_than_five_minutes" in rows["NVDA"]["reasons"]
    names["NVDA"][5] = bar(105, 104.90, 2_000_000)
    before_last = dict(fact, classified_at=OPEN + timedelta(minutes=24))
    picks, rows = lookup([before_last])
    assert (
        not picks
        and "post_classification_return_not_confirmed" in rows["NVDA"]["reasons"]
    )
    names["NVDA"][5] = bar(105, 106, 2_000_000)
    names["MU"] = {}
    assert lookup([fact])[0] == []
