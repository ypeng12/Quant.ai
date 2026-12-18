import numpy as np
import pandas as pd

from app.research import s610_shadow as sh


def _setup():
    idx = pd.bdate_range("2026-11-02", periods=30)
    syms = ["HYPE", "CALM", "EARN", "SMALL", "SPY"]
    C = pd.DataFrame(100.0, index=idx, columns=syms)
    today = idx[-1]
    for s in ("HYPE", "EARN", "SMALL"):
        C.loc[idx[-4]:idx[-2], s] = [104, 108, 115]          # +15% over the 3 sessions before today
    pg = pd.DataFrame(np.nan, index=idx, columns=syms[:-1])
    pg.loc[idx[-8]:, ["HYPE", "EARN", "SMALL"]] = 0.02          # hyped for a week, news again today
    pg.loc[idx[-8]:, "CALM"] = -0.02
    dv = pd.Series({"HYPE": 1e9, "CALM": 1e9, "EARN": 1e9, "SMALL": 1e7, "SPY": 1e10})
    return pg, C.iloc[:-1], dv, today


def test_decide_shorts_hyped_runup_without_earnings_only():
    pg, C, dv, today = _setup()
    sig = sh.decide(pg, C, dv, {"EARN"}, today)
    assert {(s["rule"], s["symbol"]) for s in sig} == {("S10", "HYPE"), ("S5", "HYPE")}


def test_decide_needs_news_today():
    pg, C, dv, today = _setup()
    pg.loc[today, "HYPE"] = np.nan
    assert sh.decide(pg, C, dv, set(), today) == [] or all(s["symbol"] != "HYPE" for s in sh.decide(pg, C, dv, set(), today))


def test_score_short_after_five_sessions():
    idx = pd.bdate_range("2026-12-01", periods=7)
    O = pd.DataFrame({"X": [100.0] * 7, "SPY": [100.0] * 7}, index=idx)
    C = pd.DataFrame({"X": [100, 99, 98, 95, 92, 90, 90.0], "SPY": [100.0] * 7}, index=idx)
    r = sh.score({"symbol": "X", "entry_date": str(idx[1].date()), "hold_sessions": 5}, O, C)
    assert r["exit_date"] == str(idx[5].date()) and abs(r["short_ret"] - .10) < 1e-9


def test_ledger_chain(tmp_path):
    led = sh.Ledger(tmp_path / "l.jsonl")
    led.append({"kind": "signal", "id": "a"})
    assert sh.Ledger(tmp_path / "l.jsonl").ids("signal") == {"a"}


def test_variant_keeps_only_s10_far_below_high():
    from app.research.s610_shadow import variant_signals
    idx = pd.bdate_range("2026-09-01", periods=70)
    up = pd.Series(np.linspace(100, 130, 70), index=idx)              # breaking out: at its high
    fade = pd.Series(np.r_[np.full(30, 200.0), np.linspace(120, 140, 40)], index=idx)   # bounced, far below old high
    close = pd.DataFrame({"UP": up, "FADE": fade})
    high = close * 1.01
    today = idx[-1] + pd.offsets.BDay(1)
    sigs = [{"rule": "S10", "symbol": "UP"}, {"rule": "S10", "symbol": "FADE"}, {"rule": "S5", "symbol": "FADE"}]
    out = variant_signals(sigs, high, close, today)
    assert [(o["rule"], o["symbol"]) for o in out] == [("S10R", "FADE")]
    assert sigs[0]["dist_hi60"] > -0.07 and sigs[1]["dist_hi60"] < -0.07
