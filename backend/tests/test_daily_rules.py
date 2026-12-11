import numpy as np
import pandas as pd

from app.broker import daily_rules as dr


def _bars(symbol, closes, start="2026-01-01"):
    days = pd.bdate_range(start, periods=len(closes)).strftime("%Y-%m-%d")
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"symbol": symbol, "date": days, "open": c.shift(1).fillna(c.iloc[0]).values,
                         "close": c.values, "volume": 1e7})


def _vix(days, level):
    return pd.Series(level, index=days, dtype=float)


def test_rule_follows_a_clean_trend_and_fades_in_fear():
    up = _bars("UP", np.linspace(100, 160, 60))
    days = up.date
    calm = dr.rule_signal(up.set_index("date").close, _vix(days, 15.0))
    assert calm.iloc[-1] == 1  # trending up (efficiency ratio 1) -> long
    rising = pd.Series(np.linspace(20, 40, len(days)), index=days)
    fear = dr.rule_signal(up.set_index("date").close, rising)
    assert fear.iloc[-1] == -1  # fear: fade the last up day


def test_choppy_stock_fades_a_band_break_and_is_flat_inside():
    rng = np.random.default_rng(1)
    chop = 100 + rng.normal(0, 1.0, 59)  # noise around a flat level: low efficiency ratio
    x = _bars("CH", list(chop) + [104.5])
    sig = dr.rule_signal(x.set_index("date").close, _vix(x.date, 15.0))
    assert sig.iloc[-1] == -1  # close far above the 2-sigma band -> short
    assert sig.iloc[-2] == 0


def test_targets_use_only_closes_through_the_decision_day():
    x = _bars("UP", np.linspace(100, 160, 60))
    prev = x.date.iloc[49]
    vix = _vix(x.date, 15.0)
    base = dr.targets(x, vix, ["UP"], prev)
    later = x.copy()
    later.loc[later.date > prev, "close"] = 1.0  # a crash after the decision day must not matter
    assert dr.targets(later, vix, ["UP"], prev) == base == {"UP": dr.GROSS}
    assert dr.targets(x, vix, ["UP"], "2027-01-01") == {}  # no bar for the decision day -> stay out


def test_monthly_pick_ignores_data_after_the_month_start():
    rng = np.random.default_rng(2)
    frames = [_bars(s, 100 * np.exp(np.cumsum(rng.normal(0.002 * (i - 3), 0.02, 200)))) for i, s in enumerate("ABCDEFG")]
    bars = pd.concat(frames, ignore_index=True)
    vix = _vix(sorted(bars.date.unique()), 15.0)
    before = sorted(bars.date.unique())[170]
    picks = dr.pick(bars, vix, before, k=3)
    future = bars.copy()
    future.loc[future.date >= before, "close"] *= rng.uniform(0.5, 1.5, (future.date >= before).sum())
    assert dr.pick(future, vix, before, k=3) == picks and len(picks) == 3
