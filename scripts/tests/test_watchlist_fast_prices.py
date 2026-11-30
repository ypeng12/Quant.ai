import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watchlist_fast_prices import five_minute_return, relative_return


def test_iex_reaction_requires_every_minute_of_the_comparison_and_ignores_later_bars():
    end = datetime(2026, 11, 30, 20, tzinfo=UTC)
    minute = timedelta(minutes=1)
    tape = {end - i * minute: (100, 101) for i in range(1, 6)}
    tape[end] = (1, 1e6)
    assert abs(five_minute_return(tape, end) - 0.01) < 1e-12
    tape.pop(end - 2 * minute)
    assert five_minute_return(tape, end) is None
    assert relative_return(None, 0.01) is None


def test_live_decision_waits_for_receipts_and_replay_does_not_claim_a_live_decision():
    from observe_issuer_watchlist import observation_clocks

    requested = datetime(2026, 11, 30, 20, tzinfo=UTC)
    received = requested + timedelta(seconds=8)
    live = observation_clocks(requested, True, received)
    assert (
        live["decision_at"] == received.isoformat()
        and live["input_cutoff"] == requested.isoformat()
    )
    replay = observation_clocks(requested, False, received)
    assert (
        replay["replay_as_of"] == requested.isoformat()
        and replay["decision_at"] is None
    )


def test_fast_shadow_uses_pre_event_liquidity_and_post_event_iex_without_iex_volume():
    from watchlist_fast_prices import fast_event_watch

    now = datetime(2026, 11, 30, 20, tzinfo=UTC)
    minute = timedelta(minutes=1)
    fact = {"direction": 0, "classified_at": (now - 10 * minute).isoformat()}
    regular = {
        "panel_complete": True,
        "market_data_through": (now - 20 * minute).isoformat(),
        "rows": [
            {
                "symbol": s,
                "price": 100,
                "turnover_30m": 20e6,
                "liquidity_rank": 2,
                "news": [fact] if s == "NVDA" else [],
            }
            for s in ("NVDA", "TSLA", "SNDK")
        ],
    }
    fast = {
        "symbols": {
            "NVDA": {
                "iex_latest_close": 102,
                "iex_latest_5m": {"excess": 0.009, "return": 0.01},
                "iex_relative_window_end": (now - minute).isoformat(),
            }
        }
    }

    def picks():
        return [
            r["symbol"]
            for r in fast_event_watch(regular, fast, now, now + 60 * minute)[
                "candidates"
            ]
        ]

    assert picks() == ["NVDA"]
    fact["classified_at"] = (now - 3 * minute).isoformat()
    assert not picks()
    fact.update(classified_at=(now - 10 * minute).isoformat(), direction=-1)
    assert not picks()
    fact["direction"] = 1
    regular["rows"][0]["liquidity_rank"] = 20
    assert not picks()
