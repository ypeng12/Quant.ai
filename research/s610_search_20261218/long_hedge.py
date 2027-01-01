#!/usr/bin/env python3
"""v1 (no hedge) against v2 (70% SPY hedge) on 2017 to 2026 daily prices. Runs on GitHub Actions, without private data.

Price part of S10R at its live thresholds: $300M a day, at least 10% ahead of SPY in three sessions, at least 7% below the
60-session high, price of at least $5, no earnings release (SEC 8-K item 2.02) in the last 5 sessions. There is no news or
sentiment condition, so this tests the market risk of the strategy, not its whole edge.
Stocks: today's US listings above $2B, prices from Yahoo. Companies that disappeared are missing.

First run, 2026-12-31: v2 beat v1 on all four tests below, and both lost most of the account. Being better than v1 is not
enough, so a fifth test was added after that run: 5. a positive total return. The same run showed size to matter most, so
the sizes of the plan (10%, 15%, by volatility) are compared with the hedge on.

v2 passes when all hold at the live thresholds over the whole period (1 to 4 written down before the first run):
  1. higher Sharpe ratio than v1          2. smaller maximum drawdown than v1
  3. higher total return than v1          4. higher return than v1 in more than half of the years when SPY rose
Usage: python long_hedge.py OUT_DIR [CACHE_DIR]"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from hedge_check import V, price_rule, rk
from app.research import s610_shadow as sh

OUT, CACHE = Path(sys.argv[1]), Path(sys.argv[2] if len(sys.argv) > 2 else sys.argv[1])
LISTS = "https://raw.githubusercontent.com/rreichel3/US-Stock-Symbols/main/{0}/{0}_full_tickers.json"
START = "2017-06-01"
BOOKS = {"v1": {"cap": .2}, "v2": {"cap": .2, "hedge": .7}, "v1 stop15": {"cap": .2, "stop": .15},
         "v2 15%": {"cap": .15, "hedge": .7}, "v2 10%": {"cap": .1, "hedge": .7}, "v2 5%": {"cap": .05, "hedge": .7},
         "v2 vol": {"cap": .2, "hedge": .7, "vol": True}, "v2 10% vol": {"cap": .1, "hedge": .7, "vol": True},
         "v2 10% stop30": {"cap": .1, "hedge": .7, "stop": .3}}


def universe():
    rows = [x for e in ("nasdaq", "nyse", "amex") for x in requests.get(LISTS.format(e), timeout=60).json()]
    bad = ("warrant", "preferred", "depositary shares each", "notes due", " unit", " rights")
    keep = {x["symbol"].strip().replace("/", "-") for x in rows if float(x["marketCap"] or 0) > 2e9 and "^" not in x["symbol"]
            and not any(b in x["name"].lower() for b in bad)}
    return sorted(keep)


def prices():
    p = CACHE / "daily.parquet"
    if p.exists():
        return pd.read_parquet(p)
    import yfinance as yf
    names, parts = universe() + ["SPY"], []
    todo = names
    for attempt in range(3):                      # names that failed are asked again
        for k in range(0, len(todo), 100):
            d = yf.download(todo[k:k + 100], start="2017-01-01", auto_adjust=True, group_by="ticker", threads=8, progress=False)
            if len(d):
                d = d.stack(level=0, future_stack=True).rename_axis(["date", "symbol"]).dropna(subset=["Close"]).reset_index()
                parts.append(d[["date", "symbol", "Open", "High", "Low", "Close", "Volume"]])
            time.sleep(1)
        got = set().union(*(x.symbol for x in parts)) if parts else set()
        todo = [s for s in names if s not in got]
        print(f"prices: {len(got)} of {len(names)} names after try {attempt + 1}", flush=True)
        if len(todo) < 30:
            break
        time.sleep(30)
    b = pd.concat(parts)
    b.columns = [str(c).lower() for c in b.columns]
    CACHE.mkdir(parents=True, exist_ok=True)
    b.to_parquet(p, index=False)
    return b


def earnings(symbols, days):
    """True on the reaction session of an earnings release and the 5 sessions after it."""
    p = CACHE / "earnings.json"
    seen = json.loads(p.read_text()) if p.exists() else {}
    cik = {v["ticker"]: int(v["cik_str"]) for v in sh._sec("https://www.sec.gov/files/company_tickers.json").values()}
    for s in symbols:
        if s in seen or s not in cik:
            continue
        try:
            f = sh._sec(f"https://data.sec.gov/submissions/CIK{cik[s]:010d}.json")["filings"]
            parts = [f["recent"]] + [sh._sec("https://data.sec.gov/submissions/" + x["name"]) for x in f["files"] if x["filingTo"] >= "2017-01-01"]
            seen[s] = [t for r in parts for form, items, t in zip(r["form"], r["items"], r["acceptanceDateTime"]) if form.startswith("8-K") and "2.02" in (items or "")]
        except Exception as exc:
            print("no filings for", s, type(exc).__name__)
    p.write_text(json.dumps(seen))
    E = pd.DataFrame(False, index=days, columns=symbols)
    for s, times in seen.items():
        for t in times if s in E else []:
            r = sh.reaction_day(pd.Timestamp(t).to_pydatetime(), days)
            if r is not None and r >= days[0]:
                i = days.get_loc(r)
                E.iloc[i:i + 6, E.columns.get_loc(s)] = True
    print(f"earnings dates for {sum(bool(v) for v in seen.values())} of {len(symbols)} names", flush=True)
    return E


def run(plans, O, H, C):
    """Daily equity of every book, and its statistics."""
    V["books"], curves, rows = BOOKS, {}, {}
    vol = C.pct_change(fill_method=None).rolling(V["vol_lookback"]).std().shift(1)
    plans = [{**p, "sizes": rk.sizes(float(vol.at[pd.Timestamp(p["entry_date"]), p["symbol"]]) or None, None, V)} for p in plans]
    for name, b in BOOKS.items():
        x = rk.simulate(plans, name, O, H, C, v=V)
        e = pd.Series(x["curve"], index=C.index[-len(x["curve"]):])
        r, m = e.pct_change().dropna(), C["SPY"].pct_change()
        curves[name] = e
        rows[name] = {k: x[k] for k in ("total_pct", "max_dd_pct", "worst_day_pct", "trades", "win_pct", "avg_pct", "worst_trade_pct", "stops")}
        rows[name].update(sharpe=round(r.mean() / r.std() * 252 ** .5, 2), beta=round(float(np.polyfit(m.reindex(r.index), r, 1)[0]), 2))
        if name == "v2":
            print("largest losses:", sorted(((round(t["ret"], 2), t["symbol"], t["entry_date"]) for t in x["trade_list"]))[:15], flush=True)
    return pd.DataFrame(curves), pd.DataFrame(rows).T


def signals_by_period(plans, O, C):
    """Mean return of every signal on its own (not the account), short alone and against SPY."""
    rows = []
    for p in plans:
        i = C.index.get_loc(pd.Timestamp(p["entry_date"]))
        o, c = O[p["symbol"]].iloc[i], C[p["symbol"]].iloc[i + 4]
        rows.append((C.index[i], 1 - c / o - rk.COST, C["SPY"].iloc[i + 4] / O["SPY"].iloc[i] - 1))
    T = pd.DataFrame(rows, columns=["date", "short", "spy"]).dropna()
    T["vs_spy"] = T.short + T.spy
    T["period"] = T.date.dt.year.astype(str)
    T.loc[T.date >= "2026-06-01", "period"] = "2026 Jun-Dec"
    T.loc[(T.date >= "2026-01-01") & (T.date < "2026-06-01"), "period"] = "2026 Jan-May"
    g = T.groupby("period")
    return pd.DataFrame({"signals": g.size(), "win_pct": g.short.agg(lambda x: (x > 0).mean() * 100), "short_mean": g.short.mean() * 100,
                         "short_median": g.short.median() * 100, "vs_spy_mean": g.vs_spy.mean() * 100}).round(2)


def by_year(E, spy):
    last = E.groupby(E.index.year).last()
    y = (last / last.shift(1).fillna(1.0) - 1) * 100
    s = spy.groupby(spy.index.year).last().pct_change() * 100
    return y.assign(SPY=s.reindex(y.index)).round(1)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    b = prices()
    b["date"] = pd.to_datetime(b.date).dt.tz_localize(None)
    O, H, C, W = (b.pivot_table(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "close", "volume"))
    live = C["SPY"].notna()
    O, H, C, W = (x[live] for x in (O, H, C, W))
    print(f"{C.shape[1]} names, {C.index[0].date()} to {C.index[-1].date()}")
    wide = price_rule((O, H, C, W), .05, 1e8, START)
    E = earnings(sorted({p["symbol"] for p in wide}), C.index)
    text = [f"# v1 against v2, price rule, {START} to {C.index[-1].date()}, {C.shape[1]} names"]
    for title, run3, dv in (("LIVE thresholds (10%, $300M)", .10, 3e8), ("10%, $100M", .10, 1e8), ("5%, $300M", .05, 3e8)):
        plans = price_rule((O, H, C, W), run3, dv, START, E)
        curve, stats = run(plans, O, H, C)
        year = by_year(curve, C["SPY"])
        text += [f"\n## {title}: {len(plans)} signals\n", "```", stats.to_string(), "", year.to_string(), "", signals_by_period(plans, O, C).to_string(), "```"]
        if title.startswith("LIVE"):
            up = year[year.SPY > 0]
            tests = {"higher Sharpe": stats.sharpe["v2"] > stats.sharpe["v1"], "smaller max drawdown": stats.max_dd_pct["v2"] > stats.max_dd_pct["v1"],
                     "higher total return": stats.total_pct["v2"] > stats.total_pct["v1"],
                     "positive total return": stats.total_pct["v2"] > 0,
                     "better in most years when SPY rose": (up["v2"] > up["v1"]).mean() > .5}
            text += ["", *(f"- {'PASS' if ok else 'FAIL'}: {k}" for k, ok in tests.items()), f"\nRESULT: {'PASS' if all(tests.values()) else 'FAIL'}"]
            curve.round(5).to_csv(OUT / "live_thresholds_equity.csv")
    (OUT / "report.md").write_text("\n".join(text) + "\n")
    print("\n".join(text))
