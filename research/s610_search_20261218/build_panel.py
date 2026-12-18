#!/usr/bin/env python3
"""610 walk-forward on all 2026-04-29..12-17 overnight-news events, then the daily panel the signal search runs on.
610: ridge on MiniLM embeddings, monthly walk-forward (train only on earlier sessions) -> pred_gap, pred_oc.
Panel rows: (session, stock) for liquid stocks (>= $20M/day, price >= $5) with news in the last 20 sessions.
Every feature is known before the open of the session; outcomes are entries at that open.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "news_alpha_20261206"))
from diagnose import walk_forward  # noqa: E402

Q = Path.home() / "QuantLocal"
D = Q / "news_alpha_data"
OUT = Q / "s610_search"
OUT.mkdir(exist_ok=True)

ev = pd.read_parquet(D / "events_all.parquet")
emb = np.load(D / "emb_all.npy")
fbp = np.load(D / "finbert_all.npy")
bars = pd.read_parquet(Q / "long_daily/daily.parquet")
bars = bars[bars.date >= "2025-12-01"]
spy = bars[bars.symbol == "SPY"].set_index("date")
spy_gap = spy.open / spy.close.shift(1) - 1
ev["L_gap"] = ev.gap - ev.session.map(spy_gap)
ev["L_oc"] = ev.y
ev["pred_gap"] = walk_forward(ev, emb, "L_gap", ("text",))
ev["pred_oc"] = walk_forward(ev, emb, "L_oc", ("text",))
ev["finbert"] = fbp[:, 0] - fbp[:, 1]
ev[["symbol", "session", "pred_gap", "pred_oc", "finbert", "n_items", "news_surprise", "L_gap", "L_oc"]].to_parquet(OUT / "preds610.parquet")
t = ev[ev.pred_gap.notna()]
ic = t.groupby("session").apply(lambda g: g.pred_gap.rank().corr(g.L_gap.rank()) if len(g) > 20 else np.nan).dropna()
print(f"610 walk-forward: scored from {t.session.min()} | IC(pred_gap, opening gap) mean {ic.mean():+.3f} t {ic.mean() / ic.std() * len(ic) ** .5:+.1f} "
      f"| Dec 5+ only {ic[ic.index >= '2026-12-05'].mean():+.3f} ({(ic.index >= '2026-12-05').sum()} sessions)")

# ---- daily panel
bars["date"] = pd.to_datetime(bars.date)
P = {k: bars.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("open", "high", "low", "close", "volume")}
C, O, H, L, V = P["close"], P["open"].reindex_like(P["close"]), P["high"].reindex_like(P["close"]), P["low"].reindex_like(P["close"]), P["volume"].reindex_like(P["close"])
sc, so = C["SPY"], O["SPY"]
idx = C.index
dv = (C * V).rolling(20, min_periods=10).median().shift(1)
rel = lambda k: ((C / C.shift(k) - 1).sub(sc / sc.shift(k) - 1, axis=0)).shift(1)          # known before today's open
feat = {f"run{k}": rel(k) for k in (1, 3, 5, 10, 20)}
tr = np.maximum(H - L, np.maximum((H - C.shift()).abs(), (L - C.shift()).abs()))
feat["atr"] = (tr.rolling(14).mean() / C).shift(1)
feat["vol20"] = C.pct_change().rolling(20).std().shift(1)
feat["hi20"] = (C / C.rolling(20).max() - 1).shift(1)
feat["lo20"] = (C / C.rolling(20).min() - 1).shift(1)
feat["volr"] = (V / V.rolling(20).mean()).shift(1)
feat["dv"] = dv
pr = pd.read_parquet(OUT / "preds610.parquet")
pr["session"] = pd.to_datetime(pr.session)
piv = lambda c: pr.pivot_table(index="session", columns="symbol", values=c).reindex(index=idx, columns=C.columns)
PG, PO, FB, NI, NS = (piv(c) for c in ("pred_gap", "pred_oc", "finbert", "n_items", "news_surprise"))
fresh = PG.notna()
act = fresh.rolling(20, min_periods=1).sum() > 0
ok = act & (C.shift(1) >= 5) & (dv >= 2e7) & (idx >= "2026-07-01")[:, None]
std_pg, std_fb = np.nanstd(PG.values), np.nanstd(FB.values)
for hl in (3, 5, 10, 20):
    feat[f"apg{hl}"] = (PG.fillna(0) / std_pg).ewm(halflife=hl, adjust=False).mean()
    feat[f"afb{hl}"] = (FB.fillna(0) / std_fb).ewm(halflife=hl, adjust=False).mean()
feat["pg_today"], feat["po_today"], feat["fb_today"] = PG, PO, FB
feat["n_items"], feat["news_surprise"] = NI, NS
feat["fresh"] = fresh.astype(float)
# earnings: own 8-K 2.02 reaction within the last 0..5 sessions (0 = today's open reacts)
f = pd.read_parquet(Q / "earn_history/earn_8k202.parquet")
tt = pd.to_datetime(f.acceptanceDateTime, utc=True).dt.tz_convert("America/New_York")
f["react"] = pd.to_datetime(np.where((tt.dt.hour * 60 + tt.dt.minute) >= 570, (tt + pd.Timedelta(days=1)).dt.normalize(), tt.dt.normalize())).tz_localize(None)
E = pd.DataFrame(0.0, index=idx, columns=C.columns)
for r in f[f.symbol.isin(C.columns)].itertuples():
    i = idx.searchsorted(r.react)
    if i < len(idx):
        E.iat[i, C.columns.get_loc(r.symbol)] = 1
feat["earn_today"] = E
feat["earn_recent"] = E.shift(1).rolling(5, min_periods=1).max()
# story (point-in-time cluster) 5-day move vs SPY
lab = pd.read_parquet(Path(__file__).resolve().parents[1] / "move_diagnosis_20261218" / "story_labels.parquet").reindex(index=idx, columns=C.columns).ffill()
r5 = feat["run5"]
feat["story5"] = pd.DataFrame({dt: r5.loc[dt].groupby(lab.loc[dt]).transform("mean") for dt in idx}).T.reindex(index=idx, columns=C.columns)
# outcomes: short/long from today's open, exit at close of session t+h-1, market-relative and raw; with k-ATR stops on the daily high/low
rows = np.argwhere(ok.values)
ii, jj = rows[:, 0], rows[:, 1]
panel = pd.DataFrame({"date": idx[ii], "symbol": C.columns[jj]})
for k, v in feat.items():
    panel[k] = v.values[ii, jj]
Cv, Ov, Hv, Lv = C.values, O.values, H.values, L.values
HOLD = (1, 2, 3, 5, 7, 10, 15)
n = len(idx)
for h in HOLD:
    ex = np.minimum(ii + h - 1, n - 1)
    valid = (ii + h - 1) < n
    raw = Cv[ex, jj] / Ov[ii, jj] - 1
    mk = sc.values[ex] / so.values[ii] - 1
    panel[f"raw{h}"] = np.where(valid, raw, np.nan)
    panel[f"rel{h}"] = np.where(valid, raw - mk, np.nan)
    a = panel.atr.values
    for kk in (1.5, 3.0):      # stop kk x ATR against the position, first touch on the daily low (long) / high (short)
        for side, nm in ((1, "L"), (-1, "S")):
            out = np.where(valid, side * raw, np.nan)
            done = np.zeros(len(ii), bool)
            for j in range(h):
                k_ = np.minimum(ii + j, n - 1)
                lvl = Ov[ii, jj] * (1 - side * kk * a)
                touched = (Lv[k_, jj] <= lvl) if side > 0 else (Hv[k_, jj] >= lvl)
                hit = touched & ~done & valid
                out = np.where(hit, -kk * a, out)
                done |= hit
            panel[f"stop{nm}{h}_{kk}"] = out          # side return (positive = profit), raw (not market-relative)
panel = panel[[c for c in panel.columns if not c.startswith("_hit")]]
panel.to_parquet(OUT / "panel.parquet")
print("panel rows", len(panel), "days", panel.date.nunique(), "names", panel.symbol.nunique(), "cols", panel.shape[1])
