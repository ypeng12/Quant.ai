"""Risk variants of rule S10R, recorded side by side. Never places or changes orders.

The entry signal is the frozen S10R. A variant changes only the size of a trade, or adds a stop or a hedge:
    BASE     20% of equity per trade, no stop: what the Paper account trades
    STOP15   BASE with a stop 15% above the entry          STOP20  the same at 20%
    CAP10    10% per trade                                 CAP15   15% per trade
    VOL      size so that a one-sigma move over the holding period costs 2% of equity, at most 20%
    SPYCUT   half size when SPY is strong: last close above its 50-session average and up over 20 sessions
    COMBO    15% cap, VOL sizing, SPYCUT and the 20% stop together
    HEDGE    10% per trade with $0.70 of SPY bought per $1 short: strategy s610_s10r_v2
Set on 2026-12-31. The first eight came from round numbers before any result; HEDGE was added after looking at the 2026
replay trades and at the price rule in 2013-2018 and 2017-2026 (hedge_check.py, long_hedge.py), so only its record from here on is a clean test. Do
not edit them: a new idea gets a new name and version, and its record starts at zero.

Ledger risk_ledger.jsonl (same hash chain as the main one, which this module never touches):
    "risk_plan"     written with the signal: volatility, SPY state, borrow status and the size under every variant
    "risk_outcome"  written after the 5th session: return under every stop rule
Books: simulate() runs each variant as its own account, with the live gross cap and priority order."""
from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd

VARIANTS = {
    "version": "s610_risk_v1", "added": "2026-12-31", "base_rule": "S10R", "hold": 5, "gross": 1.0, "min_trade": 0.02,
    "vol_lookback": 20, "vol_risk": 0.02, "spy_ma": 50, "spy_ret": 20, "spy_cut": 0.5, "stop_slip": 0.005,
    "books": {"BASE": {"cap": 0.20}, "STOP15": {"cap": 0.20, "stop": 0.15}, "STOP20": {"cap": 0.20, "stop": 0.20},
              "CAP10": {"cap": 0.10}, "CAP15": {"cap": 0.15}, "VOL": {"cap": 0.20, "vol": True},
              "SPYCUT": {"cap": 0.20, "spy": True}, "COMBO": {"cap": 0.15, "stop": 0.20, "vol": True, "spy": True},
              "HEDGE": {"cap": 0.10, "hedge": 0.70}}}
VARIANTS_HASH = hashlib.sha256(json.dumps(VARIANTS, sort_keys=True).encode()).hexdigest()[:16]
COST = 0.001            # round trip, of the entry notional
HEDGE_COST = 0.0002     # the same for the SPY leg


# ------------------------------------------------------------------ known before the open
def spy_strong(close: pd.DataFrame, today: pd.Timestamp, v=VARIANTS) -> bool | None:
    c = close.loc[close.index < today, "SPY"].dropna()
    if len(c) < max(v["spy_ma"], v["spy_ret"] + 1):
        return None
    return bool(c.iloc[-1] > c.iloc[-v["spy_ma"]:].mean() and c.iloc[-1] > c.iloc[-1 - v["spy_ret"]])


def daily_vol(close: pd.DataFrame, today: pd.Timestamp, symbol: str, v=VARIANTS) -> float | None:
    if symbol not in close:
        return None
    r = close.loc[close.index < today, symbol].dropna().pct_change().iloc[-v["vol_lookback"]:]
    return float(r.std()) if r.notna().sum() == v["vol_lookback"] else None


def sizes(vol: float | None, strong: bool | None, v=VARIANTS) -> dict[str, float]:
    """Share of equity under every variant, before the gross cap. An unknown input gets the smaller size."""
    out = {}
    for name, b in v["books"].items():
        w = b["cap"]
        if b.get("vol"):
            w = min(w, v["vol_risk"] / (vol * v["hold"] ** 0.5)) if vol else w / 2
        if b.get("spy") and strong is not False:
            w *= v["spy_cut"]
        out[name] = round(w, 4)
    return out


# ------------------------------------------------------------------ one trade, one account
def trade_path(O, H, C, symbol: str, i0: int, hold: int, stop: float | None, slip: float) -> dict | None:
    """Short at the open of session i0. Stop: filled at its level, or at the open when the stock gaps above it, plus
    slippage. Otherwise covered at the close of the last session. exit_i is None while the trade is still open."""
    if symbol not in C or i0 >= len(C.index) or not np.isfinite(O[symbol].iloc[i0]):
        return None
    o, h, c = (x[symbol].values for x in (O, H, C))
    entry, last = float(o[i0]), i0 + hold - 1
    done = lambda i, px, why: {"entry": entry, "exit_i": i, "exit_px": float(px), "reason": why, "ret": float(1 - px / entry)}
    for i in range(i0, min(last + 1, len(c))):
        if stop:
            level = entry * (1 + stop)
            if i > i0 and o[i] >= level:
                return done(i, o[i] * (1 + slip), "stop_gap")
            if h[i] >= level:
                return done(i, level * (1 + slip), "stop")
    if last >= len(c):
        return {"entry": entry, "exit_i": None, "exit_px": None, "reason": "open", "ret": None}
    seen = c[i0:last + 1][np.isfinite(c[i0:last + 1])]          # a halted stock is valued at its last close
    return done(last, seen[-1] if len(seen) else entry, "time")


def simulate(plans: list[dict], book: str, O, H, C, borrow_fee: float = 0.0, cost: float = COST, hedge_cost: float = HEDGE_COST, v=VARIANTS) -> dict:
    """One variant as its own account, marked to market at every close. plans: symbol, entry_date, dist_hi60, sizes, easy_to_borrow.
    As in s610_strategy.plan: farthest below the 60-session high first, exposure at market value against the gross cap, a held
    name is not entered again. A plan known to be hard to borrow is skipped. borrow_fee: yearly rate, on calendar days held.
    hedge: dollars long SPY per dollar short, bought and sold with the trade (at the close when a stop fills during the day)."""
    b, by_day = v["books"][book], {}
    stop, hedge, gross = b.get("stop"), b.get("hedge", 0.0), b.get("gross", v["gross"])
    for p in plans:
        by_day.setdefault(pd.Timestamp(p["entry_date"]), []).append(p)
    last_px, cash, pos, curve, trades = C.ffill(), 1.0, {}, [], []
    skipped = {"room": 0, "held": 0, "borrow": 0, "no_price": 0}
    start = C.index.searchsorted(min(by_day)) if by_day else len(C.index)
    spy = lambda p, px: p["n"] * hedge * (px / p["spy"] - 1) if hedge else 0.0       # gain of the SPY leg
    value = lambda s, p, px: p["n"] * (px if np.isfinite(px) else last_px[s].iloc[max(0, i - 1)]) / p["entry"]

    def cover(s, spy_px):
        nonlocal cash
        p = pos.pop(s)
        leg = spy(p, spy_px) / p["n"] - hedge * hedge_cost
        days = (C.index[i] - C.index[p["i0"]]).days
        ret = p["ret"] + leg - cost - borrow_fee * days / 365
        cash += p["n"] * ret
        trades.append({"symbol": s, "entry_date": str(C.index[p["i0"]].date()), "exit_date": str(C.index[i].date()), "w": round(p["w"], 4),
                       "ret": ret, "pnl": p["n"] * ret, "reason": p["reason"]})

    for i in range(start, len(C.index)):
        d, stopped = C.index[i], set()
        for s in [s for s, p in pos.items() if p["exit_i"] == i and p["reason"] == "stop_gap"]:
            cover(s, O["SPY"].iloc[i])
            stopped.add(s)
        now = {s: value(s, p, O[s].iloc[i]) for s, p in pos.items()}
        equity = cash + sum(p["n"] - now[s] + spy(p, O["SPY"].iloc[i]) for s, p in pos.items())
        room = gross - sum(now.values()) / equity
        for x in sorted(by_day.get(d, []), key=lambda x: (x.get("dist_hi60") or 0.0, x["symbol"])):
            s, w = x["symbol"], min(x["sizes"][book], room)
            path = trade_path(O, H, C, s, i, v["hold"], stop, v["stop_slip"])
            why = "held" if s in pos or s in stopped else "borrow" if x.get("easy_to_borrow") is False else "no_price" if path is None \
                else "room" if w < v["min_trade"] else None
            if why:
                skipped[why] += 1
                continue
            pos[s] = {"n": w * equity, "w": w, "i0": i, "spy": O["SPY"].iloc[i] if hedge else None, **path}
            room -= w
        for s in [s for s, p in pos.items() if p["exit_i"] == i]:
            cover(s, C["SPY"].iloc[i])
        curve.append(cash + sum(p["n"] - value(s, p, last_px[s].iloc[i]) + spy(p, C["SPY"].iloc[i]) for s, p in pos.items()))
    e = pd.Series([1.0] + curve)
    r = np.array([t["ret"] for t in trades])
    pct = lambda x: round(float(x) * 100, 2)
    return {"total_pct": pct(e.iloc[-1] - 1), "max_dd_pct": pct((e / e.cummax() - 1).min()), "worst_day_pct": pct(e.pct_change().min()) if curve else 0.0,
            "trades": len(r), "win_pct": pct((r > 0).mean()) if len(r) else None, "avg_pct": pct(r.mean()) if len(r) else None,
            "worst_trade_pct": pct(r.min()) if len(r) else None, "stops": sum(t["reason"].startswith("stop") for t in trades),
            "open": len(pos), "skipped": skipped, "curve": curve, "trade_list": trades}


# ------------------------------------------------------------------ daily record, called by s610_shadow.run
def borrow_status(api, symbol: str) -> dict:
    """What the broker says now. Alpaca keeps no history of this, so it has to be recorded every day."""
    try:
        a = api.asset(symbol)
    except Exception as exc:
        return {"easy_to_borrow": None, "borrow_error": type(exc).__name__}
    status = a.get("borrow_status")
    easy = status == "easy_to_borrow" if status is not None else a.get("easy_to_borrow")
    return {"shortable": a.get("shortable"), "borrow_status": status, "easy_to_borrow": bool(a.get("shortable") and easy)}


def plan_records(signals: list[dict], close: pd.DataFrame, today: pd.Timestamp, decided_at: pd.Timestamp, borrow) -> list[dict]:
    strong, out = spy_strong(close, today), []
    for s in signals:
        if s["rule"] != VARIANTS["base_rule"]:
            continue
        vol = daily_vol(close, today, s["symbol"])
        out.append({"kind": "risk_plan", "id": f"{s['symbol']}|{s['entry_date']}", "version": VARIANTS["version"], "variants_hash": VARIANTS_HASH,
                    "symbol": s["symbol"], "entry_date": s["entry_date"], "dist_hi60": s.get("dist_hi60"),
                    "decided_at": decided_at.isoformat(timespec="seconds"), "before_open": (decided_at.hour, decided_at.minute) < (9, 30),
                    "vol20": None if vol is None else round(vol, 5), "spy_strong": strong, "sizes": sizes(vol, strong), **borrow(s["symbol"])})
    return out


def outcome_record(plan: dict, O, H, C) -> dict | None:
    """Return of the trade under every stop rule, once its 5th session has closed."""
    d = pd.Timestamp(plan["entry_date"])
    if d not in C.index:
        return None
    i0, out = C.index.get_loc(d), {}
    if i0 + VARIANTS["hold"] > len(C.index):
        return None
    for stop in sorted({b.get("stop", 0) for b in VARIANTS["books"].values()}):
        p = trade_path(O, H, C, plan["symbol"], i0, VARIANTS["hold"], stop or None, VARIANTS["stop_slip"])
        if p is None:
            return None
        out[f"stop{round(stop * 100)}" if stop else "none"] = {"short_ret": round(p["ret"], 5), "exit_date": str(C.index[p["exit_i"]].date()), "reason": p["reason"]}
    return {"kind": "risk_outcome", "id": plan["id"], "exits": out}


def update(home, api, ledger_type, now, signals: list[dict], close: pd.DataFrame) -> dict:
    """Adds today's plans and finished outcomes to the risk ledger, then rebuilds every book from the plans."""
    now = pd.Timestamp(now)
    today = pd.Timestamp(now.date())
    led = ledger_type(home / "risk_ledger.jsonl")
    have = led.ids("risk_plan")
    fresh = [s for s in signals if f"{s['symbol']}|{s['entry_date']}" not in have]
    for rec in plan_records(fresh, close, today, now, lambda s: borrow_status(api, s)):
        led.append(rec)
    plans = [r for r in led.records if r["kind"] == "risk_plan" and r["variants_hash"] == VARIANTS_HASH]
    if not plans:
        return {"plans": 0}
    bars = api.bars(sorted({p["symbol"] for p in plans} | {"SPY"}), min(p["entry_date"] for p in plans))
    bars["date"] = pd.to_datetime(bars.date)
    final = (now.hour, now.minute) >= (16, 20)                # before that, today's bar can still change
    bars = bars[bars.date <= today] if final else bars[bars.date < today]
    O, H, C = (bars.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "close"))
    scored = led.ids("risk_outcome")
    for p in plans:
        rec = outcome_record(p, O, H, C) if p["id"] not in scored else None
        if rec:
            led.append({**rec, "scored_at": now.isoformat(timespec="seconds")})
    books = {b: {k: x for k, x in simulate(plans, b, O, H, C).items() if k not in ("curve", "trade_list")} for b in VARIANTS["books"]}
    return {"variants_hash": VARIANTS_HASH, "plans": len(plans), "scored": len(led.ids("risk_outcome")),
            "late_plans": sum(not p["before_open"] for p in plans), "borrow_unknown": sum(p["easy_to_borrow"] is None for p in plans), "books": books}
