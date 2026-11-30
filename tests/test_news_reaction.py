from scripts.research_news_reaction import execute, signals


def example():
    stocks = {"NVDA": {i: (100.0, 102.0, 99.0, 101.0, 12) for i in range(78)}}
    spy_open = {str(i): 100.0 for i in range(78)}
    spy_close = {str(i): 100.5 for i in range(78)}
    return stocks, spy_open, spy_close


def event(slot, side=1):
    return dict(symbol="NVDA", slot=slot, id=str(slot), sign=side)


def test_confirmation_uses_only_completed_bar_and_exits_on_time():
    bars, opens, closes = example()
    news = [event(0), event(1), event(70), event(71)]
    a = signals(news, bars, opens, closes, confirm=False)
    b = signals(news, bars, opens, closes, confirm=True)
    assert [r["entry"] for r in a] == [0, 1, 70, 71]
    assert [(r["entry"], r["exit"]) for r in b] == [(1, 7), (2, 8), (71, 77)]
    # A correction in a later SPY slot cannot change an earlier signal.
    closes["1"] = 120.0
    updated = signals(news, bars, opens, closes, confirm=True)
    assert [r["id"] for r in updated] == ["0", "70"]
    assert updated[0] == b[0]
    longs = execute(b, bars, 50000, 5)
    shorts = execute(b, bars, 50000, 5, reverse=True)
    assert [r["id"] for r in longs] == ["0", "70"]
    assert [(r["id"], r["entry"], r["exit"], r["side"]) for r in longs] == [
        (r["id"], r["entry"], r["exit"], -r["side"]) for r in shorts
    ]
    assert longs[0]["qty"] == 125 and longs[0]["cost"] == 12.5


def test_overlay_checks_previous_close_and_adds_at_most_one():
    bars, opens, closes = example()
    b = signals(
        [event(23), event(24), event(30), event(40)], bars, opens, closes, confirm=True
    )
    marks = [dict(slot=i, gross_exposure=0.5 if i == 24 else 0.0) for i in range(78)]
    trades = execute(b, bars, 50000, 2, base_marks=marks)
    assert [r["entry"] for r in trades] == [31]
