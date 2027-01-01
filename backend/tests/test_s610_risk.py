import json

import numpy as np
import pandas as pd
import pytest

from app.broker import s610_strategy
from app.research import s610_risk as rk
from app.research import s610_shadow as sh


def frames(paths, start="2026-12-01"):
    """paths: {symbol: [(open, high, close), ...]}"""
    idx = pd.bdate_range(start, periods=len(next(iter(paths.values()))))
    return tuple(pd.DataFrame({s: [float(x[k]) for x in v] for s, v in paths.items()}, index=idx) for k in range(3))


def plan(sym, day, w=0.2, dist=-0.2, etb=True):
    return {"symbol": sym, "entry_date": str(day.date()), "dist_hi60": dist, "easy_to_borrow": etb, "sizes": dict.fromkeys(rk.VARIANTS["books"], w)}


def random_market(seed=1, n=120, names=12):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2026-06-01", periods=n)
    cols = [f"S{i}" for i in range(names)] + ["SPY"]
    C = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, .05, (n, len(cols))), 0)), index=idx, columns=cols)
    O = (C.shift(1) * np.exp(rng.normal(0, .02, C.shape))).fillna(100.0)
    H = pd.DataFrame(np.maximum(O, C) * (1 + abs(rng.normal(0, .02, C.shape))), index=idx, columns=cols)
    plans = [plan(f"S{rng.integers(names)}", d, dist=-float(rng.uniform(.07, .5))) for d in idx[:-6] for _ in range(rng.integers(0, 3))]
    return O, H, C, list({(p["symbol"], p["entry_date"]): p for p in plans}.values())


def test_base_is_what_paper_trades():
    b = rk.VARIANTS
    assert (b["books"]["BASE"], b["gross"], b["hold"], b["min_trade"], b["base_rule"]) == \
        ({"cap": s610_strategy.PER_TRADE}, s610_strategy.GROSS, s610_strategy.HOLD, s610_strategy.MIN_TRADE, s610_strategy.RULE)
    assert rk.VARIANTS_HASH == "09f15a935eb5ce96"                     # frozen: a changed value needs a new version
    assert sh.RULES_HASH == "d80946197e436776" and sh.VARIANTS_HASH == "64ace976f94bbf71"


def test_trade_without_stop_equals_the_frozen_score():
    O, H, C, plans = random_market()
    for p in plans:
        got = rk.trade_path(O, H, C, p["symbol"], C.index.get_loc(pd.Timestamp(p["entry_date"])), 5, None, .005)
        want = sh.score({**p, "hold_sessions": 5}, O, C)
        assert round(got["ret"], 5) == want["short_ret"] and str(C.index[got["exit_i"]].date()) == want["exit_date"]


def test_stop_fills_at_its_level_or_at_a_gap_open():
    O, H, C = frames({"X": [(100, 105, 104), (106, 121, 110), (90, 91, 90), (90, 91, 90), (90, 91, 90)]})
    p = rk.trade_path(O, H, C, "X", 0, 5, .20, .005)
    assert p["reason"] == "stop" and p["exit_i"] == 1 and p["ret"] == pytest.approx(1 - 1.2 * 1.005)
    O, H, C = frames({"X": [(100, 105, 104), (150, 155, 140), (90, 91, 90), (90, 91, 90), (90, 91, 90)]})
    p = rk.trade_path(O, H, C, "X", 0, 5, .20, .005)     # a stop does not protect from an overnight jump
    assert p["reason"] == "stop_gap" and p["ret"] == pytest.approx(1 - 1.5 * 1.005)
    O, H, C = frames({"X": [(100, 116, 104)] + [(90, 91, 90)] * 4})
    assert rk.trade_path(O, H, C, "X", 0, 5, .15, .005)["exit_i"] == 0         # active from the entry on
    O, H, C = frames({"X": [(100, 101, 100)] * 3})
    assert rk.trade_path(O, H, C, "X", 0, 5, .15, .005)["exit_i"] is None


def test_account_arithmetic_of_one_trade():
    O, H, C = frames({"X": [(100, 101, 100), (100, 101, 95), (95, 96, 92), (92, 93, 90), (90, 91, 90)], "SPY": [(1, 1, 1)] * 5})
    r = rk.simulate([plan("X", C.index[0])], "BASE", O, H, C)
    assert r["curve"] == pytest.approx([1, 1.01, 1.016, 1.02, 1 + .2 * (.10 - .001)])
    days = (C.index[4] - C.index[0]).days
    fee = rk.simulate([plan("X", C.index[0])], "BASE", O, H, C, borrow_fee=.5)
    assert r["curve"][-1] - fee["curve"][-1] == pytest.approx(.2 * .5 * days / 365)


def test_hedge_earns_the_market_move_on_its_share_of_the_short():
    O, H, C = frames({"X": [(100, 101, 100)] * 5, "SPY": [(50, 51, 50), (50, 51, 50), (50, 51, 50), (50, 51, 50), (50, 56, 55)]})
    r = rk.simulate([plan("X", C.index[0], w=.1)], "HEDGE", O, H, C)
    assert r["curve"][-1] == pytest.approx(1 + .1 * (.7 * (.10 - rk.HEDGE_COST) - rk.COST))


def test_gross_cap_priority_borrow_and_held_names():
    flat = [(100, 101, 100)] * 8
    O, H, C = frames({s: flat for s in ("SPY", *"ABCDEFG")})
    d = C.index
    day = [plan(s, d[0], dist=-.1 * k) for k, s in enumerate("ABCDEF", 1)] + [plan("G", d[0], dist=-.9, etb=False)]
    r = rk.simulate(day + [plan("F", d[1])], "BASE", O, H, C)
    assert sorted(t["symbol"] for t in r["trade_list"]) == list("BCDEF")       # A is the closest to its high: no room
    assert r["skipped"] == {"room": 1, "held": 1, "borrow": 1, "no_price": 0}


def test_every_book_keeps_the_gross_cap_and_its_final_equity_is_the_sum_of_its_trades():
    O, H, C, plans = random_market(seed=3)
    for book in rk.VARIANTS["books"]:
        r = rk.simulate(plans, book, O, H, C)
        assert r["open"] == 0 and r["curve"][-1] == pytest.approx(1 + sum(t["pnl"] for t in r["trade_list"]))
        for day in C.index:                                # entry weights opened on one day never exceed the cap
            assert sum(t["w"] for t in r["trade_list"] if t["entry_date"] == str(day.date())) <= 1.0001
    assert rk.simulate(plans, "STOP15", O, H, C)["stops"] > 0 and rk.simulate(plans, "BASE", O, H, C)["stops"] == 0


def test_the_past_of_a_book_does_not_depend_on_later_prices():
    O, H, C, plans = random_market(seed=5)
    k = 60
    O2, H2, C2 = (x.copy() for x in (O, H, C))
    for x in (O2, H2, C2):
        x.iloc[k:] *= 3
    for book in rk.VARIANTS["books"]:
        a, b = (rk.simulate(plans, book, *f)["curve"] for f in ((O, H, C), (O2, H2, C2)))
        n = k - C.index.get_loc(min(pd.Timestamp(p["entry_date"]) for p in plans))
        assert a[:n] == pytest.approx(b[:n]) and a[n:] != pytest.approx(b[n:])


def test_sizes():
    s = rk.sizes(0.03, False)
    assert s["VOL"] == .2 and s["SPYCUT"] == .2 and s["COMBO"] == .15
    s = rk.sizes(0.08, True)
    assert s["VOL"] == pytest.approx(.02 / (.08 * 5 ** .5), abs=1e-4) and s["SPYCUT"] == .1 and s["COMBO"] == pytest.approx(s["VOL"] / 2, abs=1e-4)
    assert rk.sizes(None, None)["VOL"] == .1 and rk.sizes(None, None)["SPYCUT"] == .1      # unknown -> smaller
    assert s["BASE"] == .2 and s["CAP10"] == .1


def test_inputs_use_only_closes_before_today():
    O, H, C, _ = random_market()
    t = C.index[80]
    C2 = C.copy()
    C2.iloc[80:] *= 5
    assert rk.spy_strong(C, t) == rk.spy_strong(C2, t) and rk.daily_vol(C, t, "S1") == rk.daily_vol(C2, t, "S1")
    assert rk.spy_strong(C, C.index[10]) is None and rk.daily_vol(C, C.index[10], "S1") is None


class FakeApi:
    def __init__(self, O, H, C):
        self.O, self.H, self.C, self.assets = O, H, C, []

    def asset(self, s):
        self.assets.append(s)
        if s == "S2":
            raise RuntimeError("down")
        return {"shortable": True, "borrow_status": "hard_to_borrow" if s == "S3" else "easy_to_borrow"}

    def bars(self, symbols, start):
        rows = [(s, str(d.date()), self.O.at[d, s], self.H.at[d, s], self.C.at[d, s]) for s in symbols for d in self.C.index if d >= pd.Timestamp(start)]
        return pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "close"])


def test_daily_record_morning_then_afternoon(tmp_path):
    O, H, C, _ = random_market()
    day = C.index[90]
    sig = [{"rule": r, "symbol": s, "entry_date": str(day.date()), "dist_hi60": -.2} for r, s in (("S10R", "S1"), ("S10R", "S2"), ("S10R", "S3"), ("S10", "S4"))]
    api = FakeApi(O, H, C)
    at = lambda i, t: pd.Timestamp(f"{C.index[i].date()} {t}", tz="America/New_York")
    out = sh_update(tmp_path, api, at(90, "09:27"), sig, C)
    assert out["plans"] == 3 and out["scored"] == 0 and out["late_plans"] == 0 and out["borrow_unknown"] == 1
    sh_update(tmp_path, api, at(90, "16:40"), sig, C)           # same signals again: nothing new, no second lookup
    assert api.assets == ["S1", "S2", "S3"]
    assert sh_update(tmp_path, api, at(94, "15:00"), [], C)["scored"] == 0         # the 5th session is not final yet
    out = sh_update(tmp_path, api, at(94, "16:40"), [], C)
    assert out["scored"] == 3 and out["books"]["BASE"]["trades"] == 2 and out["books"]["BASE"]["skipped"]["borrow"] == 1
    led = sh.Ledger(tmp_path / "risk_ledger.jsonl")             # the hash chain holds
    rec = next(r for r in led.records if r["kind"] == "risk_outcome" and r["id"].startswith("S1|"))
    assert set(rec["exits"]) == {"none", "stop15", "stop20"}
    json.dumps(out)


def sh_update(home, api, now, sig, C):
    return rk.update(home, api, sh.Ledger, now, sig, C)


def test_a_failure_here_never_reaches_the_frozen_record(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "HOME", tmp_path)
    monkeypatch.setattr(rk, "update", lambda *a: (_ for _ in ()).throw(ValueError("bad")))
    assert sh._risk_update(None, None, [], None) == {"error": "ValueError: bad"}
    assert list(tmp_path.iterdir()) == []
