"""610 hype-short shadow ledger: scores this morning's news with the 610 model and records what the frozen rule would short.
Never places or changes orders.

Rule (frozen 2026-12-18 from research/s610_search_20261218; all 8 GPU searches agreed):
    large cap (20-day median dollar volume >= $300M), news between the previous close and 09:25 ET today,
    610 hype rank >= 0.5 (rank of the accumulated pred_gap, half-life 10 sessions, among large caps with news in the
    last 20 sessions), beat SPY by >= 10% over the last 3 sessions (closes through yesterday),
    no earnings release (SEC 8-K item 2.02) reacting today or in the previous 5 sessions
    -> short at today's open, cover at the close 5 sessions later (sessions t .. t+4).
    Variant "S5" logs the looser 3-day threshold of 5% for comparison.
610 model: ridge (alpha 30) on MiniLM embeddings of each (stock, session) news text, label = opening gap minus SPY's,
retrained every run on all labelled events before today (only past data).

Ledger: JSONL with a SHA-256 chain (tamper-evident), records "signal" and "outcome".
Usage: python s610_shadow.py         (idempotent; morning run decides, afternoon run scores)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

VERSION = "s610_short_v1"
RULES = {"version": VERSION, "frozen": "2026-12-18", "uni_dv": 3e8, "hype_rank_min": 0.5, "hl": 10, "active_sessions": 20,
         "run3_min": {"S10": 0.10, "S5": 0.05}, "no_earn_sessions": 5, "hold": 5, "ridge_alpha": 30.0}
RULES_HASH = hashlib.sha256(json.dumps(RULES, sort_keys=True).encode()).hexdigest()[:16]
# Variant recorded side by side (added 2026-12-18 after the K-line study; chosen on Jul-Sep, held up Oct-Dec):
# S10 signals whose previous close is at least 7% below the 60-session high (overhead resistance, not a breakout).
VARIANTS = {"version": "s610_short_v1_res", "added": "2026-12-18", "S10R": {"base": "S10", "dist_hi60_max": -0.07, "lookback": 60}}
VARIANTS_HASH = hashlib.sha256(json.dumps(VARIANTS, sort_keys=True).encode()).hexdigest()[:16]
NY = ZoneInfo("America/New_York")
HOME = Path(os.getenv("S610_SHADOW_DIR", Path.home() / "QuantLocal" / "s610_shadow"))
SEED = Path.home() / "QuantLocal"          # history used to initialise the stores
SEC_UA = {"User-Agent": "QuantAI-Research open-dataset research@quantai.dev", "Accept-Encoding": "gzip, deflate"}
FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include"
        "&start={start}&count=100&output=atom")


# ------------------------------------------------------------------ pure logic (tested)
def decide(pg: pd.DataFrame, close: pd.DataFrame, dv: pd.Series, earn_recent: set, today: pd.Timestamp, rules=RULES) -> list[dict]:
    """pg: sessions x symbols 610 pred_gap (NaN = no news that session), sessions up to and including today.
    close: daily closes up to yesterday (index sessions < today), must include SPY. dv: 20-day median dollar volume."""
    sess = pg.index
    i = sess.get_loc(today)
    apg = pg.fillna(0).ewm(halflife=rules["hl"], adjust=False).mean().iloc[i]
    active = pg.iloc[max(0, i - rules["active_sessions"] + 1):i + 1].notna().any()
    c = close[close.index < today]
    if len(c) < 4:
        return []
    px_ok = c.iloc[-1].reindex(pg.columns).fillna(0) >= 5
    uni = active & px_ok & (dv.reindex(pg.columns).fillna(0) >= rules["uni_dv"])
    hype = apg[uni].rank(pct=True)
    run3 = (c.iloc[-1] / c.iloc[-4] - 1) - (c["SPY"].iloc[-1] / c["SPY"].iloc[-4] - 1)
    fresh = pg.iloc[i].notna()
    out = []
    for s in hype.index:
        if not fresh.get(s, False) or s in earn_recent or s not in run3 or not np.isfinite(run3[s]):
            continue
        if hype[s] < rules["hype_rank_min"]:
            continue
        for rid, thr in rules["run3_min"].items():
            if run3[s] >= thr:
                out.append({"rule": rid, "symbol": s, "side": "short", "hype_rank": round(float(hype[s]), 3),
                            "pred_gap_today": round(float(pg.iloc[i][s]), 5), "run3_rel": round(float(run3[s]), 4),
                            "entry_date": str(today.date()), "hold_sessions": rules["hold"]})
    return out


def kline_context(high: pd.DataFrame, close: pd.DataFrame, today: pd.Timestamp, symbol: str, lookback: int = 60) -> dict:
    """Known before today's open: distance of yesterday's close to the 60-session high, and 14-day RSI."""
    h, c = high[high.index < today].get(symbol), close[close.index < today].get(symbol)
    if h is None or c is None or c.dropna().shape[0] < 40:
        return {}
    d = c.diff()
    up, dn = d.clip(lower=0).ewm(alpha=1 / 14).mean().iloc[-1], (-d.clip(upper=0)).ewm(alpha=1 / 14).mean().iloc[-1]
    return {"dist_hi60": round(float(c.iloc[-1] / h.iloc[-lookback:].max() - 1), 4),
            "rsi14": round(float(100 - 100 / (1 + up / dn)) if dn > 0 else 100.0, 1)}


def variant_signals(sigs: list[dict], high: pd.DataFrame, close: pd.DataFrame, today: pd.Timestamp, variants=VARIANTS) -> list[dict]:
    out = []
    for sig in sigs:
        ctx = kline_context(high, close, today, sig["symbol"], variants["S10R"]["lookback"])
        sig.update(ctx)
        if sig["rule"] == variants["S10R"]["base"] and ctx and ctx["dist_hi60"] <= variants["S10R"]["dist_hi60_max"]:
            out.append({**sig, "rule": "S10R"})
    return out


def score(sig: dict, O: pd.DataFrame, C: pd.DataFrame) -> dict | None:
    d0 = pd.Timestamp(sig["entry_date"])
    if d0 not in C.index or sig["symbol"] not in C:
        return None
    i0 = C.index.get_loc(d0)
    k = i0 + sig["hold_sessions"] - 1
    if k >= len(C.index):
        return None
    e, x = O[sig["symbol"]].iloc[i0], C[sig["symbol"]].iloc[k]
    se, sx = O["SPY"].iloc[i0], C["SPY"].iloc[k]
    if not np.all(np.isfinite([e, x, se, sx])):
        return None
    r, m = x / e - 1, sx / se - 1
    return {"entry_px": float(e), "exit_date": str(C.index[k].date()), "exit_px": float(x), "short_ret": round(float(-r), 5),
            "short_vs_spy": round(float(-(r - m)), 5)}


def _ts(x: str) -> datetime:
    """EDGAR timestamps occasionally drop a digit (e.g. 21:59:1-05:00); normalise before parsing."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{1,2}):(\d{1,2}):(\d{1,2})(.*)", x.strip())
    if not m:
        return datetime.fromisoformat(x)
    d, h, mi, se, tz = m.groups()
    return datetime.fromisoformat(f"{d}T{int(h):02d}:{int(mi):02d}:{int(se):02d}{tz}")


def parse_feed(text: str) -> list[dict]:
    out = []
    for e in text.split("<entry>")[1:]:
        m = re.search(r"<title>8-K - (.*?) \((\d{10})\)", e)
        u = re.search(r"<updated>(.*?)</updated>", e)
        if m and u and "Item 2.02" in e:
            out.append({"cik": int(m.group(2)), "accepted": u.group(1)})
    return out


def reaction_day(accepted: datetime, sessions: pd.DatetimeIndex):
    t = accepted.astimezone(NY)
    day = pd.Timestamp(t.date()) + (pd.Timedelta(days=1) if (t.hour, t.minute) >= (9, 30) else pd.Timedelta(0))
    j = sessions.searchsorted(day)
    return sessions[j] if j < len(sessions) else None


# ------------------------------------------------------------------ ledger
class Ledger:
    def __init__(self, path: Path):
        self.path, self.records, self.last = path, [], "0" * 64
        if path.exists():
            for line in path.read_text().splitlines():
                rec = json.loads(line)
                if rec.get("prev") != self.last:
                    raise ValueError("s610 shadow ledger hash chain broken")
                self.last = hashlib.sha256(line.encode()).hexdigest()
                self.records.append(rec)

    def ids(self, kind):
        return {r["id"] for r in self.records if r["kind"] == kind}

    def append(self, rec):
        line = json.dumps({**rec, "prev": self.last}, sort_keys=True)
        with self.path.open("a") as f:
            f.write(line + "\n")
        self.last = hashlib.sha256(line.encode()).hexdigest()
        self.records.append(json.loads(line))


# ------------------------------------------------------------------ I/O
def _credentials():
    proc = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "com.quantai.financial-sentiment",
                           "-a", str(os.getuid()), "-w"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    if proc.returncode == 0:
        pair = json.loads(base64.b64decode(proc.stdout.strip(), validate=True))
        if isinstance(pair, list) and len(pair) == 2:
            return tuple(pair)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.market_data.history import credentials
    return credentials()


class Alpaca:
    def __init__(self, key=None, secret=None):
        k, s = (key, secret) if key and secret else _credentials()
        self.h = {"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s}

    def get(self, url, params):
        for attempt in range(6):
            try:
                r = requests.get(url, headers=self.h, params=params, timeout=(10, 60))
                if r.status_code == 429 or r.status_code >= 500:
                    time.sleep(3 * (attempt + 1)); continue
                r.raise_for_status()
                return r.json()
            except requests.RequestException:
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"Alpaca unavailable: {url}")

    def asset(self, symbol):
        """One try, no retry: used for records only."""
        r = requests.get(f"https://paper-api.alpaca.markets/v2/assets/{symbol}", headers=self.h, timeout=(10, 20))
        r.raise_for_status()
        return r.json()

    def calendar(self, start, end):
        return pd.DatetimeIndex([d["date"] for d in self.get("https://paper-api.alpaca.markets/v2/calendar", {"start": start, "end": end})])

    def news(self, prev_day, day):
        utc = lambda d, t: datetime.combine(d.date(), t, NY).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = {"start": utc(prev_day, dtime(16, 0)), "end": utc(day, dtime(9, 25)), "limit": 50, "sort": "asc", "include_content": "false"}
        rows = []
        while True:
            d = self.get("https://data.alpaca.markets/v1beta1/news", q)
            for n in d.get("news", []):
                rows.append({"session": str(day.date()), "id": n["id"], "created_at": n["created_at"], "headline": n.get("headline") or "",
                             "summary": n.get("summary") or "", "symbols": ",".join(n.get("symbols") or []), "source": n.get("source") or ""})
            if not d.get("next_page_token"):
                return pd.DataFrame(rows)
            q["page_token"] = d["next_page_token"]

    def bars(self, symbols, start):
        end = (datetime.now(timezone.utc) - timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = []
        for j in range(0, len(symbols), 100):
            q = {"symbols": ",".join(symbols[j:j + 100]), "timeframe": "1Day", "start": start, "end": end, "adjustment": "all",
                 "feed": "sip", "limit": 10000}
            while True:
                d = self.get("https://data.alpaca.markets/v2/stocks/bars", q)
                for s, bs in (d.get("bars") or {}).items():
                    rows += [(s, b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bs]
                if not d.get("next_page_token"):
                    break
                q["page_token"] = d["next_page_token"]
        return pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"])


def _sec(url, as_json=True):
    for attempt in range(5):
        try:
            r = requests.get(url, headers=SEC_UA, timeout=30)
            time.sleep(0.15)
            if r.status_code == 200:
                return r.json() if as_json else r.text
        except requests.RequestException:
            pass
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"SEC unavailable: {url}")


def earnings_reacting(sessions, today, n_back):
    """Tickers with an earnings release reacting in [session t-n_back, t]."""
    lo = sessions[max(0, sessions.get_loc(today) - n_back)]
    since = datetime(lo.year, lo.month, lo.day, tzinfo=NY) - timedelta(days=3)
    tick = {v["cik_str"]: v["ticker"] for v in _sec("https://www.sec.gov/files/company_tickers.json").values()}
    hits = set()
    for start in range(0, 6000, 100):
        page = _sec(FEED.format(start=start), as_json=False)
        for e in parse_feed(page):
            rd = reaction_day(_ts(e["accepted"]), sessions)
            if rd is not None and lo <= rd <= today and e["cik"] in tick:
                hits.add(tick[e["cik"]])
        times = re.findall(r"<updated>(.*?)</updated>", page)
        if not times or _ts(times[-1]) < since:
            break
    hist = SEED / "earn_history" / "earn_8k202.parquet"     # backfill for days older than the live feed reaches
    if hist.exists():
        f = pd.read_parquet(hist)
        t = pd.to_datetime(f.acceptanceDateTime, utc=True)
        for s, a in zip(f.symbol, t):
            rd = reaction_day(a.to_pydatetime(), sessions)
            if rd is not None and lo <= rd <= today:
                hits.add(s)
    return hits


def _make_events():
    here = Path(__file__).resolve().parent
    for p in (here, here.parents[2] / "research" / "news_alpha_20261206"):
        if (p / "build_events.py").exists():
            sys.path.insert(0, str(p))
            break
    from build_events import make_events
    return make_events


class Store610:
    """Labelled events + embeddings (for the ridge) and every 610 prediction so far (for the accumulated hype score)."""

    def __init__(self):
        HOME.mkdir(parents=True, exist_ok=True)
        self.ev_p, self.emb_p, self.pred_p = HOME / "events.parquet", HOME / "emb.npy", HOME / "preds.parquet"
        if not self.ev_p.exists():
            ev = pd.read_parquet(SEED / "news_alpha_data" / "events_all.parquet", columns=["symbol", "session", "gap", "text"])
            ev.to_parquet(self.ev_p, index=False)
            np.save(self.emb_p, np.load(SEED / "news_alpha_data" / "emb_all.npy"))
            pr = pd.read_parquet(SEED / "s610_search" / "preds610.parquet", columns=["symbol", "session", "pred_gap"])
            pr.dropna(subset=["pred_gap"]).to_parquet(self.pred_p, index=False)
        self.ev, self.emb, self.pred = pd.read_parquet(self.ev_p), np.load(self.emb_p), pd.read_parquet(self.pred_p)

    def save(self):
        self.ev.to_parquet(self.ev_p, index=False); np.save(self.emb_p, self.emb); self.pred.to_parquet(self.pred_p, index=False)


def _spy_gaps(O, C):
    spy = pd.read_parquet(SEED / "long_daily" / "daily.parquet", filters=[("symbol", "==", "SPY")])
    spy["date"] = pd.to_datetime(spy.date)
    spy = spy.set_index("date").sort_index()
    old = spy.open / spy.close.shift(1) - 1
    new = O["SPY"] / C["SPY"].shift(1) - 1
    return pd.concat([old, new]).groupby(level=0).last()


def score_610_today(st, news, bars, today, spy_gap):
    """Events for today's overnight news -> MiniLM -> ridge trained on all labelled past events -> pred_gap per stock."""
    hist = bars[bars.date < today].assign(date=lambda x: x.date.dt.strftime("%Y-%m-%d"))
    names = sorted({s for x in news.symbols for s in x.split(",") if s})
    placeholder = pd.DataFrame({"symbol": names, "date": str(today.date()), "open": np.nan, "high": np.nan, "low": np.nan,
                                "close": np.nan, "volume": 0})              # today's prices are unknown at 09:25
    ev = _make_events()(news, pd.concat([hist, placeholder]), require_label=False)
    ev = ev[ev.session == str(today.date())]
    if ev.empty:
        return
    from sentence_transformers import SentenceTransformer
    from sklearn.linear_model import Ridge
    m = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2", device="cpu")
    m.max_seq_length = 160
    e_new = m.encode(ev.text.tolist(), batch_size=128, normalize_embeddings=True, show_progress_bar=False).astype(np.float32)
    sess = pd.to_datetime(st.ev.session)
    y = (st.ev.gap - sess.map(spy_gap)).values
    ok = np.isfinite(y) & (sess < today).values
    lo, hi = np.nanquantile(y[ok], [.01, .99])
    pg = Ridge(alpha=RULES["ridge_alpha"]).fit(st.emb[ok], np.clip(y[ok], lo, hi)).predict(e_new)
    st.pred = pd.concat([st.pred, pd.DataFrame({"symbol": ev.symbol.values, "session": str(today.date()), "pred_gap": pg})], ignore_index=True)
    st.ev = pd.concat([st.ev, pd.DataFrame({"symbol": ev.symbol.values, "session": str(today.date()), "gap": np.nan, "text": ev.text.values})],
                      ignore_index=True)
    st.emb = np.vstack([st.emb, e_new])


def _risk_update(api, now, sigs, C) -> dict:
    """Risk variants (s610_risk.py), in their own ledger. A failure here never stops or changes the frozen record."""
    try:
        try:
            from app.research import s610_risk
        except ImportError:                       # run as a script, next to s610_risk.py
            import s610_risk
        return s610_risk.update(HOME, api, Ledger, now, sigs, C)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def run(now: datetime | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).astimezone(NY)
    today = pd.Timestamp(now.date())
    HOME.mkdir(parents=True, exist_ok=True)
    api = Alpaca()
    sessions = api.calendar((today - pd.Timedelta(days=400)).date().isoformat(), (today + pd.Timedelta(days=20)).date().isoformat())
    led = Ledger(HOME / "ledger.jsonl")
    st = Store610()
    summary = {"rules_hash": RULES_HASH, "new_signals": [], "new_outcomes": []}
    var = []
    decide_now = today in sessions and (now.hour, now.minute) >= (9, 26)
    need_610 = decide_now and str(today.date()) not in set(st.pred.session)
    news = api.news(sessions[sessions.get_loc(today) - 1], today) if need_610 else pd.DataFrame()
    recent = sessions[sessions <= today][-90:]
    syms = set(st.pred.symbol[pd.to_datetime(st.pred.session) >= recent[0]]) | {"SPY"}
    syms |= {s for x in news.get("symbols", pd.Series(dtype=str)) for s in x.split(",") if s.isalpha() and len(s) <= 5}
    signal_syms = {r["symbol"] for r in led.records if r["kind"] == "signal"}
    bars = api.bars(sorted(syms | signal_syms), str(recent[0].date()))
    bars["date"] = pd.to_datetime(bars.date)
    C = bars.pivot(index="date", columns="symbol", values="close").sort_index()
    O = bars.pivot(index="date", columns="symbol", values="open").reindex_like(C)
    V = bars.pivot(index="date", columns="symbol", values="volume").reindex_like(C)
    Hh = bars.pivot(index="date", columns="symbol", values="high").reindex_like(C)
    spy_gap = _spy_gaps(O, C)
    need = st.ev.gap.isna() & pd.to_datetime(st.ev.session).isin(C.index)      # labels of stored live events, once the open is known
    if need.any():
        st.ev.loc[need, "gap"] = [O.at[pd.Timestamp(d), s] / C[s].shift(1).at[pd.Timestamp(d)] - 1 if s in C else np.nan
                                  for s, d in zip(st.ev.symbol[need], st.ev.session[need])]
    if decide_now:
        if need_610 and not news.empty:
            score_610_today(st, news, bars, today, spy_gap)
        st.save()
        pr = st.pred.assign(session=pd.to_datetime(st.pred.session))
        idx = sessions[(sessions >= pr.session.min()) & (sessions <= today)]
        pg = pr.pivot_table(index="session", columns="symbol", values="pred_gap").reindex(idx)
        if today not in pg.index:
            pg.loc[today] = np.nan
        dv = (C * V)[C.index < today].iloc[-20:].median()
        earn = earnings_reacting(sessions, today, RULES["no_earn_sessions"])
        have = led.ids("signal")
        base = decide(pg, C, dv, earn, today)
        var = variant_signals(base, Hh, C, today)
        for sig in base + var:
            sid = f"{sig['rule']}|{sig['symbol']}|{sig['entry_date']}"
            vv = sig["rule"] in VARIANTS
            if sid not in have:
                led.append({"kind": "signal", "id": sid, "version": VARIANTS["version"] if vv else VERSION,
                            "rules_hash": VARIANTS_HASH if vv else RULES_HASH,
                            "decided_at": now.isoformat(timespec="seconds"), **sig})
                summary["new_signals"].append(sid)
        summary["news_events_today"] = int((st.pred.session == str(today.date())).sum())
    else:
        st.save()
    final_C = C if (now.hour, now.minute) >= (16, 20) else C[C.index < today]
    scored = led.ids("outcome")
    for sig in [r for r in led.records if r["kind"] == "signal" and r["id"] not in scored]:
        res = score(sig, O.reindex_like(final_C), final_C)
        if res:
            led.append({"kind": "outcome", "id": sig["id"], "scored_at": now.isoformat(timespec="seconds"), **res})
            summary["new_outcomes"].append((sig["id"], res["short_ret"]))
    outs = [r for r in led.records if r["kind"] == "outcome"]
    for rid in list(RULES["run3_min"]) + ["S10R"]:
        x = np.array([r["short_ret"] for r in outs if r["id"].startswith(rid + "|")])
        summary[f"{rid}_so_far"] = {"n": int(len(x)), "avg": round(float(x.mean()), 4) if len(x) else None,
                                    "win": round(float((x > 0).mean()), 2) if len(x) else None}
    summary["risk"] = _risk_update(api, now, var, C)
    (HOME / "status.json").write_text(json.dumps({"updated": now.isoformat(timespec="seconds"), **summary}, indent=1, default=str))
    return summary


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
