"""Daily rules on system-picked well-known stocks (strategy daily_rules_v1).

Research: research/stock_dossier/lab_2026.py, lab_horizon.py, discovery.py (REPORT.md, 2026-12-11).

Each month, at its first session, pick the PICKS stocks of UNIVERSE (98 names) on which the rule has the best Sharpe over
the previous 126 sessions (20-day dollar volume >= $500M). Every session, using daily bars through the
previous close and the VIX close before that session, give each pick a direction:
  fear (VIX >= 20 and above its value 5 sessions earlier)  -> opposite of the previous session's move
  trending (20-day efficiency ratio >= 0.3)               -> direction of the 20-day move
  choppy                                                  -> fade a close outside the 2-sigma 20-day band, else flat
Each pick gets GROSS / PICKS of equity; positions are set right after the open and held overnight until the
next session's decision changes them (2026 walk-forward: Sharpe 2.72 for the picker, 2.08 for the rule across
90 names 2024-07..2026-12).
"""
import io
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests

from app.broker.gap_continuation import AlpacaData, NY

# 2025 H2's most traded US stocks (no ETFs, price >= $20, so no penny stocks); established popular names
# such as MSTR, CRCL or SOFI are in. PLTR stays out by the owner's decision; BMNR (a crypto-treasury shell) is out.
UNIVERSE = (
    "TSLA NVDA AAPL MSFT AMZN META AMD GOOGL AVGO ORCL HOOD MU UNH TSM COIN CRWV LLY INTC APP JPM COST V CRM "
    "BAC XOM GEV WMT UBER BA MA JNJ AMAT GS MRVL ADBE SMCI LRCX CAT CRWD GE CSCO NOW HD C WFC QCOM TXN CVX PG "
    "BKNG INTU IBM PANW SPOT PEP CVNA ABBV TMO MRK ANET RDDT KO ACN PFE KLAC VRT TMUS ISRG MCD DIS APH SNOW T "
    "PM NKE MELI ALAB RBLX DASH SNPS VST BSX AXP VZ CEG SCHW ADI MS SNDK MSTR CRCL SOFI RKLB HIMS IONQ OKLO QBTS "
    "RGTI").split()
PICKS = 8
GROSS = 1.8  # below the 2x overnight margin limit, leaving room for overnight moves
LOOKBACK = 126
MIN_ADV = 5e8
COST_BPS = 3.0
VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"


def rule_signal(close: pd.Series, vix: pd.Series) -> pd.Series:
    """Direction per session from closes through that session (and the VIX close of that session)."""
    c = close
    r = c.pct_change()
    ma, sd = c.rolling(20).mean(), c.rolling(20).std()
    er = (c - c.shift(20)).abs() / c.diff().abs().rolling(20).sum()
    v = vix.reindex(c.index).ffill()
    fear = (v >= 20) & (v > v.shift(5))
    band = np.where(c < ma - 2 * sd, 1, np.where(c > ma + 2 * sd, -1, 0))
    sig = np.where(fear, -np.sign(r), np.where(er >= 0.3, np.sign(c / c.shift(20) - 1), band))
    return pd.Series(sig, index=c.index).fillna(0)


def rule_returns(bars: pd.DataFrame, vix: pd.Series) -> pd.DataFrame:
    """Per stock and session t: the rule's open(t) -> open(t+1) return, decided at close t-1, net of costs."""
    out = {}
    for s, x in bars.groupby("symbol"):
        x = x.sort_values("date").set_index("date")
        w = rule_signal(x.close, vix).shift(1).fillna(0)
        out[s] = w * (x.open.shift(-1) / x.open - 1) - w.diff().abs().fillna(0) * COST_BPS / 1e4
    return pd.DataFrame(out).sort_index()


def pick(bars: pd.DataFrame, vix: pd.Series, before: str, k: int = PICKS) -> list:
    """Top-k names by the rule's Sharpe over the LOOKBACK sessions before `before` (ISO date)."""
    R = rule_returns(bars, vix)
    past = R[R.index < before].iloc[-LOOKBACK:]
    dv = (bars.close * bars.volume).groupby([bars.date, bars.symbol]).sum().unstack().sort_index()
    adv = dv[dv.index < before].iloc[-20:].mean().reindex(past.columns)
    ok = (past.notna().sum() >= LOOKBACK - 26) & (adv >= MIN_ADV)
    sh = (past.mean() / past.std())[ok].dropna()
    return list(sh.nlargest(k).index)


def targets(bars: pd.DataFrame, vix: pd.Series, picks: list, prev_day: str) -> dict:
    """Target weights for the session after `prev_day`, using closes through `prev_day` only."""
    w = {}
    for s in picks:
        x = bars[(bars.symbol == s) & (bars.date <= prev_day)].sort_values("date").set_index("date")
        if len(x) < 25 or x.index[-1] != prev_day:
            continue  # no completed bar for the decision day: stay out
        sig = float(rule_signal(x.close, vix).iloc[-1])
        if sig:
            w[s] = sig * GROSS / len(picks)
    return w


class DailyRulesStrategy:
    name = "daily_rules_v1"
    gross_limit = GROSS
    symbol_limit = GROSS / PICKS
    cost_bps = COST_BPS

    def __init__(self, key, secret):
        self.data = AlpacaData(key, secret)
        self.status = {"state": "waiting"}
        self._month = None
        self.picks = []
        self._session = None
        self.current = {}

    # data -------------------------------------------------------------------------------------
    def daily_bars(self, symbols, end: date) -> pd.DataFrame:
        rows = []
        start = (end - timedelta(days=LOOKBACK * 2)).isoformat()
        for i in range(0, len(symbols), 100):
            for page in self.data.paged("/v2/stocks/bars", {"symbols": ",".join(symbols[i:i + 100]), "timeframe": "1Day",
                                                            "start": start, "end": end.isoformat(), "adjustment": "all",
                                                            "feed": "sip", "limit": 10000}, "bars"):
                for s, bs in page.items():
                    rows += [(s, b["t"][:10], b["o"], b["c"], b["v"]) for b in bs]
        return pd.DataFrame(rows, columns=["symbol", "date", "open", "close", "volume"])

    def vix(self) -> pd.Series:
        r = requests.get(VIX_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        v = pd.read_csv(io.StringIO(r.text))
        v.columns = [c.lower() for c in v.columns]
        return pd.Series(v.close.values, index=pd.to_datetime(v.date).dt.strftime("%Y-%m-%d")).sort_index()

    def previous_session(self, now: pd.Timestamp) -> date:
        day = now.tz_convert(NY).date()
        pages = self.data.paged("/v2/stocks/bars", {"symbols": "SPY", "timeframe": "1Day", "feed": "sip",
                                                    "start": (day - timedelta(days=10)).isoformat(),
                                                    "end": (day - timedelta(days=1)).isoformat()}, "bars")
        return date.fromisoformat(sorted(b["t"][:10] for p in pages for b in p.get("SPY", []))[-1])

    def latest_prices(self, symbols) -> dict:
        out = {}
        for i in range(0, len(symbols), 100):
            if symbols[i:i + 100]:
                d = self.data.get("/v2/stocks/trades/latest", {"symbols": ",".join(symbols[i:i + 100]), "feed": "iex"})
                out.update({s: float(t["p"]) for s, t in (d.get("trades") or {}).items()})
        return out

    # decision ---------------------------------------------------------------------------------
    def weights(self, now: pd.Timestamp) -> dict:
        """Target weights for today's session; computed once per session, then held."""
        day = now.tz_convert(NY).date()
        if self._session == day:
            return self.current
        prev = self.previous_session(now)
        vix = self.vix()
        if vix.index[-1] < prev.isoformat():
            raise ValueError(f"VIX close for {prev} not published yet")
        month = day.strftime("%Y-%m")
        names = UNIVERSE if self._month != month else self.picks
        bars = self.daily_bars(list(names), prev)
        if self._month != month:
            self.picks = pick(bars, vix, before=f"{month}-01")
            self._month = month
        w = targets(bars, vix, self.picks, prev.isoformat())
        self.current, self._session = w, day
        self.status = {"state": "holding" if w else "flat", "session": day.isoformat(), "decided_on": prev.isoformat(),
                       "picks": list(self.picks), "picked_for": month, "target_weights": dict(w),
                       "vix_prev_close": round(float(vix.loc[:prev.isoformat()].iloc[-1]), 2)}
        return w


def integer_shares(weights: dict, prices: dict, equity: float, cap: float) -> dict:
    return {s: int(math.copysign(math.floor(min(abs(w), cap) * equity / prices[s]), w)) for s, w in weights.items()
            if prices.get(s)}
