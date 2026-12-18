#!/usr/bin/env python3
"""Round 3 (= round 2 + two K-line / resistance conditions, and optional option-market conditions).
Round 2: short-only GPU evolutionary search around the 610 hype-fade, with richer exits, and an honest
rolling-origin test of the SEARCH ITSELF.

Genome (discrete):
  uni, hl, a (FinBERT weight), b (610 weight), score type (decayed / today's pred_gap), q (hype-rank cut), fresh,
  two price conditions (feature, threshold), two extra filters, entry (open / close), hold, stop (x ATR), target (x ATR)
Fitness: cells = months x 2 symbol groups; t-stat of the per-day average trade; fitness = mean(t) - std(t).

--mode design : train on design symbols (crc32 % 10 >= 3) Jul-Nov, report held-out symbols and Dec 5+.
--mode roll --test YYYY-MM : train on ALL symbols with entries from Jul 1 to 10 sessions before the test month
                             (embargo, so no training trade's exit reaches into it); report the top genomes' trades in
                             the test month. Repeating for Sep, Oct, Nov, Dec gives the walk-forward result of the search.
"""
import argparse
import json
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd
import torch

UNI = [1e8, 3e8, 1e9]
HL = [3, 5, 10, 20]
AW = [0.0, 0.5, 1.0]
BW = [0.0, 0.5, 1.0]
QS = [0.10, 0.20, 0.30, 0.50, 0.70, 1.01]          # keep stocks whose hype rank >= 1 - q; 1.01 = off
RUNF = ["run1", "run3", "run5", "run10", "run20", "hi20", "lo20"]
RUNT = [-1.0, 0.0, 0.03, 0.05, 0.10, 0.15, 0.20, 0.30]
EXTRA = ["none", "earn_today", "earn_recent", "no_earn", "volr_hi", "volr_lo", "story_same", "story_opp",
         "surprise_hi", "po_agree", "gap_up", "gap_dn", "atr_hi", "atr_lo"]
ENTRY = [0, 1]
HOLD = [1, 2, 3, 4, 5, 7, 10]
STOP = [0.0, 1.0, 1.5, 2.0, 3.0]
TP = [0.0, 1.0, 2.0, 3.0]
# K-line conditions: (feature, thresholds); direction 0 = keep feature <= thr, 1 = keep >= thr
KF = [("none", [0]), ("dist_hi60", [-.3, -.2, -.12, -.07, -.03]), ("dist_hi120", [-.4, -.25, -.15, -.08, -.03]),
      ("ma20", [-.02, .03, .06, .1, .15]), ("ma50", [-.02, .03, .07, .12, .2]), ("wick", [.1, .2, .3, .45, .6]),
      ("clv", [.2, .4, .6, .75, .9]), ("streak", [1, 2, 3, 4, 5]), ("volsurge", [.7, .9, 1.2, 1.6, 2.5]),
      ("rsi", [40, 50, 57, 65, 75])]
OF = [("pc_vol", [.3, .5, .7, 1.0, 1.5]), ("opt_surge", [.7, 1.0, 1.5, 2.5, 4.0]), ("otm_call_share", [.03, .06, .1, .15, .25]),
      ("short_call_share", [.1, .2, .3, .45, .6]), ("call_usd_surge", [.7, 1.0, 1.5, 2.5, 4.0]), ("iv", [.3, .45, .6, .8, 1.1]),
      ("skew", [-.02, .02, .05, .1, .2]), ("iv_chg", [-.1, -.03, 0, .03, .1])]
USE_OPT = False
GENES = [len(UNI), len(HL), len(AW), len(BW), 2, len(QS), 2,
         len(RUNF), len(RUNT), len(RUNF), len(RUNT), len(EXTRA), len(EXTRA),
         len(ENTRY), len(HOLD), len(STOP), len(TP),
         len(KF), 2, 5, len(KF), 2, 5]
COST = 0.001


def load(path, dev, mode, test):
    P = pd.read_parquet(path)
    P = P[P.date <= "2026-12-17"].reset_index(drop=True)
    z = lambda c: P.groupby("date")[c].transform(lambda x: (x - x.mean()) / (x.std() + 1e-12)).fillna(0)
    ranks = np.zeros((len(UNI), len(HL), len(AW), len(BW) + 1, len(P)), np.float32)
    for hi, hl in enumerate(HL):
        zf, zp = z(f"afb{hl}").values, z(f"apg{hl}").values
        for ai, a in enumerate(AW):
            for bi, b in enumerate(BW):
                s = b * zp - a * zf                       # high = hyped (610 high, FinBERT low weight subtracts)
                for ui, u in enumerate(UNI):
                    m = P.dv.values >= u
                    ranks[ui, hi, ai, bi] = pd.Series(np.where(m, s, np.nan)).groupby(P.date).rank(pct=True).fillna(.5).values
    for ui, u in enumerate(UNI):
        m = P.dv.values >= u
        ranks[ui, 0, 0, len(BW)] = pd.Series(np.where(m, P.pg_today.fillna(-9).values, np.nan)).groupby(P.date).rank(pct=True).fillna(.5).values
    po_rank = P.groupby("date").po_today.rank(pct=True).fillna(.5).values
    feats = np.stack([P[f].fillna(0).values for f in RUNF]).astype(np.float32)
    uni = np.stack([P.dv.values >= u for u in UNI])
    et, er = P.earn_today.values > 0, P.earn_recent.values > 0
    st, gp, at, vr = P.story5.fillna(0).values, P.gap_rel.fillna(0).values, P.atr.fillna(0).values, P.volr.fillna(1).values
    extra = np.stack([np.ones(len(P), bool), et, er, ~(et | er), vr > 1.5, vr < 0.8, st > .03, st < -.03,
                      P.news_surprise.fillna(0).values > 2, po_rank <= .3, gp > .01, gp < -.01, at > .04, at < .025])
    feats_k = list(KF) + (list(OF) if USE_OPT else [])
    kmask = np.ones((len(feats_k), 2, 5, len(P)), bool)
    for fi, (nm, grid) in enumerate(feats_k):
        if nm == "none":
            continue
        v = P[nm].values.astype(float)
        for ti in range(5):
            thr = grid[min(ti, len(grid) - 1)]
            kmask[fi, 0, ti] = np.nan_to_num(v, nan=np.inf) <= thr      # missing -> fails a <= test
            kmask[fi, 1, ti] = np.nan_to_num(v, nan=-np.inf) >= thr     # and a >= test
    keys = [(e, h, s, t) for e in ENTRY for h in HOLD for s in STOP for t in TP]
    out = np.stack([P[f"S_e{e}_h{h}_s{s}_t{t}"].values for e, h, s, t in keys]).astype(np.float32) - COST
    days = np.sort(P.date.unique())
    day = np.searchsorted(days, P.date.values)
    month = pd.DatetimeIndex(days).month.values
    crc = np.array([zlib.crc32(s.encode()) % 10 for s in P.symbol])
    if mode == "design":
        g = np.where(crc < 3, 2, crc % 2)
        train_day = (days >= np.datetime64("2026-07-01")) & (days <= np.datetime64("2026-11-30"))
        test_day = days >= np.datetime64("2026-12-05")
    else:
        g = crc % 2
        t0 = np.datetime64(test + "-01")
        first = np.searchsorted(days, t0)
        train_day = (days >= np.datetime64("2026-07-01")) & (np.arange(len(days)) < first - 10)
        test_day = (days >= t0) & (pd.DatetimeIndex(days).to_period("M") == pd.Period(test))
    T = lambda x, dt=torch.float32: torch.tensor(x, dtype=dt, device=dev)
    return dict(P=P, kmask=T(kmask, torch.bool), ranks=T(ranks), feats=T(feats), uni=T(uni, torch.bool), x=T(extra, torch.bool),
                fresh=T(P.fresh.values > 0, torch.bool), out=T(np.nan_to_num(out, nan=0.0)), outok=T(~np.isnan(out), torch.bool),
                day=T(day, torch.long), g=T(g, torch.long), month=T(month, torch.long), train_day=T(train_day, torch.bool),
                test_day=T(test_day, torch.bool), D=len(days), days=days, keys=keys)


def okey(gen):
    return ((gen[:, 13] * len(HOLD) + gen[:, 14]) * len(STOP) + gen[:, 15]) * len(TP) + gen[:, 16]


def masks(K, gen):
    ui, hi, ai, bi, sc, qi, fr = (gen[:, i] for i in range(7))
    today = sc == 1
    rk = K["ranks"][ui, torch.where(today, 0 * hi, hi), torch.where(today, 0 * ai, ai), torch.where(today, torch.full_like(bi, len(BW)), bi)]
    q = torch.tensor(QS, device=rk.device)[qi][:, None]
    m = (rk >= 1 - q) | (q >= 1.0)
    m &= K["uni"][ui] & (K["fresh"][None, :] | (fr[:, None] == 0))
    for o in (7, 9):
        rf = gen[:, o][:, None]
        f = K["feats"][gen[:, o]]
        thr = torch.tensor(RUNT, device=rk.device)[gen[:, o + 1]][:, None]
        pc = torch.where(rf == RUNF.index("hi20"), f >= -thr, f >= thr) | (thr < -0.5)
        m &= pc
    m &= K["x"][gen[:, 11]] & K["x"][gen[:, 12]]
    m &= K["kmask"][gen[:, 17], gen[:, 18], gen[:, 19]] & K["kmask"][gen[:, 20], gen[:, 21], gen[:, 22]]
    k = okey(gen)
    m &= K["outok"][k]
    return m, K["out"][k]


def evaluate(K, gen):
    B = gen.shape[0]
    m, r = masks(K, gen)
    ret = torch.where(m, r, 0.0)
    idx = (K["day"] * 3 + K["g"])[None, :].expand(B, -1)
    S = torch.zeros(B, K["D"] * 3, device=gen.device).scatter_add_(1, idx, ret)
    N = torch.zeros(B, K["D"] * 3, device=gen.device).scatter_add_(1, idx, m.float())
    return S.view(B, K["D"], 3), N.view(B, K["D"], 3)


def tstat(s, n):
    has = n > 0
    md = torch.where(has, s / n.clamp(min=1), 0.0)
    k = has.sum(1).float()
    mu = md.sum(1) / k.clamp(min=1)
    var = ((md - mu[:, None]) ** 2 * has).sum(1) / (k - 1).clamp(min=1)
    return mu / (var.sqrt() + 1e-4) * k.sqrt(), k


def fitness(K, S, N, min_tr):
    dd = K["train_day"]
    ts = []
    for mth in torch.unique(K["month"][dd]):
        dm = dd & (K["month"] == mth)
        for g in (0, 1):
            t, k = tstat(S[:, dm, g], N[:, dm, g])
            ts.append(torch.where(k >= 3, t, torch.full_like(t, -2.0)))
    T = torch.stack(ts, 1)
    ntr = N[:, dd, :2].sum((1, 2))
    f = T.mean(1) - T.std(1)
    return torch.where(ntr >= min_tr, f, torch.full_like(f, -9.0)), ntr


def rand(B, rng, dev):
    return torch.stack([torch.randint(0, g, (B,), generator=rng, device=dev) for g in GENES], 1)


def decode(g):
    g = [int(x) for x in g]
    return {"uni": UNI[g[0]], "hl": HL[g[1]], "a_finbert": AW[g[2]], "b_610": BW[g[3]], "score": ["decayed", "today_pg"][g[4]],
            "hype_q": QS[g[5]], "fresh": bool(g[6]), "cond1": [RUNF[g[7]], RUNT[g[8]]], "cond2": [RUNF[g[9]], RUNT[g[10]]],
            "extra": [EXTRA[g[11]], EXTRA[g[12]]], "entry": ["open", "close"][ENTRY[g[13]]], "hold": HOLD[g[14]],
            "stop_atr": STOP[g[15]], "tp_atr": TP[g[16]], "k1": kdesc(g[17], g[18], g[19]), "k2": kdesc(g[20], g[21], g[22])}


def kdesc(fi, di, ti):
    F = list(KF) + (list(OF) if USE_OPT else [])
    nm, grid = F[fi]
    return "none" if nm == "none" else f"{nm} {'<=' if di == 0 else '>='} {grid[min(ti, len(grid) - 1)]}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", default="panel_short_k.parquet"); ap.add_argument("--gens", type=int, default=400)
    ap.add_argument("--pop", type=int, default=8192); ap.add_argument("--chunk", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=1); ap.add_argument("--out", default="results2")
    ap.add_argument("--mode", default="design"); ap.add_argument("--test", default="2026-12")
    ap.add_argument("--top", type=int, default=200); ap.add_argument("--opt", action="store_true")
    a = ap.parse_args()
    global USE_OPT
    if a.opt:
        USE_OPT = True
        GENES[17] = GENES[20] = len(KF) + len(OF)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    t0 = time.time()
    K = load(a.panel, dev, a.mode, a.test)
    ntrain_m = int(torch.unique(K["month"][K["train_day"]]).numel())
    min_tr = 10 * ntrain_m
    print(f"{a.mode} {a.test if a.mode == 'roll' else ''} seed {a.seed} | device {dev} | rows {len(K['P'])} | train days {int(K['train_day'].sum())} "
          f"test days {int(K['test_day'].sum())} | load {time.time() - t0:.0f}s", flush=True)
    rng = torch.Generator(device=dev); rng.manual_seed(a.seed)
    pop = rand(a.pop, rng, dev)
    seen, best_hist, stall, elite_n = {}, [], 0, a.pop // 8
    for gen in range(1, a.gens + 1):
        f = torch.cat([fitness(K, *evaluate(K, pop[i:i + a.chunk]), min_tr)[0] for i in range(0, a.pop, a.chunk)])
        for gg, ff in zip(pop.tolist(), f.tolist()):
            seen[tuple(gg)] = ff
        order = torch.argsort(f, descending=True)
        elite = pop[order[:elite_n]]
        best = float(f[order[0]])
        stall = stall + 1 if best_hist and best <= max(best_hist) + 1e-6 else 0
        best_hist.append(best)
        if gen % 25 == 0 or gen == 1:
            print(f"gen {gen:4d} | unique {len(seen):8d} | best {best:+.3f} | {time.time() - t0:.0f}s", flush=True)
        imm = a.pop // 4 if stall >= 15 else a.pop // 16
        stall = 0 if stall >= 15 else stall
        nk = a.pop - elite_n - imm
        pa = elite[torch.randint(0, elite_n, (nk,), generator=rng, device=dev)]
        pb = elite[torch.randint(0, elite_n, (nk,), generator=rng, device=dev)]
        kids = torch.where(torch.rand(pa.shape, generator=rng, device=dev) < .5, pa, pb)
        kids = torch.where(torch.rand(kids.shape, generator=rng, device=dev) < .08, rand(nk, rng, dev), kids)
        pop = torch.cat([elite, kids, rand(imm, rng, dev)])
    top = sorted(seen.items(), key=lambda kv: -kv[1])[:a.top]
    G = torch.tensor([list(k) for k, _ in top], device=dev)
    rows, trades = [], []
    P = K["P"]
    for i in range(0, len(G), a.chunk):
        g = G[i:i + a.chunk]
        S, N = evaluate(K, g)
        f, ntr = fitness(K, S, N, min_tr)
        m, r = masks(K, g)
        for j in range(len(g)):
            rank = i + j
            sel = (m[j] & K["test_day"][K["day"]]) | (m[j] & (K["g"] == 2) & K["train_day"][K["day"]]) if a.mode == "design" else (m[j] & K["test_day"][K["day"]])
            ix = torch.nonzero(sel).flatten().cpu().numpy()
            rr = r[j][ix].cpu().numpy()
            cfg = decode(g[j].tolist())
            rows.append({"rank": rank, "genome": g[j].tolist(), "fitness": float(f[j]), "train_trades": float(ntr[j]),
                         "test_n": len(ix), "test_avg": float(rr.mean()) if len(ix) else None, "cfg": cfg})
            if rank < 50:
                trades.append(pd.DataFrame({"rank": rank, "row": ix, "date": P.date.values[ix], "symbol": P.symbol.values[ix],
                                            "ret": rr, "hold": cfg["hold"], "entry": cfg["entry"]}))
    out = Path(a.out); out.mkdir(exist_ok=True)
    tag = ("opt_" if a.opt else "k_") + f"{a.mode}_{a.test if a.mode == 'roll' else 'all'}_s{a.seed}"
    (out / f"top_{tag}.json").write_text(json.dumps(rows))
    pd.concat(trades).to_parquet(out / f"trades_{tag}.parquet")
    R = pd.DataFrame(rows)
    print(f"unique {len(seen)} | done {time.time() - t0:.0f}s")
    for k in (1, 10, 50):
        r = R.head(k)
        print(f"top {k:3d}: test avg/trade median {np.nanmedian(r.test_avg.astype(float)) * 100:+.2f}% | positive {(r.test_avg.astype(float) > 0).mean() * 100:.0f}% | test n median {r.test_n.median():.0f}")
    for r in rows[:3]:
        print(json.dumps({k: r[k] for k in ("fitness", "train_trades", "test_n", "test_avg", "cfg")}))


if __name__ == "__main__":
    main()
