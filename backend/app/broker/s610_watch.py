"""News now, and the stocks that could trade next.

A read-only view for the website. It never creates signals or orders: those come only from S610Live.signals().

- News: company stories from Alpaca since the previous session's close, refreshed at most once a minute, each scored
  by the same model as the strategy.
- Earnings: 8-K item 2.02 filings from the SEC feed, with the move on the day the market reacted.
- Candidates: liquid stocks that already beat SPY by 10% in three sessions, with the state of every other rule for
  the next open. `watch_table` uses the same definitions as s610_shadow.decide (a test keeps them equal).
"""
from __future__ import annotations

import html
import re
import threading
import time
import traceback
from datetime import datetime, time as dtime, timezone

import numpy as np
import pandas as pd

from app.broker.s610_live import BAR_LOOKBACK, _make_events, earnings_hits
from app.research import s610_shadow as shadow

REFRESH_SECONDS = 60
EARNINGS_SECONDS = 600
MAX_NEWS = 40
COLUMNS = ["id", "created_at", "headline", "summary", "symbols", "source", "session"]


def target_session(now: datetime, sessions: pd.DatetimeIndex) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(next session whose 09:25 ET news cut is still ahead, the session before it)."""
    et = now.astimezone(shadow.NY)
    today = pd.Timestamp(et.date())
    i = int(sessions.searchsorted(today))
    if sessions[i] == today and et.time() >= dtime(9, 25):
        i += 1
    return sessions[i], sessions[i - 1]


def news_session(created: pd.Series, target: pd.Timestamp, last: pd.Timestamp) -> np.ndarray:
    """Session each article counts for: overnight news only, '' for articles published during the trading day."""
    et = pd.to_datetime(created, utc=True).dt.tz_convert(shadow.NY)
    after_close = pd.Timestamp.combine(last.date(), dtime(16, 0)).tz_localize(shadow.NY)
    cut = pd.Timestamp.combine(last.date(), dtime(9, 25)).tz_localize(shadow.NY)
    return np.where(et >= after_close, str(target.date()), np.where(et <= cut, str(last.date()), ""))


def watch_table(pg: pd.DataFrame, close: pd.DataFrame, high: pd.DataFrame, dv: pd.Series, target: pd.Timestamp) -> list[dict]:
    """Every liquid stock with the required three-day gain, and the other rules as of now."""
    r = shadow.RULES
    i = pg.index.get_loc(target)
    c = close[close.index < target]
    if len(c) < 4:
        return []
    apg = pg.fillna(0).ewm(halflife=r["hl"], adjust=False).mean().iloc[i]
    active = pg.iloc[max(0, i - r["active_sessions"] + 1):i + 1].notna().any()
    uni = active & (c.iloc[-1].reindex(pg.columns).fillna(0) >= 5) & (dv.reindex(pg.columns).fillna(0) >= r["uni_dv"])
    rank = apg[uni].rank(pct=True)
    run3 = (c.iloc[-1] / c.iloc[-4] - 1) - (c["SPY"].iloc[-1] / c["SPY"].iloc[-4] - 1)
    out = []
    for s in rank.index:
        gain = run3.get(s, np.nan)
        if not np.isfinite(gain) or gain < r["run3_min"]["S10"]:
            continue
        below = shadow.kline_context(high, close, target, s).get("dist_hi60")
        out.append({"symbol": s, "close": round(float(c[s].iloc[-1]), 2), "gain3_pct": round(float(gain) * 100, 1),
                    "sentiment_rank": round(float(rank[s]) * 100), "below_high_pct": None if below is None else round(-below * 100, 1),
                    "sentiment_ok": bool(rank[s] >= r["hype_rank_min"]),
                    "room_ok": below is not None and below <= shadow.VARIANTS["S10R"]["dist_hi60_max"],
                    "news_ok": bool(pd.notna(pg.iloc[i][s]))})
    return out


class NewsWatch:
    def __init__(self, live):
        self.live = live
        self._news = pd.DataFrame(columns=COLUMNS)
        self._scores: dict[str, float] = {}
        self._market = None                       # (close date, close, high, dollar volume)
        self._earnings: dict[tuple, bool] = {}
        self._tickers: dict[int, str] = {}
        self._releases: tuple[float, list] = (0.0, [])
        self._thread, self._started, self._guard = None, 0.0, threading.Lock()
        self._view = {"state": "starting", "news": [], "earnings": None, "candidates": None}

    def view(self) -> dict:
        """The latest result. Starts a refresh in the background when it is older than a minute."""
        with self._guard:
            if not (self._thread and self._thread.is_alive()) and time.time() - self._started >= REFRESH_SECONDS:
                self._started = time.time()
                self._thread = threading.Thread(target=self._safe_refresh, name="s610-watch", daemon=True)
                self._thread.start()
        s = self.live.status
        return {**self._view, "history_sessions": s.get("history_sessions"), "history_needed": s.get("history_needed")}

    def _safe_refresh(self):
        try:
            self.refresh(datetime.now(timezone.utc))
        except Exception:
            traceback.print_exc()
            self._view = {**self._view, "state": "error"}       # keep the last good news and candidates

    # ------------------------------------------------------------ steps
    def _fetch(self, since: str):
        q = {"start": since, "limit": 50, "sort": "asc", "include_content": "false"}
        rows = []
        while True:
            d = self.live.api.get("https://data.alpaca.markets/v1beta1/news", q)
            rows += [{"id": n["id"], "created_at": n["created_at"], "headline": html.unescape(n.get("headline") or ""),
                      "summary": n.get("summary") or "", "symbols": ",".join(n.get("symbols") or []),
                      "source": n.get("source") or "", "session": ""} for n in d.get("news", [])]
            if not d.get("next_page_token"):
                return pd.DataFrame(rows, columns=COLUMNS)
            q["page_token"] = d["next_page_token"]

    def _predict(self, texts: list[str]) -> list[float]:
        new = list(dict.fromkeys(t for t in texts if t not in self._scores))
        for k in range(0, len(new), 32):
            part = new[k:k + 32]
            self._scores.update(zip(part, map(float, self.live._predict(part))))
        return [self._scores[t] for t in texts]

    def _earnings_releases(self, since: datetime) -> list[tuple[str, datetime]]:
        """(symbol, acceptance time) of every earnings release since `since`, newest first."""
        if time.time() - self._releases[0] < EARNINGS_SECONDS:
            return self._releases[1]
        if not self._tickers:
            for v in shadow._sec("https://www.sec.gov/files/company_tickers.json").values():
                self._tickers.setdefault(v["cik_str"], v["ticker"])          # the first ticker is the main share class
        found = {}
        for start in range(0, 3000, 100):
            page = shadow._sec(shadow.FEED.format(start=start), as_json=False)
            for e in shadow.parse_feed(page):
                at = shadow._ts(e["accepted"])
                if e["cik"] in self._tickers and at >= since:
                    found.setdefault(self._tickers[e["cik"]], at)
            times = re.findall(r"<updated>(.*?)</updated>", page)
            if not times or shadow._ts(times[-1]) < since:
                break
        self._releases = (time.time(), sorted(found.items(), key=lambda x: x[1], reverse=True))
        return self._releases[1]

    def _earnings_rows(self, since: datetime, sessions: pd.DatetimeIndex) -> list[dict]:
        _, C, _, dv, _ = self._market
        rows = []
        for symbol, at in self._earnings_releases(since):
            if symbol not in C or not dv.get(symbol, 0) >= 20e6:
                continue
            day = shadow.reaction_day(at, sessions)
            move = None
            if day in C.index:
                r = C.pct_change(fill_method=None).loc[day]
                move = round(float(r[symbol] - r["SPY"]) * 100, 1) if np.isfinite(r[symbol] - r["SPY"]) else None
            rows.append({"symbol": symbol, "time": at.isoformat(), "session": str(day.date()) if day is not None else None, "move_pct": move})
        return rows

    def refresh(self, now: datetime):
        et = now.astimezone(shadow.NY)
        sessions = self.live._sessions(pd.Timestamp(et.date()))
        target, last = target_session(now, sessions)
        before = sessions[sessions.get_loc(last) - 1]
        start = pd.Timestamp.combine(before.date(), dtime(16, 0)).tz_localize(shadow.NY).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
        old = self._news[self._news.created_at >= start]
        new = self._fetch(old.created_at.max() if len(old) else start)
        news = pd.concat([old, new], ignore_index=True).drop_duplicates("id", keep="last").sort_values("created_at")
        if len(news):
            news["session"] = news_session(news.created_at, target, last)
        self._news = news
        company = news[(news.symbols != "") & (news.symbols.str.count(",") <= 1)].iloc[::-1]
        with self.live._lock:
            followed = set(self.live.preds.symbol)        # stocks that passed the model's price and volume filter
        if len(followed) > 500:
            company = company[company.symbols.str.split(",").map(lambda v: not followed.isdisjoint(v))]
        company = company.head(MAX_NEWS)
        base = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "target_session": str(target.date())}
        text = [f"{h.strip()}. {s.strip()[:300]}".strip(". ") for h, s in zip(company.headline, company.summary)]
        rows = [{"time": a, "headline": h, "source": src, "symbols": sy.split(","),
                 "score_pct": round(self._scores[t] * 100, 2) if t in self._scores else None}
                for a, h, src, sy, t in zip(company.created_at, company.headline, company.source, company.symbols, text)]
        self._view = {**self._view, **base, "state": "ready", "news": rows}
        for row, v in zip(rows, self._predict(text)):
            row["score_pct"] = round(v * 100, 2)
        if self.live.status.get("state") != "ready":
            return
        self._view = {**self._view, "candidates": self._candidates(news, sessions, target, last, et), "close_date": str(self._market[0].date())}
        self._view = {**self._view, "earnings": self._earnings_rows(pd.Timestamp(start).to_pydatetime(), sessions)}

    def _candidates(self, news, sessions, target, last, et) -> list[dict]:
        with self.live._lock:
            preds = self.live.preds[self.live.preds.symbol != ""].copy()
        done = last if (pd.Timestamp(et.date()) > last or (et.hour, et.minute) >= (16, 20)) else sessions[sessions.get_loc(last) - 1]
        recent = sessions[sessions <= done][-BAR_LOOKBACK:]
        if self._market is None or self._market[0] != done:
            syms = set(preds.symbol[pd.to_datetime(preds.session) >= recent[0]])
            syms |= {s for x in news.symbols for s in x.split(",") if s.isalpha() and len(s) <= 5}
            b = self.live._bars(syms, recent[0])
            b = b[b.date <= done]
            C, H, V = (b.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("close", "high", "volume"))
            self._market = (done, C, H, (C * V).iloc[-20:].median(), b)
        _, C, H, dv, bars = self._market
        known = set(preds.session)
        days = [str(d.date()) for d in (last, target) if str(d.date()) not in known]
        overnight = news[news.session.isin(days)]
        if len(overnight):
            # Prices of these sessions are unknown before their open, as in the live decision.
            names = sorted({s for x in overnight.symbols for s in x.split(",") if s})
            hist = bars.assign(date=bars.date.dt.strftime("%Y-%m-%d"))
            blank = pd.DataFrame([(s, d) for s in names for d in days], columns=["symbol", "date"]).assign(open=np.nan, high=np.nan, low=np.nan, close=np.nan, volume=0)
            hist = pd.concat([hist, blank]).drop_duplicates(["symbol", "date"])
            ev = _make_events()(overnight, hist, require_label=False)
            if len(ev):
                preds = pd.concat([preds, pd.DataFrame({"symbol": ev.symbol.values, "session": ev.session.values, "pred_gap": self._predict(ev.text.tolist())})])
        idx = sessions[(sessions >= sessions[sessions <= target][-self.live.history - 1]) & (sessions <= target)]
        pg = preds.assign(session=pd.to_datetime(preds.session)).pivot_table(index="session", columns="symbol", values="pred_gap").reindex(idx)
        table = watch_table(pg, C, H, dv, target)
        ask = [x["symbol"] for x in table if (x["symbol"], target) not in self._earnings]
        if ask:
            hits = earnings_hits(ask, sessions, target, shadow.RULES["no_earn_sessions"])
            self._earnings.update({(s, target): s in hits for s in ask})
        for x in table:
            x["earnings_ok"] = not self._earnings[(x["symbol"], target)]
            x["passed"] = 1 + sum(x[k] for k in ("sentiment_ok", "room_ok", "news_ok", "earnings_ok"))
            x["headlines"] = news.headline[news.symbols.str.split(",").map(lambda v: x["symbol"] in v and len(v) <= 2)].iloc[::-1].head(2).tolist()
        return sorted(table, key=lambda x: (-x["passed"], -(x["below_high_pct"] or 0)))
