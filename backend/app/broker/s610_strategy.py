"""610 news-hype fade, rule S10R, on the Paper account (strategy s610_s10r_v1).

Research: research/s610_search_20261218/ (replay_shadow.py, alloc_study.py, make_dashboard.py).

Signals are computed inside the app by app/broker/s610_live.py (same rule as the local shadow job
app/research/s610_shadow.py), once per session after the 09:25 ET news cut.

Rule S10R: liquid stock (>= $300M/day), news this morning, 610 hype rank >= 0.5, beat SPY by >= 10% over 3 sessions,
no earnings in 5 sessions, previous close >= 7% below the 60-session high -> short, cover at the close of the
5th session. Money management (alloc_study.py, chosen on Jul-Sep 2026, held on Jun and Oct-Dec): 20% of equity per
trade, total short exposure <= 100% of equity; when money is short, the stock farthest below its 60-day high first.

Execution contract:
- new shorts only on the signal session and only before ENTRY_DEADLINE; a missed signal is skipped, never chased
- a held short keeps its shares until the last EXIT_MINUTES of the 5th session counted from its entry fill
  (entry date = the broker's latest filled sell for that symbol), then it is covered
- anything else is closed: longs, shorts entered before GO_LIVE (older strategies), shorts without a known entry
- v2 only: 10% per trade, SPY is held long against the shorts (see CONFIGS), and a name that cannot be borrowed gives its room to the
  next signal. Everything else is v1.
- if today's signals are not available (history still warming, data error), nothing new is opened and held shorts
  follow their own exit dates
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from datetime import date

import pandas as pd

from app.broker.gap_continuation import AlpacaData, NY

RULE = "S10R"
HOLD = 5                 # sessions, entry session included
PER_TRADE = 0.20         # of equity
GROSS = 1.00             # total short exposure, of equity
MIN_TRADE = 0.02
ENTRY_DEADLINE = (10, 30)   # ET
EXIT_MINUTES = 10           # before the close of the 5th session
COST_BPS = 5.0
GO_LIVE = "2026-12-21"      # first session of S10R on Paper; older shorts are not ours
HEDGE_SYMBOL = "SPY"
HEDGE_BAND = 0.10           # the SPY position is changed only when it is this far from its target


@dataclass(frozen=True)
class Config:
    hedge: float = 0.0          # dollars long SPY per dollar short
    per_trade: float = PER_TRADE
    refill: bool = False        # check the borrow before sharing out the room, not after


# Chosen with QUANT_STRATEGY. v2 (2026-12-31): the signal picks stocks that lag the market, but a short alone also bets
# against the market. 70% is what fits next to 100% short within the account's 70% position limit and its margin.
# 10% per trade: on ten years of prices, 20% lost most of the account to a few squeezes (long_hedge.py).
CONFIGS = {"s610_s10r_v1": Config(), "s610_s10r_v2": Config(hedge=0.70, per_trade=0.10, refill=True)}


@lru_cache(maxsize=16)
def _sessions_around(day: date) -> tuple:
    import exchange_calendars as xcals
    cal = xcals.get_calendar("XNYS", start=pd.Timestamp(day) - pd.Timedelta(days=40), end=pd.Timestamp(day) + pd.Timedelta(days=10))
    return tuple(d.date().isoformat() for d in cal.sessions)


def trading_sessions(day: date, back: int = 15, forward: int = 0) -> list:
    s = list(_sessions_around(day))
    i = s.index(day.isoformat()) if day.isoformat() in s else len([x for x in s if x < day.isoformat()])
    return s[max(0, i - back):i + 1 + forward]


def plan(today_signals, sessions: list, today: str, held: dict, entry_dates: dict, can_enter: bool, exiting_now: bool,
         go_live: str = GO_LIVE, hedged: bool = False, per_trade: float = PER_TRADE) -> tuple[dict, dict]:
    """Pure decision. today_signals: today's signal dicts (None = not available); sessions: trading days up to today
    (enough to cover HOLD); held: {symbol: signed weight now}; entry_dates: {symbol: 'YYYY-MM-DD' of the entry fill}.
    Returns ({symbol: target weight; 'keep' for a held short that stays}, notes). hedged: a long in HEDGE_SYMBOL is ours
    and is sized by hedge_shares, not here."""
    i = sessions.index(today)
    out, notes = {}, {"exits": [], "kept": [], "closed_unmatched": [], "entered": [], "skipped": []}
    for sym, w in held.items():
        if hedged and sym == HEDGE_SYMBOL and w > 0:
            continue
        e = entry_dates.get(sym)
        if w >= 0 or not e or e < go_live:
            out[sym] = 0.0
            notes["closed_unmatched"].append(sym)
            continue
        last = (sessions.index(e) if e in sessions else -HOLD) + HOLD - 1     # index of the 5th session
        if i > last or (i == last and exiting_now):
            out[sym] = 0.0
            notes["exits"].append(sym)
        else:
            out[sym] = "keep"
            notes["kept"].append(sym)
    room = GROSS - sum(-w for s, w in held.items() if out.get(s) == "keep")
    new = sorted((x for x in (today_signals or []) if x.get("rule") == RULE and x["symbol"] not in held),
                 key=lambda x: (x.get("dist_hi60") if x.get("dist_hi60") is not None else 0.0, x["symbol"]))
    for x in new:
        n = min(per_trade, room)
        if not can_enter or exiting_now or n < MIN_TRADE or today < go_live:
            notes["skipped"].append(x["symbol"])
            continue
        out[x["symbol"]] = -round(n, 4)
        room -= n
        notes["entered"].append(x["symbol"])
    return out, notes


def hedge_shares(ratio: float, short_value: float, price: float | None, held: int) -> int:
    """SPY shares to hold long against shorts worth `short_value` (positive dollars). Small differences are left alone.
    Without a price the position stays as it is, unless there is nothing left to hedge."""
    if ratio <= 0 or short_value <= 0:
        return 0
    if not price or price <= 0:
        return max(0, held)
    want = int(ratio * short_value / price)
    return held if held > 0 and want > 0 and abs(held - want) <= HEDGE_BAND * want else want


def borrow_block(asset) -> str | None:
    """Why this asset may not be shorted now, or None when it may. Anything unknown counts as not shortable.

    Alpaca reports `borrow_status`; the older `easy_to_borrow` flag is deprecated and disappears from alpaca-py, so it
    is read only when `borrow_status` is missing. A hard-to-borrow name needs a paid locate, which we never request."""
    get = (lambda k: asset.get(k)) if isinstance(asset, dict) else (lambda k: getattr(asset, k, None))
    if get("tradable") is False:
        return "not_tradable"
    if get("shortable") is not True:
        return "not_shortable"
    status = get("borrow_status")
    if status is not None:
        status = str(getattr(status, "value", status)).split(".")[-1].lower()
        return None if status == "easy_to_borrow" else "hard_to_borrow"
    return None if get("easy_to_borrow") is True else "hard_to_borrow"


class S610Strategy:
    cost_bps = COST_BPS

    def __init__(self, key, secret, name: str = "s610_s10r_v1"):
        self.name, self.config = name, CONFIGS[name]
        self.gross_limit = GROSS * (1 + self.config.hedge)
        self.symbol_limit = max(self.config.per_trade, GROSS * self.config.hedge)    # the SPY leg is one position
        from app.broker.s610_live import S610Live
        from app.broker.s610_watch import NewsWatch
        self.data = AlpacaData(key, secret)
        self.live = S610Live(key, secret)
        self.live.start_warmup()
        self.watch = NewsWatch(self.live)          # website view only, never used for orders
        self.status = {"state": "waiting"}

    def prepare(self, now: pd.Timestamp) -> dict:
        """Called while the market is closed: keeps the history warm and computes today's signals at 09:26 ET."""
        if self.live.status.get("state") not in ("ready", "warming"):
            self.live.start_warmup()
        try:
            sigs = self.live.signals(now.to_pydatetime())
        except Exception as exc:
            return {**self.live.status, "signal_error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        return {**self.live.status, "today_s10r": None if sigs is None else [x["symbol"] for x in sigs if x.get("rule") == RULE]}

    def latest_prices(self, symbols) -> dict:
        out = {}
        for i in range(0, len(symbols), 100):
            if symbols[i:i + 100]:
                d = self.data.get("/v2/stocks/trades/latest", {"symbols": ",".join(symbols[i:i + 100]), "feed": "iex"})
                out.update({s: float(t["p"]) for s, t in (d.get("trades") or {}).items()})
        return out

    def weights(self, now: pd.Timestamp, close: pd.Timestamp, held: dict, entry_dates: dict, blocked=None) -> dict:
        """blocked(symbol): why a new short is not possible, or None. Used only when the config refills the room."""
        et = now.tz_convert(NY)
        today = et.date()
        sessions = trading_sessions(today, back=HOLD + 5)
        try:
            sigs, err = self.live.signals(now.to_pydatetime()), None
        except Exception as exc:         # held shorts still follow their exit dates
            sigs, err = None, f"{type(exc).__name__}: {str(exc)[:200]}"
        can_enter = (et.hour, et.minute) < ENTRY_DEADLINE
        exiting = now >= close - pd.Timedelta(minutes=EXIT_MINUTES)
        usable, no_borrow = sigs, {}
        if self.config.refill and blocked and sigs and can_enter and not exiting:
            no_borrow = {x["symbol"]: why for x in sigs if x.get("rule") == RULE and x["symbol"] not in held and (why := blocked(x["symbol"]))}
            usable = [x for x in sigs if x["symbol"] not in no_borrow]
        out, notes = plan(usable, sessions, today.isoformat(), held, entry_dates, can_enter, exiting, hedged=self.config.hedge > 0, per_trade=self.config.per_trade)
        if no_borrow:
            notes.update(not_shortable=sorted(no_borrow), borrow_blocked=no_borrow)
        self.status = {"state": "holding" if any(v == "keep" or (isinstance(v, float) and v < 0) for v in out.values()) else "flat",
                       "session": today.isoformat(), "rule": RULE, "go_live": GO_LIVE,
                       "signals_ready": sigs is not None, "signal_error": err,
                       "today_signals": [x["symbol"] for x in (sigs or []) if x.get("rule") == RULE],
                       "today_signals_detail": [x for x in (sigs or []) if x.get("rule") == RULE],
                       "entry_dates": {s: entry_dates.get(s) for s in held}, "engine": dict(self.live.status), **notes}
        return out
