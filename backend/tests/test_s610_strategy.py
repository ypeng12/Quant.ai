from datetime import date

from app.broker.s610_strategy import plan, trading_sessions

S = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30"]
GO = "2026-12-21"


def sig(sym, rule="S10R", dist=-0.2):
    return {"symbol": sym, "rule": rule, "dist_hi60": dist}


def test_enters_today_in_priority_order_with_gross_cap():
    today = [sig("A", dist=-0.1), sig("B", dist=-0.4), sig("C", rule="S10"), sig("D", dist=-0.3)]
    held = {"X": -0.2, "Y": -0.2, "Z": -0.2}           # 60% already short, entered this week
    entries = {s: "2026-12-22" for s in "XYZ"}
    out, notes = plan(today, S, "2026-12-24", held, entries, can_enter=True, exiting_now=False, go_live=GO)
    assert out["B"] == -0.2 and out["D"] == -0.2       # farthest below the 60-day high first
    assert "A" not in out and notes["skipped"] == ["A"]  # only 40% room was left
    assert "C" not in out                                # other rules are not traded
    assert all(out[s] == "keep" for s in "XYZ")


def test_no_entry_after_deadline_at_exit_time_or_before_go_live():
    today = [sig("A")]
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=False, exiting_now=False, go_live=GO)[0] == {}
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=True, exiting_now=True, go_live=GO)[0] == {}
    assert plan(today, S, "2026-12-22", {}, {}, can_enter=True, exiting_now=False, go_live="2026-12-23")[0] == {}


def test_held_short_is_covered_at_the_end_of_its_fifth_session():
    held, entries = {"A": -0.2}, {"A": "2026-12-21"}
    assert plan(None, S, "2026-12-24", held, entries, True, exiting_now=True, go_live=GO)[0]["A"] == "keep"   # 4th session
    assert plan(None, S, "2026-12-28", held, entries, True, exiting_now=False, go_live=GO)[0]["A"] == "keep"  # 5th, before exit
    assert plan(None, S, "2026-12-28", held, entries, True, exiting_now=True, go_live=GO)[0]["A"] == 0.0      # 5th, exit window
    assert plan(None, S, "2026-12-29", held, entries, True, exiting_now=False, go_live=GO)[0]["A"] == 0.0     # missed exit -> cover


def test_longs_old_and_unknown_shorts_are_closed():
    out, notes = plan([sig("A")], S, "2026-12-22", {"OLD": 0.3, "OLDS": -0.1, "UNK": -0.1},
                      {"OLDS": "2026-12-18"}, True, False, go_live=GO)
    assert out["OLD"] == 0.0 and out["OLDS"] == 0.0 and out["UNK"] == 0.0
    assert sorted(notes["closed_unmatched"]) == ["OLD", "OLDS", "UNK"]
    assert out["A"] == -0.2


def test_missing_signals_open_nothing():
    out, _ = plan(None, S, "2026-12-22", {}, {}, True, False, go_live=GO)
    assert out == {}


def test_trading_sessions_skip_weekends_and_holidays():
    s = trading_sessions(date(2026, 12, 28), back=3)
    assert s[-1] == "2026-12-28" and "2026-12-25" not in s and "2026-12-26" not in s


def test_runner_entry_dates_come_from_latest_filled_sell():
    from types import SimpleNamespace
    import pandas as pd
    from app.broker.live_runner import LiveTradingRunner as R

    orders = [SimpleNamespace(symbol="A", side="OrderSide.SELL", filled_at=pd.Timestamp("2026-12-21 14:31", tz="UTC")),
              SimpleNamespace(symbol="A", side="OrderSide.BUY", filled_at=pd.Timestamp("2026-12-28 20:50", tz="UTC")),
              SimpleNamespace(symbol="A", side="OrderSide.SELL", filled_at=pd.Timestamp("2026-12-29 14:32", tz="UTC")),
              SimpleNamespace(symbol="B", side="OrderSide.SELL", filled_at=None)]
    seen = []
    client = SimpleNamespace(get_orders=lambda filter: seen.append(filter) or orders)
    fake = SimpleNamespace(adapter=SimpleNamespace(client=client), _order_field=R._order_field, _enum_text=R._enum_text)
    now = pd.Timestamp("2026-12-29 15:00", tz="UTC")
    out = R._s610_entry_dates(fake, now, {"A": -10, "B": -5, "L": 3})
    assert out == {"A": "2026-12-29"}
    assert seen[0].symbols == ["A", "B"]
    R._s610_entry_dates(fake, now, {"A": -10, "B": -5, "L": 3})
    assert len(seen) == 1                                # cached while the positions do not change


def test_live_engine_waits_for_0926_and_throttles_retries(tmp_path, monkeypatch):
    from datetime import datetime
    from app.broker import s610_live
    from app.research import s610_shadow as sh

    eng = s610_live.S610Live("k", "s", cache_dir=tmp_path)
    calls = []
    monkeypatch.setattr(eng, "_sessions", lambda today: calls.append(today) or (_ for _ in ()).throw(RuntimeError("down")))
    assert eng.signals(datetime(2026, 12, 21, 9, 20, tzinfo=sh.NY)) is None and calls == []   # before the news cut
    try:
        eng.signals(datetime(2026, 12, 21, 9, 27, tzinfo=sh.NY))
    except RuntimeError:
        pass
    assert eng.signals(datetime(2026, 12, 21, 9, 27, 5, tzinfo=sh.NY)) is None and len(calls) == 1   # no retry for 60 s
