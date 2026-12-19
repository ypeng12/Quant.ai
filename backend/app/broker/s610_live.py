"""610 signals computed inside the app (no outside signal feed).

Same steps as the local shadow job (app/research/s610_shadow.py), with the ridge frozen into
app/broker/models/s610_ridge.json (trained on every labelled event 2026-04-29 .. 2026-12-17):

1. overnight Alpaca news (previous close 16:00 -> 09:25 ET) -> one event per (stock, session)  (build_events.py)
2. MiniLM sentence embedding (fastembed ONNX copy of all-MiniLM-L6-v2) -> ridge -> predicted gap vs SPY
3. accumulated hype = EWM (half-life 10 sessions) of the predictions -> shadow.decide() -> S10 / S5 signals
4. K-line context -> S10R (previous close >= 7% below the 60-session high)
5. drop names with an 8-K item 2.02 (earnings) reacting in the last 5 sessions (SEC submissions API)

The hype score needs history: on start a background thread scores the last HISTORY sessions of news
(about 20k headlines, tens of minutes on a small CPU). Until it is done, signals() returns None and the
runner opens nothing. With 60 sessions the hype-rank cut agrees with the full history on ~99% of names.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from app.research import s610_shadow as shadow

HISTORY = 60                     # sessions of predictions behind the hype score
BAR_LOOKBACK = 95                # sessions of daily bars (60-day high, 20-day features)
MODEL = Path(__file__).resolve().parent / "models" / "s610_ridge.json"
CACHE = Path(os.getenv("S610_LIVE_DIR", "/tmp/s610_live"))
DECIDE_AT = (9, 26)              # ET, after the 09:25 news cut


def _embedder():
    from fastembed import TextEmbedding
    return TextEmbedding("sentence-transformers/all-MiniLM-L6-v2", max_length=160)


def embed(model, texts: list[str]) -> np.ndarray:
    e = np.asarray(list(model.embed(texts, batch_size=64)), dtype=np.float32)
    return e / np.linalg.norm(e, axis=1, keepdims=True).clip(1e-9)


def _make_events():
    from app.research.build_events import make_events
    return make_events


def earnings_hits(symbols, sessions: pd.DatetimeIndex, today: pd.Timestamp, n_back: int) -> set:
    """Symbols with an 8-K item 2.02 whose reaction session falls in [t-n_back, t]."""
    if not symbols:
        return set()
    lo = sessions[max(0, sessions.get_loc(today) - n_back)]
    tick = {v["ticker"]: int(v["cik_str"]) for v in shadow._sec("https://www.sec.gov/files/company_tickers.json").values()}
    hits = set()
    for s in symbols:
        cik = tick.get(s) or tick.get(s.replace(".", "-"))
        if cik is None:
            continue
        rec = shadow._sec(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"]
        for form, items, acc in zip(rec["form"], rec["items"], rec["acceptanceDateTime"]):
            if form.startswith("8-K") and "2.02" in (items or ""):
                rd = shadow.reaction_day(datetime.fromisoformat(acc.replace("Z", "+00:00")), sessions)
                if rd is not None and lo <= rd <= today:
                    hits.add(s)
                    break
    return hits


class S610Live:
    def __init__(self, key: str, secret: str, cache_dir: Path | None = None, history: int = HISTORY):
        self.api = shadow.Alpaca(key, secret)
        self.dir = Path(cache_dir or CACHE)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.history = history
        art = json.loads(MODEL.read_text())
        self.coef, self.intercept = np.asarray(art["coef"], dtype=np.float32), float(art["intercept"])
        self.pred_p = self.dir / "preds.parquet"
        self.preds = pd.read_parquet(self.pred_p) if self.pred_p.exists() else \
            pd.DataFrame({"symbol": pd.Series(dtype=str), "session": pd.Series(dtype=str), "pred_gap": pd.Series(dtype=float)})
        self._model = None
        self._lock = threading.Lock()
        self._thread = None
        self._signals: dict[str, list] = {}
        self._next_try = 0.0
        self.status = {"state": "starting", "history_sessions": 0, "history_needed": history}

    # ------------------------------------------------------------ helpers
    def _sessions(self, today: pd.Timestamp) -> pd.DatetimeIndex:
        return self.api.calendar((today - pd.Timedelta(days=200)).date().isoformat(),
                                 (today + pd.Timedelta(days=20)).date().isoformat())

    def _predict(self, texts: list[str]) -> np.ndarray:
        if self._model is None:
            self._model = _embedder()
        return embed(self._model, texts) @ self.coef + self.intercept

    def _bars(self, symbols, start: pd.Timestamp) -> pd.DataFrame:
        b = self.api.bars(sorted(set(symbols) | {"SPY"}), str(start.date()))
        b["date"] = pd.to_datetime(b.date)
        return b

    def _score(self, news: pd.DataFrame, bars: pd.DataFrame, days: list[pd.Timestamp], placeholder_day=None) -> pd.DataFrame:
        hist = bars.assign(date=bars.date.dt.strftime("%Y-%m-%d"))
        if placeholder_day is not None:          # today's prices are unknown at 09:25
            hist = hist[hist.date < str(placeholder_day.date())]
            names = sorted({s for x in news.symbols for s in x.split(",") if s})
            hist = pd.concat([hist, pd.DataFrame({"symbol": names, "date": str(placeholder_day.date()), "open": np.nan,
                                                  "high": np.nan, "low": np.nan, "close": np.nan, "volume": 0})])
        ev = _make_events()(news, hist, require_label=False)
        ev = ev[ev.session.isin([str(d.date()) for d in days])]
        if ev.empty:
            return pd.DataFrame(columns=["symbol", "session", "pred_gap"])
        return pd.DataFrame({"symbol": ev.symbol.values, "session": ev.session.values, "pred_gap": self._predict(ev.text.tolist())})

    def _save(self):
        self.preds.to_parquet(self.pred_p, index=False)

    # ------------------------------------------------------------ history
    def history_ready(self, today: pd.Timestamp, sessions: pd.DatetimeIndex) -> bool:
        need = sessions[sessions < today][-self.history:]
        have = set(self.preds.session)
        done = sum(str(d.date()) in have for d in need)
        self.status["history_sessions"] = done
        return done == len(need)

    def build_history(self, today: pd.Timestamp):
        sessions = self._sessions(today)
        need = [d for d in sessions[sessions < today][-self.history:] if str(d.date()) not in set(self.preds.session)]
        if not need:
            return
        self.status["state"] = "warming"
        for k in range(0, len(need), 10):        # chunks, so a restart keeps what is done
            chunk = need[k:k + 10]
            news = pd.concat([self.api.news(sessions[sessions.get_loc(d) - 1], d) for d in chunk], ignore_index=True)
            if news.empty:
                for d in chunk:                   # a session without news still counts as scored
                    self.preds = pd.concat([self.preds, pd.DataFrame({"symbol": [""], "session": [str(d.date())], "pred_gap": [np.nan]})])
                continue
            syms = {s for x in news.symbols for s in x.split(",") if s.isalpha() and len(s) <= 5}
            start = sessions[max(0, sessions.get_loc(chunk[0]) - 35)]
            b = self._bars(syms, start)
            pr = self._score(news, b[b.date <= chunk[-1]], chunk)
            missing = [str(d.date()) for d in chunk if str(d.date()) not in set(pr.session)]
            if missing:
                pr = pd.concat([pr, pd.DataFrame({"symbol": [""] * len(missing), "session": missing, "pred_gap": [np.nan] * len(missing)})])
            with self._lock:
                self.preds = pd.concat([self.preds, pr], ignore_index=True)
                self._save()
            self.status["history_sessions"] = len(set(self.preds.session))

    def start_warmup(self, now: datetime | None = None):
        if self._thread and self._thread.is_alive():
            return

        def work():
            for attempt in range(1000):
                try:
                    today = pd.Timestamp((now or datetime.now(timezone.utc)).astimezone(shadow.NY).date())
                    self.build_history(today)
                    self.status["state"] = "ready"
                    return
                except Exception as exc:
                    self.status.update(state="warming_retry", error=f"{type(exc).__name__}: {str(exc)[:200]}")
                    traceback.print_exc()
                    time.sleep(min(600, 30 * (attempt + 1)))

        self._thread = threading.Thread(target=work, name="s610-history", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ today's decision
    def signals(self, now: datetime) -> list | None:
        """All of today's signals (S10, S5, S10R), computed once after 09:26 ET. None = not available yet."""
        et = now.astimezone(shadow.NY)
        day = str(et.date())
        if day in self._signals:
            return self._signals[day]
        f = self.dir / f"signals_{day}.json"
        if f.exists():
            self._signals[day] = json.loads(f.read_text())["signals"]
            return self._signals[day]
        if (et.hour, et.minute) < DECIDE_AT or time.time() < self._next_try:
            return None
        self._next_try = time.time() + 60          # the runner cycles every 2 s; retry at most once a minute
        today = pd.Timestamp(et.date())
        sessions = self._sessions(today)
        if today not in sessions:
            self._signals[day] = []
            return []
        if not self.history_ready(today, sessions):
            self.status["state"] = "warming"
            self.start_warmup(now)
            return None
        sigs = self.decide(today, sessions)
        f.write_text(json.dumps({"session": day, "decided_at": et.isoformat(timespec="seconds"), "signals": sigs}, default=str))
        self._signals[day] = sigs
        return sigs

    def decide(self, today: pd.Timestamp, sessions: pd.DatetimeIndex) -> list:
        day = str(today.date())
        recent = sessions[sessions <= today][-BAR_LOOKBACK:]
        with self._lock:
            have_today = day in set(self.preds.session)
        news = pd.DataFrame() if have_today else self.api.news(sessions[sessions.get_loc(today) - 1], today)
        with self._lock:
            past = self.preds[pd.to_datetime(self.preds.session) >= recent[0]]
        syms = set(past.symbol) - {""}
        syms |= {s for x in news.get("symbols", pd.Series(dtype=str)) for s in x.split(",") if s.isalpha() and len(s) <= 5}
        bars = self._bars(syms, recent[0])
        if not have_today:
            pr = self._score(news, bars, [today], placeholder_day=today) if not news.empty else pd.DataFrame()
            if pr.empty:
                pr = pd.DataFrame({"symbol": [""], "session": [day], "pred_gap": [np.nan]})
            with self._lock:
                self.preds = pd.concat([self.preds, pr], ignore_index=True)
                self._save()
        C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
        V = bars.pivot(index="date", columns="symbol", values="volume").reindex_like(C)
        Hh = bars.pivot(index="date", columns="symbol", values="high").reindex_like(C)
        C, V, Hh = (x[x.index < today] for x in (C, V, Hh))
        pr = self.preds[self.preds.symbol != ""].assign(session=lambda x: pd.to_datetime(x.session))
        idx = sessions[(sessions >= sessions[sessions <= today][-self.history - 1]) & (sessions <= today)]
        pg = pr.pivot_table(index="session", columns="symbol", values="pred_gap").reindex(idx)
        dv = (C * V).iloc[-20:].median()
        base = shadow.decide(pg, C, dv, set(), today)
        var = shadow.variant_signals(base, Hh, C, today)
        sigs = base + var
        earn = earnings_hits(sorted({s["symbol"] for s in sigs}), sessions, today, shadow.RULES["no_earn_sessions"])
        keep = ("rule", "symbol", "hype_rank", "run3_rel", "dist_hi60", "rsi14", "pred_gap_today", "hold_sessions")
        out = [{k: s.get(k) for k in keep} for s in sigs if s["symbol"] not in earn]
        self.status.update(state="ready", last_decision=day, n_news_events=int((self.preds.session == day).sum()),
                           earnings_excluded=sorted(earn & {s["symbol"] for s in sigs}))
        return sorted(out, key=lambda x: (x["rule"], x["symbol"]))
