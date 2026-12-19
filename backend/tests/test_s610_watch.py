from datetime import datetime

import numpy as np
import pandas as pd

from app.broker.s610_watch import news_session, target_session, watch_table
from app.research import s610_shadow as shadow

NY = shadow.NY
SESSIONS = pd.DatetimeIndex(["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"])


def test_target_session_moves_on_after_the_news_cut():
    day = lambda *a: target_session(datetime(2026, 12, *a, tzinfo=NY), SESSIONS)
    assert day(18, 9, 24) == (SESSIONS[2], SESSIONS[1])
    assert day(18, 9, 25) == (SESSIONS[3], SESSIONS[2])
    assert day(19, 12, 0) == (SESSIONS[3], SESSIONS[2])        # weekend


def test_only_overnight_news_belongs_to_a_session():
    t = pd.Series(["2026-12-18T13:00:00Z", "2026-12-18T15:00:00Z", "2026-12-18T21:30:00Z"])     # 08:00, 10:00, 16:30 ET
    assert list(news_session(t, SESSIONS[3], SESSIONS[2])) == ["2026-12-18", "", "2026-12-21"]


def test_watch_table_agrees_with_the_trading_rule():
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2026-08-03", periods=90)
    names = [f"S{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(300)]
    close = pd.DataFrame(50 * np.exp(np.cumsum(rng.normal(0, .05, (89, 301)), 0)), index=idx[:-1], columns=names + ["SPY"])
    high = close * 1.02
    pg = pd.DataFrame(np.where(rng.random((90, 300)) < .3, rng.normal(0, .01, (90, 300)), np.nan), index=idx, columns=names)
    dv = pd.Series(rng.uniform(1e8, 1e9, 301), index=close.columns)
    today = idx[-1]
    base = shadow.decide(pg, close, dv, set(), today)
    expected = {x["symbol"] for x in shadow.variant_signals(base, high, close, today)}
    table = watch_table(pg, close, high, dv, today)
    assert expected and {x["symbol"] for x in table if x["sentiment_ok"] and x["room_ok"] and x["news_ok"]} == expected
    assert len(table) > len(expected)
