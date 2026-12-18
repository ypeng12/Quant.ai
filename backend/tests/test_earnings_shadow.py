from datetime import datetime

import numpy as np
import pandas as pd

from app.research import earnings_shadow as es

FEED = """<feed><entry>
<title>8-K - Micron Technology Inc (0000723125) (Filer)</title>
<summary type="html"> &lt;br&gt;Item 2.02: Results of Operations and Financial Condition</summary>
<updated>2026-12-17T16:05:00-05:00</updated></entry><entry>
<title>8-K - Other Co (0000000001) (Filer)</title>
<summary type="html"> &lt;br&gt;Item 5.02: Departure of Directors</summary>
<updated>2026-12-17T16:06:00-05:00</updated></entry></feed>"""


def test_parse_feed_keeps_only_earnings_releases():
    e = es.parse_feed(FEED)
    assert [x["cik"] for x in e] == [723125]


def test_reaction_day_after_close_and_premarket():
    s = pd.bdate_range("2026-12-14", "2026-12-24")
    assert es.reaction_day(datetime.fromisoformat("2026-12-17T16:05:00-05:00"), s) == pd.Timestamp("2026-12-18")
    assert es.reaction_day(datetime.fromisoformat("2026-12-18T07:00:00-05:00"), s) == pd.Timestamp("2026-12-18")
    assert es.reaction_day(datetime.fromisoformat("2026-12-18T11:00:00-05:00"), s) == pd.Timestamp("2026-12-21")


def _market(n=140, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2026-05-01", periods=n)
    common = rng.normal(0, .02, n)
    cols = {"SPY": 100 * np.cumprod(1 + rng.normal(0, .005, n))}
    for k, s in enumerate(["REP", "PEER", "OTHER"]):
        own = common if s != "OTHER" else rng.normal(0, .02, n)
        cols[s] = 100 * np.cumprod(1 + own + rng.normal(0, .003, n))
    C = pd.DataFrame(cols, index=idx)
    return C, C.shift(1).fillna(C.iloc[0]).copy()


def test_rule_b_fires_only_for_hot_peer_that_gaps_down():
    C, O = _market()
    today = C.index[-1]
    i = len(C) - 1
    C.loc[C.index[i - 5]:C.index[i - 1], "PEER"] *= np.linspace(1.03, 1.15, 5)   # ran ~15% into the report
    O.loc[today, "PEER"] = C["PEER"].iloc[i - 1] * .93                          # gaps down 7%
    O.loc[today, "SPY"] = C["SPY"].iloc[i - 1]
    sig = es.rule_b(C, O, ["REP"], today)
    assert [s["symbol"] for s in sig] == ["PEER"] and sig[0]["side"] == "short"
    O.loc[today, "PEER"] = C["PEER"].iloc[i - 1] * 1.01                          # no gap down -> no trade
    assert es.rule_b(C, O, ["REP"], today) == []


def test_score_short_vs_spy_after_five_sessions(tmp_path):
    idx = pd.bdate_range("2026-12-14", periods=8)
    C = pd.DataFrame({"X": [100, 100, 90, 90, 90, 80, 80, 80], "SPY": [100] * 8}, index=idx, dtype=float)
    sig = {"symbol": "X", "entry": "open", "entry_date": str(idx[1].date()), "entry_px": 100.0, "spy_entry_px": 100.0,
           "hold_sessions": 5}
    res = es.score(sig, C)
    assert res["exit_date"] == str(idx[5].date()) and abs(res["short_vs_spy"] - .20) < 1e-9


def test_ledger_hash_chain(tmp_path):
    led = es.Ledger(tmp_path / "l.jsonl")
    led.append({"kind": "signal", "id": "a"})
    led.append({"kind": "outcome", "id": "a"})
    assert es.Ledger(tmp_path / "l.jsonl").ids("outcome") == {"a"}
    lines = (tmp_path / "l.jsonl").read_text().splitlines()
    (tmp_path / "l.jsonl").write_text(lines[0].replace('"a"', '"b"') + "\n" + lines[1] + "\n")
    try:
        es.Ledger(tmp_path / "l.jsonl")
        assert False
    except ValueError:
        pass
