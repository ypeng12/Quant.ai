import os
import sys
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.broker import gap_continuation as gc  # noqa: E402


def bars_for(symbol, closes, start="2026-10-01"):
    days = pd.bdate_range(start, periods=len(closes)).strftime("%Y-%m-%d")
    return pd.DataFrame({"symbol": symbol, "date": days, "close": closes, "volume": 1e6})


def test_price_features_use_only_history_through_previous_session():
    closes = list(np.linspace(100, 130, 30))
    f = gc.price_features(bars_for("AAA", closes)).set_index("symbol").loc["AAA"]
    assert f.prev_close == pytest.approx(closes[-1])
    assert f.ret1 == pytest.approx(closes[-1] / closes[-2] - 1)
    assert f.ret5 == pytest.approx(closes[-1] / closes[-6] - 1)
    rets = pd.Series(closes).pct_change()
    assert f.vol20 == pytest.approx(rets.iloc[-20:].std())
    dv = pd.Series(closes) * 1e6
    assert f.adv20 == pytest.approx(dv.iloc[-20:].mean())


def test_news_events_keep_single_and_pair_tagged_items_only():
    news = pd.DataFrame({"id": [1, 2, 3], "created_at": ["a", "b", "c"], "headline": ["x", "y", "z"],
                         "summary": ["", "", ""], "symbols": [["AAA"], ["AAA", "BBB"], ["A", "B", "C"]],
                         "source": ["s", "s", "t"]})
    ev = gc.news_events(news).set_index("symbol")
    assert ev.loc["AAA", "n_items"] == 2 and ev.loc["BBB", "n_items"] == 1
    assert "C" not in ev.index


def test_candidates_require_gap_down_and_confirmed_first_bar_drop():
    inplay = pd.DataFrame({"symbol": ["DN", "UP", "FLAT", "BOUNCE", "SMALL"], "prev_close": [100.0] * 5,
                           "adv20": [5e9, 5e9, 5e9, 5e9, 3e8]})
    bar = pd.DataFrame({"symbol": ["DN", "UP", "FLAT", "BOUNCE", "SMALL"], "open": [97, 103, 97, 97, 97],
                        "close5": [96.5, 102, 96.9, 97.5, 96.0]})
    c = gc.candidates(inplay, bar)
    # FLAT fell only 0.1% (< 0.3%), BOUNCE rose, UP gapped up, SMALL trades < $1B a day
    assert c.symbol.tolist() == ["DN"]


def test_short_weights_skip_unshortable_and_cap_per_name():
    c = pd.DataFrame({"symbol": ["A", "B", "C"]})
    w = gc.short_weights(c, {"A": True, "B": False, "C": True})
    assert set(w) == {"A", "C"} and all(v == -gc.PER_NAME_MAX for v in w.values())
    assert gc.short_weights(c, {}) == {}


def test_schedule_flat_before_entry_and_short_after(monkeypatch):
    s = gc.GapContinuationStrategy.__new__(gc.GapContinuationStrategy)
    s.data, s.model = None, None
    s._reset(None)
    monkeypatch.setattr(gc, "build_inplay", lambda *a: pd.DataFrame({"symbol": ["DN"], "prev_close": [100.0], "adv20": [5e9]}))
    monkeypatch.setattr(gc, "first_bar", lambda *a: pd.DataFrame({"symbol": ["DN"], "open": [97.0], "close5": [96.0]}))
    at = lambda hm: pd.Timestamp(f"2026-12-08 {hm}", tz="America/New_York")
    assert s.weights(at("09:20"), date(2026, 12, 7), lambda x: True) == {}
    assert s.weights(at("09:52"), date(2026, 12, 7), lambda x: True) == {}  # signal known, entry at 10:00
    assert s.weights(at("10:00"), date(2026, 12, 7), lambda x: True) == {"DN": -gc.PER_NAME_MAX}
    # next session starts flat again
    assert s.weights(at("09:20").replace(day=9), date(2026, 12, 8), lambda x: True) == {}


def test_data_outage_keeps_targets_and_backs_off(monkeypatch):
    s = gc.GapContinuationStrategy.__new__(gc.GapContinuationStrategy)
    s.data, s.model = None, None
    s._reset(None)
    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(gc, "build_inplay", boom)
    t = pd.Timestamp("2026-12-08 09:30", tz="America/New_York")
    assert s.weights(t, date(2026, 12, 7), lambda x: True) == {}
    assert s.retry_at == t + pd.Timedelta(seconds=gc.RETRY_SECONDS)
    assert "down" in s.status["last_error"]


def test_exported_model_matches_feature_list():
    m = gc.InplayModel()
    assert len(m.coef) == len(m.features) + 384
    assert "news_surprise" not in m.features


def test_watchlist_universe_replaces_news_list(monkeypatch):
    s = gc.GapContinuationStrategy.__new__(gc.GapContinuationStrategy)
    s.data, s.model = None, None
    s._reset(None)
    seen = {}

    def fake_watch(data, prev_day, day, symbols):
        seen["symbols"] = symbols
        return pd.DataFrame({"symbol": ["NVDA", "TSLA", "SNDK"], "prev_close": [100.0] * 3, "adv20": [5e9] * 3})

    monkeypatch.setattr(gc, "build_watchlist", fake_watch)
    monkeypatch.setattr(gc, "build_inplay", lambda *a: (_ for _ in ()).throw(AssertionError("news list not used")))
    monkeypatch.setattr(gc, "first_bar", lambda *a: pd.DataFrame({"symbol": ["NVDA", "TSLA", "SNDK"], "open": [97.0, 101.0, 98.0],
                                                                   "close5": [96.0, 100.0, 97.9]}))
    at = lambda hm: pd.Timestamp(f"2026-12-09 {hm}", tz="America/New_York")
    universe = ("SNDK", "TSLA", "NVDA")
    for hm in ("09:30", "09:55"):
        s.weights(at(hm), date(2026, 12, 8), lambda x: True, universe=universe)
    w = s.weights(at("10:00"), date(2026, 12, 8), lambda x: True, universe=universe)
    assert seen["symbols"] == list(universe)
    assert w == {"NVDA": -gc.PER_NAME_MAX}  # TSLA gapped up; SNDK fell only 0.1% in the first bar


def test_late_restart_opens_nothing_new_but_keeps_held_shorts(monkeypatch):
    monkeypatch.setattr(gc, "build_inplay", lambda *a: pd.DataFrame({"symbol": ["DN", "D2"], "prev_close": [100.0] * 2,
                                                                     "adv20": [5e9] * 2}))
    monkeypatch.setattr(gc, "first_bar", lambda *a: pd.DataFrame({"symbol": ["DN", "D2"], "open": [97.0] * 2,
                                                                   "close5": [96.0] * 2}))
    at = lambda hm: pd.Timestamp(f"2026-12-08 {hm}", tz="America/New_York")
    fresh = lambda: (lambda s: (setattr(s, "data", None), setattr(s, "model", None), s._reset(None), s)[-1])(
        gc.GapContinuationStrategy.__new__(gc.GapContinuationStrategy))
    late = fresh()  # process starts at 13:41 with nothing held: no new shorts
    assert late.weights(at("13:41"), date(2026, 12, 7), lambda x: True) == {}
    assert late.status["state"] == "missed_entry"
    late = fresh()  # restart while already short DN: keep DN, do not add D2
    assert late.weights(at("13:41"), date(2026, 12, 7), lambda x: True, held=("DN",)) == {"DN": -gc.PER_NAME_MAX}
    on_time = fresh()  # entered at 10:05 keeps holding through the afternoon
    for hm in ("09:30", "09:55", "10:05"):
        on_time.weights(at(hm), date(2026, 12, 7), lambda x: True)
    assert set(on_time.weights(at("13:41"), date(2026, 12, 7), lambda x: True)) == {"DN", "D2"}
