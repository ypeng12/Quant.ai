"""Gap-down continuation on news-driven in-play stocks (strategy gap_continuation_v1).

Research: research/news_alpha_20261206 (REPORT.md, system.py). Out-of-sample Jul-Dec 2026:
among the ~80 stocks the news model expects to move most, a stock that gapped down and
kept falling in the first five minutes lost a further 22 bp from 10:00 to the close
(t=-3.5, 1,990 cases); with a first-five-minute drop of at least 0.3% it lost ~30 bp.

Live universe: the app watchlist (SNDK, TSLA, NVDA). The news in-play list below is kept for
a later, quality-filtered extension.

Daily schedule (exchange time):
  >= 09:26  build the in-play list: overnight news (prev 16:00 -> 09:25) + daily bars,
            price features + MiniLM news embedding -> ridge score (backend/models/inplay_v1.json).
  >= 09:51  read the completed 09:30 five-minute bar (SIP, after the free-plan 15-minute delay) for the in-play names; candidates gapped
            down (open < previous close) and closed that bar >= 0.3% below the open.
  >= 10:00  short the candidates with 20-day dollar volume >= $1B (large, well-known names),
            equal weight, total gross GROSS_X x equity, at most PER_NAME_MAX per name.
  close-5m  the runner's existing session-close flatten covers everything.
News selects which stocks are watched; the price action decides the trade.
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
DATA_URL = "https://data.alpaca.markets"
MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "inplay_v1.json"
TOP_N = 80
FIRST5_MAX = -0.003
GROSS_X = float(os.environ.get("GAP_GROSS_X", "1.0"))
PER_NAME_MAX = 0.35
# Trade only large, well-known names: 20-day average dollar volume >= $1B (e.g. NVDA, TSLA, AMZN, META,
# GS, BA). Jul-Dec 2026: +46 bp per trade (t=2.3), ~2.5 names on signal days, +$83/day on $45k.
MIN_TRADE_ADV = 1e9
MAX_NAMES = 25
# SIP bars are available to non-subscribers after a 15-minute delay, so the 09:30 bar is read at 09:51.
ENTRY_AT, LIST_AT, SIGNAL_AT = dtime(10, 0), dtime(9, 26), dtime(9, 51)
# New shorts open only between ENTRY_AT and ENTRY_DEADLINE. After a mid-day restart the signal is
# hours old and the edge (measured 10:00 -> close) is gone, so a late start keeps what is already
# held and opens nothing new. (Live 2026-12-08: a 13:41 restart shorted TSLA 3.5 hours late.)
ENTRY_DEADLINE = dtime(10, 15)
RETRY_SECONDS = 60


class AlpacaData:
    def __init__(self, key: str, secret: str):
        self.h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def get(self, path, params):
        for attempt in range(5):
            try:
                r = requests.get(DATA_URL + path, headers=self.h, params=params, timeout=(10, 30))
            except requests.RequestException:
                continue
            if r.status_code == 429 or r.status_code >= 500:
                import time
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Alpaca data unavailable: {path}")

    def paged(self, path, params, key):
        params, out = dict(params), []
        while True:
            d = self.get(path, params)
            out.append(d.get(key) or ({} if key == "bars" else []))
            if not d.get("next_page_token"):
                return out
            params["page_token"] = d["next_page_token"]


def _utc(day: date, t: dtime) -> str:
    return datetime.combine(day, t, NY).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def overnight_news(data: AlpacaData, prev_day: date, day: date) -> pd.DataFrame:
    pages = data.paged("/v1beta1/news", {"start": _utc(prev_day, dtime(16, 0)), "end": _utc(day, dtime(9, 25)),
                                         "limit": 50, "sort": "asc", "include_content": "false"}, "news")
    rows = [{"id": n["id"], "created_at": n["created_at"], "headline": n.get("headline") or "",
             "summary": n.get("summary") or "", "symbols": n.get("symbols") or [], "source": n.get("source") or ""}
            for p in pages for n in p]
    return pd.DataFrame(rows)


def daily_bars(data: AlpacaData, symbols, start: date, end: date) -> pd.DataFrame:
    rows = []
    for i in range(0, len(symbols), 100):
        for page in data.paged("/v2/stocks/bars", {"symbols": ",".join(symbols[i:i + 100]), "timeframe": "1Day",
                                                   "start": start.isoformat(), "end": end.isoformat(),
                                                   "adjustment": "all", "feed": "sip", "limit": 10000}, "bars"):
            for s, bs in page.items():
                rows += [(s, b["t"][:10], b["c"], b["v"]) for b in bs]
    return pd.DataFrame(rows, columns=["symbol", "date", "close", "volume"])


def news_events(news: pd.DataFrame) -> pd.DataFrame:
    """Same grouping as research build_events.make_events: items tagged with 1-2 symbols."""
    if news.empty:
        return pd.DataFrame(columns=["symbol", "n_items", "n_sources", "text"])
    n = news[news.symbols.map(len).between(1, 2)].explode("symbols").rename(columns={"symbols": "symbol"})
    n = n[n.symbol.str.isalpha() & (n.symbol.str.len() <= 5)]
    n["text"] = (n.headline.str.strip() + ". " + n.summary.str.strip().str[:300]).str.strip(". ")
    n = n.sort_values("created_at").drop_duplicates(["symbol", "headline"])
    return n.groupby("symbol").agg(n_items=("id", "size"), n_sources=("source", "nunique"),
                                   text=("text", lambda t: " | ".join(list(t)[-6:]))).reset_index()


def price_features(bars: pd.DataFrame) -> pd.DataFrame:
    """Features known before the open, from daily bars ending at the previous session."""
    b = bars.sort_values(["symbol", "date"]).copy()
    g = b.groupby("symbol")
    b["ret"] = g.close.pct_change()
    b["dv"] = b.close * b.volume
    last = g.tail(1).set_index("symbol")
    f = pd.DataFrame(index=last.index)
    f["prev_close"] = last.close
    f["ret1"] = last.ret
    f["ret5"] = g.close.apply(lambda c: c.iloc[-1] / c.iloc[-6] - 1 if len(c) > 5 else np.nan)
    f["ret20"] = g.close.apply(lambda c: c.iloc[-1] / c.iloc[-21] - 1 if len(c) > 20 else np.nan)
    # research: vol20 / adv20 use the 20 sessions before the event session (i.e. through prev day)
    f["vol20"] = g.ret.apply(lambda r: r.iloc[-20:].std() if r.notna().sum() >= 15 else np.nan)
    f["adv20"] = g.dv.apply(lambda d: d.iloc[-20:].mean() if len(d) >= 15 else np.nan)
    f["vol_ratio1"] = last.dv / f.adv20
    f["log_adv"] = np.log(f.adv20)
    f["ret1_z"] = f.ret1 / f.vol20
    return f.reset_index()


class InplayModel:
    def __init__(self, path=MODEL_PATH):
        m = json.loads(Path(path).read_text())
        self.features = m["price_features"]
        self.mu, self.sd = np.array(m["scaler_mean"]), np.array(m["scaler_scale"])
        self.coef, self.b = np.array(m["coef"]), float(m["intercept"])
        self.min_price, self.min_adv, self.encoder = m["min_price"], m["min_adv"], m["encoder"]
        self._embedder = None

    def embed(self, texts):
        if self._embedder is None:
            from fastembed import TextEmbedding
            self._embedder = TextEmbedding(self.encoder)
        e = np.array(list(self._embedder.embed(list(texts))), dtype=np.float32)
        return e / np.linalg.norm(e, axis=1, keepdims=True)

    def score(self, ev: pd.DataFrame) -> pd.Series:
        X = np.clip((ev[self.features].fillna(0).values - self.mu) / self.sd, -5, 5)
        return pd.Series(np.hstack([X, self.embed(ev.text)]) @ self.coef + self.b, index=ev.index)


def build_inplay(data: AlpacaData, prev_day: date, day: date, model: InplayModel) -> pd.DataFrame:
    ev = news_events(overnight_news(data, prev_day, day))
    if ev.empty:
        return ev
    syms = sorted(set(ev.symbol) | {"SPY"})
    bars = daily_bars(data, syms, day - timedelta(days=60), prev_day)
    f = price_features(bars)
    spy = f.loc[f.symbol == "SPY", "ret1"]
    ev = ev.merge(f, on="symbol", how="inner")
    ev["spy_ret1"] = float(spy.iloc[0]) if len(spy) else 0.0
    ev = ev[(ev.prev_close >= model.min_price) & (ev.adv20 >= model.min_adv) & ev.vol20.notna() & (ev.symbol != "SPY")]
    ev = ev.reset_index(drop=True)
    ev["score"] = model.score(ev)
    return ev.nlargest(TOP_N, "score").reset_index(drop=True)


def build_watchlist(data: AlpacaData, prev_day: date, day: date, symbols) -> pd.DataFrame:
    """Fixed universe (the app watchlist): pre-open price features for those names only."""
    bars = daily_bars(data, sorted(set(symbols)), day - timedelta(days=60), prev_day)
    f = price_features(bars)
    return f[f.symbol.isin(symbols) & f.adv20.notna()].reset_index(drop=True)


def first_bar(data: AlpacaData, symbols, day: date) -> pd.DataFrame:
    rows = []
    for i in range(0, len(symbols), 100):
        for page in data.paged("/v2/stocks/bars", {"symbols": ",".join(symbols[i:i + 100]), "timeframe": "5Min",
                                                   "start": _utc(day, dtime(9, 30)), "end": _utc(day, dtime(9, 34, 59)),
                                                   "feed": "sip", "limit": 10000}, "bars"):
            for s, bs in page.items():
                if bs:
                    rows.append((s, bs[0]["o"], bs[0]["c"]))
    return pd.DataFrame(rows, columns=["symbol", "open", "close5"])


def candidates(inplay: pd.DataFrame, bar: pd.DataFrame) -> pd.DataFrame:
    d = inplay.merge(bar, on="symbol")
    d["gap"] = d.open / d.prev_close - 1
    d["first5"] = d.close5 / d.open - 1
    c = d[(d.gap < 0) & (d.first5 <= FIRST5_MAX) & (d.adv20 >= MIN_TRADE_ADV)]
    return c.sort_values("first5").head(MAX_NAMES).reset_index(drop=True)


def short_weights(cands: pd.DataFrame, shortable) -> dict:
    names = [s for s in cands.symbol if shortable.get(s)]
    if not names:
        return {}
    w = min(GROSS_X / len(names), PER_NAME_MAX)
    return {s: -w for s in names}


class GapContinuationStrategy:
    """Holds one session's state; the runner calls targets() every cycle."""

    name = "gap_continuation_v1"
    gross_limit = GROSS_X
    symbol_limit = PER_NAME_MAX
    cost_bps = 3.0

    def __init__(self, key, secret):
        self.data = AlpacaData(key, secret)
        self.model = InplayModel() if MODEL_PATH.exists() else None
        self._reset(None)

    def _reset(self, day):
        self.day, self.inplay, self.cands = day, None, None
        self.shortable, self.current, self.retry_at = {}, {}, None
        self.entered = False
        self.status = {"state": "waiting", "session": day.isoformat() if day else None}

    def weights(self, now: pd.Timestamp, prev_day: date, shortable_fn, universe=None, held=()) -> dict:
        """Target weights (negative = short) for this moment; {} before 10:00.

        universe: a fixed list of symbols (the app watchlist). When given, only those names
        are watched and traded; otherwise the news in-play list is used.
        held: symbols the account is already short. Once past ENTRY_DEADLINE without having
        entered this session (a late restart), only those are kept; nothing new is opened."""
        local = now.tz_convert(NY)
        day = local.date()
        if self.day != day:
            self._reset(day)
        t = local.time()
        if self.retry_at and now < self.retry_at:
            return self.current
        try:
            if self.inplay is None and t >= LIST_AT:
                self.inplay = (build_watchlist(self.data, prev_day, day, list(universe)) if universe
                               else build_inplay(self.data, prev_day, day, self.model))
                self.status.update(state="inplay_ready", inplay=self.inplay.symbol.tolist()[:20],
                                   inplay_size=len(self.inplay))
            if self.inplay is not None and self.cands is None and t >= SIGNAL_AT:
                bar = first_bar(self.data, self.inplay.symbol.tolist(), day) if len(self.inplay) else pd.DataFrame(
                    columns=["symbol", "open", "close5"])
                cands = candidates(self.inplay, bar) if len(self.inplay) else bar
                self.shortable = {s: bool(shortable_fn(s)) for s in cands.symbol}
                self.cands = cands
                self.status.update(state="signals_ready",
                                   candidates=cands[["symbol", "gap", "first5"]].round(4).to_dict("records") if len(cands) else [])
        except Exception as exc:  # data outage: keep current targets, retry later
            self.retry_at = now + pd.Timedelta(seconds=RETRY_SECONDS)
            self.status.update(last_error=f"{type(exc).__name__}: {exc}"[:200])
            return self.current
        if self.cands is None or t < ENTRY_AT:
            self.current = {}
            return {}
        if not self.entered and t >= ENTRY_DEADLINE:
            self.current = {s: w for s, w in short_weights(self.cands, self.shortable).items() if s in set(held)}
            self.status.update(state="holding" if self.current else "missed_entry", target_weights=self.current)
            return self.current
        self.current = short_weights(self.cands, self.shortable)
        self.entered = True
        self.status.update(state="holding" if self.current else "no_signal", target_weights=self.current)
        return self.current

    def previous_session(self, now: pd.Timestamp) -> date:
        """Last completed session before today, from SPY daily bars (exchange calendar)."""
        day = now.tz_convert(NY).date()
        if getattr(self, "_prev_cache", (None, None))[0] == day:
            return self._prev_cache[1]
        pages = self.data.paged("/v2/stocks/bars", {"symbols": "SPY", "timeframe": "1Day", "feed": "sip",
                                                    "start": (day - timedelta(days=10)).isoformat(),
                                                    "end": (day - timedelta(days=1)).isoformat()}, "bars")
        days = sorted(b["t"][:10] for p in pages for b in p.get("SPY", []))
        prev = date.fromisoformat(days[-1])
        self._prev_cache = (day, prev)
        return prev

    def latest_prices(self, symbols) -> dict:
        out = {}
        for i in range(0, len(symbols), 100):
            if not symbols[i:i + 100]:
                continue
            d = self.data.get("/v2/stocks/trades/latest", {"symbols": ",".join(symbols[i:i + 100]), "feed": "iex"})
            out.update({s: float(t["p"]) for s, t in (d.get("trades") or {}).items()})
        return out
