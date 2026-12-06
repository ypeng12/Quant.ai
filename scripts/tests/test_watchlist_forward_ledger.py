import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

sys.path[:0] = [
    str(Path(__file__).resolve().parents[1]),
    str(Path(__file__).resolve().parents[2] / "backend"),
]
from watchlist_forward_ledger import close_day, record_scan, register, value_intent

NY = ZoneInfo("America/New_York")
DAY = datetime(2026, 11, 27, 10, tzinfo=NY)


def snapshot(directory, root, at, *, signed=True, forward=True, cutoff=None, seq=0):
    stamp = (cutoff or at).isoformat()
    fact = {
        "id": "f1",
        "version": "abc",
        "event_type": "guidance",
        "direction": 1 if signed else 0,
        "classified_at": (at - timedelta(minutes=8)).isoformat(),
    }
    candidates = ["TSLA", "NVDA"]
    rows = [
        {
            "symbol": s,
            "direction": "long",
            "price": 100,
            "excess_30m": 0.035 if s == "NVDA" else 0.022,
            "news": [fact],
        }
        for s in candidates
    ]
    computed = (at + timedelta(seconds=4)).isoformat()
    report = {
        "clock_schema_version": 2,
        "forward_ledger_policy_sha256": root.name,
        "observation_mode": "forward" if forward else "historical_replay",
        "input_cutoff": at.isoformat(),
        "decision_at": computed,
        "computed_at": computed,
        "rows": rows,
        "state": "observed",
        "capture": {"state": "complete"},
        "panel_complete": True,
        "iex_comparison": {
            "state": "observed",
            "symbols": {
                s: {"iex_relative_window_end": at.isoformat()}
                for s in ("SNDK", "NVDA", "TSLA")
            },
        },
        "iex_confirmed_event_watch": {
            "conditions_missing_by_symbol": {s: [] for s in ("SNDK", "NVDA", "TSLA")}
        },
        "news_coverage": {"nvidia_newsroom": {"status": "observed"}},
        "candidates": candidates if signed else [],
        "price_confirmed_event_watch": [] if signed else candidates,
        "price_timeliness": "current",
        "market_data_through": stamp,
    }
    directory = directory / "observations"
    directory.mkdir(exist_ok=True)
    path = directory / (str(seq) + ".json")
    path.write_text(json.dumps(report))
    return path


def test_only_first_contemporaneous_intent_and_real_minute_prices_are_used(tmp_path):
    root = register(tmp_path, DAY - timedelta(hours=1))
    first = snapshot(tmp_path, root, DAY)
    now = DAY + timedelta(seconds=6)
    record_scan(root, first, now)
    session = root / DAY.date().isoformat()
    original = (session / "intent.json").read_bytes()
    intent = json.loads(original)
    assert intent["symbol"] == "NVDA" and intent["feed"] == "sip"
    assert (
        intent["entry_at"] == "2026-11-27T10:01:00-05:00"
        and intent["exit_at"] == "2026-11-27T12:55:00-05:00"
    )
    record_scan(root, first, now)
    later = DAY + timedelta(minutes=5)
    record_scan(
        root, snapshot(tmp_path, root, later, seq=1), later + timedelta(seconds=6)
    )
    assert (session / "intent.json").read_bytes() == original
    prices = {intent["entry_at"]: 110, intent["exit_at"]: 105}
    books = value_intent(intent, prices)
    assert books["5"]["net_pnl"] < 0 and books["15"]["net_pnl"] < books["5"]["net_pnl"]
    assert all(0 < b["entry_gross_fraction"] <= 0.70 for b in books.values())
    assert value_intent(intent, {intent["entry_at"]: 110}) is None
    # A later perfect quote cannot substitute for either required one-minute open.
    fake = MagicMock()
    fake.__enter__.return_value = fake
    raw = {
        "bars": {
            "NVDA": [
                {"t": "2026-11-27T15:02:00Z", "o": 1.0},
                {"t": "2026-11-27T17:55:00Z", "o": 105},
            ]
        },
        "next_page_token": None,
    }
    fake.get.return_value.content = json.dumps(raw).encode()
    fake.get.return_value.json.return_value = raw
    close = DAY.replace(hour=13, minute=21)
    receipt = close_day(root, DAY.date(), close, lambda: fake)
    assert (
        receipt["state"] == "missing_exact_execution_bar"
        and receipt["observed_window_accounts"] is None
    )
    assert set(receipt["full_session_net_pnl"].values()) == {None}
    assert close_day(root, DAY.date(), close, lambda: None) == receipt


def test_replay_stale_input_or_repeated_tick_cannot_open_a_position(tmp_path):
    root = register(tmp_path, DAY - timedelta(hours=1))
    now = DAY + timedelta(seconds=4)
    with pytest.raises(ValueError, match="contemporaneous"):
        record_scan(root, snapshot(tmp_path, root, DAY, forward=False), now)
    record_scan(
        root,
        snapshot(tmp_path, root, DAY, cutoff=DAY - timedelta(minutes=15), seq=1),
        now,
    )
    assert not (root / DAY.date().isoformat() / "intent.json").exists()
    receipt = close_day(root, DAY.date(), DAY.replace(hour=13, minute=20), lambda: None)
    assert (
        receipt["state"] == "no_observed_signal"
        and receipt["observed_window_accounts"]["5"]["net_pnl"] == 0
    )
    assert (
        receipt["coverage"] == "partial_or_missing"
        and receipt["full_session_net_pnl"]["5"] is None
    )


def test_priced_short_pays_both_costs_and_never_sizes_up_after_a_gap_down():
    intent = {"side": -1, "entry_at": "entry", "exit_at": "exit", "signal_price": 200}
    marked = value_intent(intent, {"entry": 150.0, "exit": 140.0})
    for bps in (5, 15):
        book = marked[str(bps)]
        n = abs(book["signed_shares"])
        assert book["signed_shares"] < 0 and n < 50_000 * 0.70 / 200
        assert book["net_pnl"] == pytest.approx(n * 10 - (150 + 140) * n * bps / 10000)
        assert book["ending_equity"] == 50_000 + book["net_pnl"]


def test_fully_covered_abstention_can_be_reported_as_zero_and_missing_days_stay_unknown(
    tmp_path,
):
    from report_watchlist_forward_ledger import daily_rows

    root = register(tmp_path, DAY.replace(day=25, hour=9, minute=0))
    folder = root / "2026-11-27"
    folder.mkdir()
    # November 27 is a 42-bar exchange session. Valid scans are slots 6 through 39.
    for slot in range(6, 40):
        at = DAY + timedelta(minutes=(slot - 6) * 5)
        source = snapshot(tmp_path, root, at, seq=slot)
        projected = json.loads(source.read_bytes())
        projected["candidates"] = []
        source.write_text(json.dumps(projected))
        record_scan(root, source, at + timedelta(seconds=6))
    end = DAY.replace(hour=13, minute=21)
    close = close_day(root, DAY.date(), end, lambda: None)
    assert close["expected_scan_count"] == 34 and close["coverage"] == "full_session"
    assert close["full_session_net_pnl"] == {"5": 0.0, "15": 0.0}
    daily = daily_rows(root, DAY.date(), end)
    assert [r["session"] for r in daily] == ["2026-11-25", "2026-11-27"]
    assert (
        daily[0]["status"] == "missing_close_receipt"
        and daily[0]["full_session_net_pnl"]["5"] is None
    )
    assert daily[1]["observed_window_net_pnl"]["15"] == 0


@pytest.mark.parametrize("failure", ["late", "stale_liquidity"])
def test_all_unusable_scans_never_become_full_session_zero(tmp_path, failure):
    root = register(tmp_path, DAY - timedelta(hours=1))
    for slot in range(6, 40):
        at = DAY + timedelta(minutes=(slot - 6) * 5)
        when = at + timedelta(seconds=68 if failure == "late" else 6)
        source = snapshot(tmp_path, root, at, seq=slot)
        if failure == "stale_liquidity":
            report = json.loads(source.read_bytes())
            report.update(
                price_timeliness="delayed",
                market_data_through=(at - timedelta(minutes=30)).isoformat(),
                candidates=[],
            )
            report["iex_confirmed_event_watch"]["conditions_missing_by_symbol"][
                "NVDA"
            ] = ["consolidated_liquidity_missing_or_stale"]
            source.write_text(json.dumps(report))
        record_scan(root, source, when)
    receipt = close_day(root, DAY.date(), DAY.replace(hour=13, minute=21), lambda: None)
    assert len(receipt["incomplete_input_slots"]) == 34 and receipt[
        "full_session_net_pnl"
    ] == {"5": None, "15": None}
    assert (
        receipt["observed_window_accounts"] is None
        and receipt["state"] == "no_complete_scan_coverage"
    )


def test_entry_minute_is_after_durable_choice_publication(tmp_path):
    root = register(tmp_path, DAY - timedelta(hours=1))
    path = snapshot(tmp_path, root, DAY)
    before = DAY + timedelta(seconds=59, milliseconds=960)
    after = DAY + timedelta(minutes=1, milliseconds=110)
    directory = root / DAY.date().isoformat()

    def acknowledgement():
        assert (directory / "choice.json").is_file()
        assert not (directory / "intent.json").exists()
        return after

    record_scan(root, path, before, publication_clock=acknowledgement)
    intent = json.loads((directory / "intent.json").read_bytes())
    assert datetime.fromisoformat(intent["intent_at"]) == after
    assert datetime.fromisoformat(intent["entry_at"]) == DAY + timedelta(minutes=2)


def test_recovery_cannot_backdate_an_unacknowledged_choice(tmp_path):
    root = register(tmp_path, DAY - timedelta(hours=1))
    path = snapshot(tmp_path, root, DAY)

    def crash():
        raise RuntimeError("test interruption after publication")

    with pytest.raises(RuntimeError):
        record_scan(root, path, DAY + timedelta(seconds=5), publication_clock=crash)
    record_scan(root, path, DAY + timedelta(minutes=2))
    folder = root / DAY.date().isoformat()
    assert (folder / "choice_expired.json").exists() and not (
        folder / "intent.json"
    ).exists()
    receipt = close_day(root, DAY.date(), DAY.replace(hour=13, minute=21), lambda: None)
    assert (
        receipt["state"] == "selection_expired_before_entry"
        and receipt["full_session_net_pnl"]["5"] is None
    )


def test_compatible_retired_policy_settles_its_own_open_intent(tmp_path):
    from hashlib import sha256
    from watchlist_forward_ledger import (
        close_registered_policies,
        encoded,
        specification,
    )

    older = register(tmp_path, DAY - timedelta(hours=1))
    record_scan(older, snapshot(tmp_path, older, DAY), DAY + timedelta(seconds=6))
    spec = json.loads(encoded(specification()))
    spec["source_sha256"]["scripts/watchlist_forward_ledger.py"] = (
        "different-code-release"
    )
    identity = sha256(encoded(spec)).hexdigest()
    active = older.parent / identity
    active.mkdir()
    (active / "registration.json").write_bytes(
        encoded(
            {
                "spec": spec,
                "registered_at": (DAY + timedelta(minutes=1)).isoformat(),
                "sha256": identity,
            }
        )
    )
    fake = MagicMock()
    fake.__enter__.return_value = fake
    raw = {
        "bars": {
            "NVDA": [
                {"t": "2026-11-27T15:01:00Z", "o": 110.0},
                {"t": "2026-11-27T17:55:00Z", "o": 111.0},
            ]
        },
        "next_page_token": None,
    }
    fake.get.return_value.content = json.dumps(raw).encode()
    fake.get.return_value.json.return_value = raw
    close_registered_policies(
        active, DAY.date(), DAY.replace(hour=13, minute=21), lambda: fake
    )
    previous = json.loads((older / DAY.date().isoformat() / "close.json").read_bytes())
    current = json.loads((active / DAY.date().isoformat() / "close.json").read_bytes())
    assert previous["policy_sha256"] == older.name and previous["state"] == "priced"
    assert previous["observed_window_accounts"]["5"]["net_pnl"] > 0
    assert (
        current["policy_sha256"] == active.name
        and current["intent"] is None
        and current["observed_window_accounts"] is None
    )
    assert (older / "retired.json").exists()
