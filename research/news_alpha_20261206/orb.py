#!/usr/bin/env python3
"""Semantic in-play selection + 5-minute opening range breakout, 2026 minute bars.

Selection (09:25, walk-forward, no look-ahead): rank news stocks by a model of
abnormal move size |open-to-close| / vol20 fit only on earlier months.
Trading: opening range = 09:30-09:35. Stop entry at OR high (long) / OR low
(short), first trigger wins, one trade per stock. Stop loss 10% of ATR14 from
entry. Risk 1% of equity per trade, gross capped at 4x equity across the day's
names. Exit at stop or 15:58. Pessimistic fills: 5 bp slippage on entry and stop;
if entry and stop are both inside the same 1-minute bar, the stop is taken.

    python3 orb.py fetch   # 1-minute bars for the candidates
    python3 orb.py run     # backtest + orb_results.json
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
sys.path.insert(0, str(HERE))

import os
EQUITY, RISK, MAX_LEV, SLIP, ATR_FRAC = 45_000.0, 0.01, 4.0, 0.0005, 0.10
STOP_MODE = os.getenv("ORB_STOP", "atr")          # atr | range (opposite side of opening range)
AMBIGUOUS = os.getenv("ORB_AMBIGUOUS", "worst")   # worst | best (bound on intrabar ordering)
TAG = os.getenv("ORB_TAG", "")
TOP, CANDIDATES = 10, 40


def scores():
    path = DATA / "orb_scores.parquet"
    if path.exists():
        return pd.read_parquet(path)
    import warnings
    warnings.filterwarnings("ignore")
    from diagnose import walk_forward
    df = pd.read_parquet(DATA / "events.parquet")
    emb = np.load(DATA / "emb.npy")
    df["abn_mag"] = df.oc.abs() / df.vol20
    df["s_both"] = walk_forward(df, emb, "abn_mag", ("price", "text"))
    df["s_price"] = walk_forward(df, emb, "abn_mag", ("price",))
    rng = np.random.default_rng(0)
    df["s_random"] = rng.random(len(df))
    out = df[df.s_both.notna()][["session", "symbol", "s_both", "s_price", "s_random", "prev_close", "adv20"]]
    out.to_parquet(path, index=False)
    return out


def atr14():
    b = pd.read_parquet(DATA / "bars.parquet").sort_values(["symbol", "date"])
    pc = b.groupby("symbol").close.shift(1)
    tr = np.maximum(b.high - b.low, np.maximum((b.high - pc).abs(), (b.low - pc).abs()))
    b["atr14"] = tr.groupby(b.symbol).transform(lambda x: x.shift(1).rolling(14, min_periods=10).mean())
    return b[["symbol", "date", "atr14"]].rename(columns={"date": "session"})


def candidates():
    s = scores()
    picks = set()
    for col in ("s_both", "s_price", "s_random"):
        top = s.sort_values(col, ascending=False).groupby("session").head(CANDIDATES)
        picks |= set(zip(top.session, top.symbol))
    return sorted(picks)


def fetch():
    from fetch import Client
    client = Client()
    out = DATA / "minute_parts"
    out.mkdir(exist_ok=True)
    by_day = {}
    for d, sym in candidates():
        by_day.setdefault(d, []).append(sym)
    for i, (d, syms) in enumerate(sorted(by_day.items()), 1):
        f = out / f"{d}.parquet"
        if f.exists():
            continue
        rows = []
        for j in range(0, len(syms), 50):
            params = {"symbols": ",".join(syms[j:j + 50]), "timeframe": "1Min",
                      "start": f"{d}T13:00:00Z", "end": f"{d}T21:05:00Z",
                      "adjustment": "raw", "feed": "sip", "limit": 10000}
            token = None
            while True:
                if token:
                    params["page_token"] = token
                data = client.get("https://data.alpaca.markets/v2/stocks/bars", params)
                for sym, bs in (data.get("bars") or {}).items():
                    rows += [(sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bs]
                token = data.get("next_page_token")
                if not token:
                    break
        pd.DataFrame(rows, columns=["symbol", "t", "o", "h", "l", "c", "v"]).to_parquet(f, index=False)
        if i % 10 == 0:
            print(f"{i}/{len(by_day)} days", flush=True)


def trade(bars, atr):
    """One stock-day. bars: 1-minute rows, ET timestamps, regular session only."""
    orw = bars[bars.et < "09:35"]
    rest = bars[(bars.et >= "09:35") & (bars.et < "15:58")]
    if len(orw) < 3 or rest.empty or not np.isfinite(atr) or atr <= 0:
        return None
    hi, lo = orw.h.max(), orw.l.min()
    side = None
    for k, r in enumerate(rest.itertuples()):
        up, down = r.h >= hi, r.l <= lo
        if up and down:  # ambiguous bar: assume the worse outcome, a stopped long
            side, entry_i = 1, k
            break
        if up or down:
            side, entry_i = (1 if up else -1), k
            break
    if side is None:
        return None
    trig = hi if side == 1 else lo
    entry_bar = rest.iloc[entry_i]
    entry = max(trig, entry_bar.o) if side == 1 else min(trig, entry_bar.o)  # gap through = worse fill
    entry *= 1 + SLIP * side
    if STOP_MODE == "range":
        stop = lo if side == 1 else hi
        stop_dist = abs(entry - stop)
    else:
        stop_dist = ATR_FRAC * atr
        stop = entry - side * stop_dist
    if stop_dist <= 0:
        return None
    # Stop inside the entry bar counts as hit (pessimistic).
    hit_same = ((entry_bar.l <= stop) if side == 1 else (entry_bar.h >= stop)) and AMBIGUOUS == "worst"
    exit_px, how = None, "close"
    if hit_same:
        exit_px, how = stop, "stop"
    else:
        for r in rest.iloc[entry_i + 1:].itertuples():
            if (side == 1 and r.l <= stop) or (side == -1 and r.h >= stop):
                exit_px = min(stop, r.o) if side == 1 else max(stop, r.o)
                how = "stop"
                break
    if exit_px is None:
        last = bars[bars.et < "15:59"]
        exit_px = last.c.iloc[-1]
    exit_px *= 1 - SLIP * side
    return {"side": side, "entry": entry, "exit": exit_px, "stop_dist": stop_dist, "how": how,
            "ret_r": side * (exit_px - entry) / stop_dist}


def run():
    s = scores().merge(atr14(), on=["symbol", "session"], how="left")
    parts = {}
    for f in sorted((DATA / "minute_parts").glob("*.parquet")):
        m = pd.read_parquet(f)
        if m.empty:
            continue
        ts = pd.to_datetime(m.t, utc=True).dt.tz_convert("America/New_York")
        m["et"] = ts.dt.strftime("%H:%M")
        m = m[(m.et >= "09:30") & (m.et < "16:00")]
        parts[f.stem] = {sym: g for sym, g in m.groupby("symbol")}
    results, daily_all = {}, {}
    for col in ("s_both", "s_price", "s_random"):
        trades = []
        for d, g in s.groupby("session"):
            if d not in parts:
                continue
            for r in g.sort_values(col, ascending=False).head(TOP).itertuples():
                bars = parts[d].get(r.symbol)
                if bars is None:
                    continue
                t = trade(bars, r.atr14)
                if t:
                    t.update(session=d, symbol=r.symbol)
                    trades.append(t)
        tr = pd.DataFrame(trades)
        # Size: risk 1% equity per trade; scale down the day if gross > 4x equity.
        tr["shares"] = (EQUITY * RISK / tr.stop_dist).round()
        tr["notional"] = tr.shares * tr.entry
        scale = (MAX_LEV * EQUITY / tr.groupby("session").notional.transform("sum")).clip(upper=1.0)
        tr["shares"] = (tr.shares * scale).round()
        tr["pnl"] = tr.shares * tr.side * (tr.exit - tr.entry)
        tr.to_csv(DATA / f"orb_trades{TAG}_{col}.csv", index=False)
        daily = tr.groupby("session").pnl.sum()
        daily = daily.reindex(sorted(parts), fill_value=0.0)
        daily_all[col] = daily
        eq = daily.cumsum()
        results[col] = {
            "days": int(len(daily)), "trades": int(len(tr)),
            "per_day": round(daily.mean(), 1), "median_day": round(daily.median(), 1),
            "total": round(daily.sum(), 0),
            "t_stat": round(daily.mean() / daily.std() * np.sqrt(len(daily)), 2),
            "sharpe": round(daily.mean() / daily.std() * np.sqrt(252), 2),
            "win_days": round((daily > 0).mean(), 3),
            "days_over_1k": int((daily > 1000).sum()), "days_over_2k": int((daily > 2000).sum()),
            "days_below_minus_1k": int((daily < -1000).sum()),
            "best_day": round(daily.max(), 0), "worst_day": round(daily.min(), 0),
            "max_drawdown": round((eq.cummax() - eq).max(), 0),
            "trade_win_rate": round((tr.pnl > 0).mean(), 3),
            "avg_R": round(tr.ret_r.mean(), 3),
            "stopped_share": round((tr.how == "stop").mean(), 3),
            "monthly": daily.groupby(daily.index.str[:7]).sum().round(0).to_dict(),
        }
    diff = daily_all["s_both"] - daily_all["s_price"]
    results["semantic_minus_price_per_day"] = {"mean": round(diff.mean(), 1),
                                               "t_stat": round(diff.mean() / diff.std() * np.sqrt(len(diff)), 2)}
    (HERE / f"orb_results{TAG}.json").write_text(json.dumps(results, indent=1))
    pd.DataFrame(daily_all).to_csv(DATA / f"orb_daily{TAG}.csv")
    for k, v in results.items():
        print(k, v)


if __name__ == "__main__":
    {"fetch": fetch, "run": run, "scores": scores}[sys.argv[1]]()
