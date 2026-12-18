"""Earnings-season shadow ledger: records what two frozen earnings rules would do. Never places or changes orders.

Rule B (traded rule, frozen 2026-12-18 from research/move_diagnosis_20261218/earn_story.py):
    a company files an earnings release (SEC 8-K item 2.02) after the previous close or before today's open;
    among its 8 most-correlated liquid peers (prior 120 sessions), a peer that beat SPY by more than 10% over the
    5 sessions before today AND opens more than 2% below its previous close (vs SPY's gap)
    -> short that peer at today's open, cover at the close 5 sessions later (sessions t .. t+4).
Rule A (retro only): the reporter itself beat SPY by more than 10% over the 5 sessions before the release
    -> would have shorted at the previous close, covered at today's close. Logged after the fact because no
    forward earnings calendar is available; it measures the rule, it is not a tradable signal yet.

Ledger: JSONL, one record per line, each line carries the SHA-256 of the previous line (tamper-evident).
Records: "signal" (decided from data available at decision time) and "outcome" (scored once the exit close exists).
Usage:  python -m app.research.earnings_shadow            (idempotent; safe to run many times a day)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

VERSION = "earnings_shadow_v1"
RULES = {"version": VERSION, "frozen": "2026-12-18",
         "B": {"peers": 8, "corr_lookback": 120, "run5_rel_min": 0.10, "gap_rel_max": -0.02, "hold_sessions": 5},
         "A_retro": {"run5_rel_min": 0.10}}
RULES_HASH = hashlib.sha256(json.dumps(RULES, sort_keys=True).encode()).hexdigest()[:16]
NY = ZoneInfo("America/New_York")
HOME = Path(os.getenv("EARNINGS_SHADOW_DIR", Path.home() / "QuantLocal" / "earnings_shadow"))
UNIVERSE_FILE = Path.home() / "QuantLocal" / "earn_history" / "earn_8k202.parquet"
SEC_UA = {"User-Agent": "QuantAI-Research open-dataset research@quantai.dev", "Accept-Encoding": "gzip, deflate"}
FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include"
        "&start={start}&count=100&output=atom")


# ---------------------------------------------------------------- pure logic (tested)
def parse_feed(text: str) -> list[dict]:
    """8-K entries with item 2.02 from an EDGAR 'getcurrent' atom page."""
    out = []
    for e in text.split("<entry>")[1:]:
        m = re.search(r"<title>8-K - (.*?) \((\d{10})\)", e)
        u = re.search(r"<updated>(.*?)</updated>", e)
        if not m or not u or "Item 2.02" not in e:
            continue
        out.append({"company": m.group(1), "cik": int(m.group(2)), "accepted": u.group(1)})
    return out


def reaction_day(accepted: datetime, sessions: pd.DatetimeIndex) -> pd.Timestamp | None:
    """First session whose open comes after the release (after 16:00 ET -> next session)."""
    t = accepted.astimezone(NY)
    day = pd.Timestamp(t.date())
    if (t.hour, t.minute) >= (9, 30):
        day = day + pd.Timedelta(days=1)   # released during or after the session -> the next open reacts
    i = sessions.searchsorted(day)
    return sessions[i] if i < len(sessions) else None


def rule_b(C: pd.DataFrame, O: pd.DataFrame, reporters: list[str], today: pd.Timestamp, cfg=RULES["B"]) -> list[dict]:
    """C/O: closes/opens (dates x symbols, includes SPY). Today's open must exist; closes used only before today."""
    i = C.index.get_loc(today)
    if i < cfg["corr_lookback"] + 6:
        return []
    R = C.iloc[i - cfg["corr_lookback"] - 1:i].pct_change().iloc[1:]
    cm = R.drop(columns="SPY").corr(min_periods=int(cfg["corr_lookback"] * .66))
    spy_run = C["SPY"].iloc[i - 1] / C["SPY"].iloc[i - 6] - 1
    spy_gap = O["SPY"].iloc[i] / C["SPY"].iloc[i - 1] - 1
    out, seen = [], set()
    for rep in reporters:
        if rep not in cm:
            continue
        for p in cm[rep].drop(rep).dropna().nlargest(cfg["peers"]).index:
            if p in reporters or p in seen:
                continue
            run5 = C[p].iloc[i - 1] / C[p].iloc[i - 6] - 1 - spy_run
            gap = O[p].iloc[i] / C[p].iloc[i - 1] - 1 - spy_gap
            if np.isfinite(run5) and np.isfinite(gap) and run5 > cfg["run5_rel_min"] and gap < cfg["gap_rel_max"]:
                seen.add(p)
                out.append({"rule": "B", "symbol": p, "side": "short", "reporter": rep, "corr": round(float(cm.at[rep, p]), 3),
                            "run5_rel": round(float(run5), 4), "gap_rel": round(float(gap), 4),
                            "entry": "open", "entry_date": str(today.date()), "entry_px": float(O[p].iloc[i]),
                            "spy_entry_px": float(O["SPY"].iloc[i]), "hold_sessions": cfg["hold_sessions"]})
    return out


def rule_a_retro(C: pd.DataFrame, reporters: list[str], today: pd.Timestamp, cfg=RULES["A_retro"]) -> list[dict]:
    i = C.index.get_loc(today)
    if i < 6:
        return []
    spy_run = C["SPY"].iloc[i - 1] / C["SPY"].iloc[i - 6] - 1
    out = []
    for rep in reporters:
        if rep not in C:
            continue
        run5 = C[rep].iloc[i - 1] / C[rep].iloc[i - 6] - 1 - spy_run
        if np.isfinite(run5) and run5 > cfg["run5_rel_min"]:
            out.append({"rule": "A_retro", "symbol": rep, "side": "short", "reporter": rep, "run5_rel": round(float(run5), 4),
                        "entry": "prev_close", "entry_date": str(C.index[i - 1].date()), "entry_px": float(C[rep].iloc[i - 1]),
                        "spy_entry_px": float(C["SPY"].iloc[i - 1]), "hold_sessions": 1, "reaction_date": str(today.date())})
    return out


def score(sig: dict, C: pd.DataFrame) -> dict | None:
    """Market-relative P&L of the short once the exit close exists (exit = close of the hold_sessions-th session)."""
    d0 = pd.Timestamp(sig["entry_date"])
    if d0 not in C.index:
        return None
    i0 = C.index.get_loc(d0)
    k = sig["hold_sessions"] - 1 if sig["entry"] == "open" else sig["hold_sessions"]
    if i0 + k >= len(C.index):
        return None
    px, spx = C[sig["symbol"]].iloc[i0 + k], C["SPY"].iloc[i0 + k]
    if not (np.isfinite(px) and np.isfinite(spx)):
        return None
    ret = px / sig["entry_px"] - 1
    spy = spx / sig["spy_entry_px"] - 1
    return {"exit_date": str(C.index[i0 + k].date()), "exit_px": float(px), "stock_ret": round(float(ret), 5),
            "spy_ret": round(float(spy), 5), "short_vs_spy": round(float(-(ret - spy)), 5)}


# ---------------------------------------------------------------- ledger
class Ledger:
    def __init__(self, path: Path):
        self.path = path
        self.records, self.last = [], "0" * 64
        if path.exists():
            for line in path.read_text().splitlines():
                rec = json.loads(line)
                if rec.get("prev") != self.last:
                    raise ValueError("earnings shadow ledger hash chain broken")
                self.last = hashlib.sha256(line.encode()).hexdigest()
                self.records.append(rec)

    def ids(self, kind):
        return {r["id"] for r in self.records if r["kind"] == kind}

    def append(self, rec: dict):
        rec = {**rec, "prev": self.last}
        line = json.dumps(rec, sort_keys=True)
        with self.path.open("a") as f:
            f.write(line + "\n")
        self.last = hashlib.sha256(line.encode()).hexdigest()
        self.records.append(rec)


# ---------------------------------------------------------------- I/O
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


def _ts(x: str) -> datetime:
    """EDGAR timestamps occasionally drop a digit (e.g. 21:59:1-05:00); normalise before parsing."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{1,2}):(\d{1,2}):(\d{1,2})(.*)", x.strip())
    if not m:
        return datetime.fromisoformat(x)
    d, h, mi, se, tz = m.groups()
    return datetime.fromisoformat(f"{d}T{int(h):02d}:{int(mi):02d}:{int(se):02d}{tz}")


def recent_releases(since: datetime) -> list[dict]:
    out = []
    for start in range(0, 2000, 100):
        page = _sec(FEED.format(start=start), as_json=False)
        ents = parse_feed(page)
        out += ents
        times = re.findall(r"<updated>(.*?)</updated>", page)
        if not times or _ts(times[-1]) < since:
            break
    return [e for e in out if _ts(e["accepted"]) >= since]


def _credentials():
    """Data-only Alpaca pair: the background services' login-Keychain item, else the backend's local .env."""
    import base64
    import subprocess
    proc = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "com.quantai.financial-sentiment",
                           "-a", str(os.getuid()), "-w"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    if proc.returncode == 0:
        pair = json.loads(base64.b64decode(proc.stdout.strip(), validate=True))
        if isinstance(pair, list) and len(pair) == 2:
            return tuple(pair)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.market_data.history import credentials
    return credentials()


def load_bars(symbols: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    key, secret = _credentials()
    h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    end = (datetime.now(timezone.utc) - timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
    start = (datetime.now(timezone.utc) - timedelta(days=260)).strftime("%Y-%m-%d")
    rows = []
    for j in range(0, len(symbols), 50):
        q = {"symbols": ",".join(symbols[j:j + 50]), "timeframe": "1Day", "start": start, "end": end,
             "adjustment": "all", "feed": "sip", "limit": 10000}
        while True:
            r = requests.get("https://data.alpaca.markets/v2/stocks/bars", headers=h, params=q, timeout=60)
            r.raise_for_status()
            d = r.json()
            for s, bs in (d.get("bars") or {}).items():
                rows += [(s, b["t"][:10], b["o"], b["c"]) for b in bs]
            if not d.get("next_page_token"):
                break
            q["page_token"] = d["next_page_token"]
    df = pd.DataFrame(rows, columns=["s", "d", "o", "c"])
    df["d"] = pd.to_datetime(df.d)
    C = df.pivot(index="d", columns="s", values="c").sort_index()
    return C, df.pivot(index="d", columns="s", values="o").reindex_like(C)


def run(now: datetime | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).astimezone(NY)
    HOME.mkdir(parents=True, exist_ok=True)
    led = Ledger(HOME / "ledger.jsonl")
    universe = sorted(set(pd.read_parquet(UNIVERSE_FILE, columns=["symbol"]).symbol) | {"SPY"})
    C, O = load_bars(universe)
    sessions = C.index
    today = pd.Timestamp(now.date())
    opened = now.hour > 9 or (now.hour == 9 and now.minute >= 50)
    summary = {"rules_hash": RULES_HASH, "new_signals": [], "new_outcomes": []}
    if today in sessions and opened:
        prev = sessions[sessions.get_loc(today) - 1]
        since = datetime(prev.year, prev.month, prev.day, 16, 0, tzinfo=NY)
        tick = {v["cik_str"]: v["ticker"] for v in _sec("https://www.sec.gov/files/company_tickers.json").values()}
        rel = recent_releases(since.astimezone(timezone.utc))
        reporters = sorted({tick[e["cik"]] for e in rel if e["cik"] in tick and tick[e["cik"]] in C.columns
                            and reaction_day(_ts(e["accepted"]), sessions) == today})
        have = led.ids("signal")
        for sig in rule_b(C, O, reporters, today) + rule_a_retro(C, reporters, today):
            sid = f"{sig['rule']}|{sig['symbol']}|{sig.get('reaction_date', sig['entry_date'])}"
            if sid not in have:
                led.append({"kind": "signal", "id": sid, "version": VERSION, "rules_hash": RULES_HASH,
                            "decided_at": now.isoformat(timespec="seconds"), "reporters_today": reporters, **sig})
                summary["new_signals"].append(sid)
        summary["reporters_today"] = reporters
    scored = led.ids("outcome")
    final = C if (now.hour, now.minute) >= (16, 20) else C[C.index < today]   # today's bar is final only after the close
    for sig in [r for r in led.records if r["kind"] == "signal" and r["id"] not in scored]:
        res = score(sig, final)
        if res:
            led.append({"kind": "outcome", "id": sig["id"], "scored_at": now.isoformat(timespec="seconds"), **res})
            summary["new_outcomes"].append((sig["id"], res["short_vs_spy"]))
    outs = [r for r in led.records if r["kind"] == "outcome"]
    for rule in ("B", "A_retro"):
        x = [r["short_vs_spy"] for r in outs if r["id"].startswith(rule + "|")]
        summary[f"{rule}_so_far"] = {"n": len(x), "avg": round(float(np.mean(x)), 4) if x else None,
                                     "win": round(float(np.mean(np.array(x) > 0)), 2) if x else None}
    (HOME / "status.json").write_text(json.dumps({"updated": now.isoformat(timespec="seconds"), **summary}, indent=1, default=str))
    return summary


if __name__ == "__main__":
    print(json.dumps(run(), indent=1, default=str))
