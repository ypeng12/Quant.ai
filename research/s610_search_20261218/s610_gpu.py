#!/usr/bin/env python3
"""GPU evolutionary search over 610-centred trade rules (daily bars, entries at the open, overnight holds allowed).

A genome (all choices discrete):
  universe   minimum 20-day median dollar volume
  score      a*z(decayed FinBERT) - b*z(decayed 610 pred_gap) with half-life hl, or today's pred_gap; ranked per day
  fresh      require news this morning
  per side (short / long): score-rank threshold (or off), a price-run condition (feature, threshold), one extra filter
  hold       sessions; exit by time or a k x ATR stop
Fitness on DESIGN data only: entries 07-01..11-30, symbols with crc32 % 10 >= 3 (70%).
  cells = 5 months x 2 symbol groups; cell t = mean / std * sqrt(days) of the per-day average trade return;
  fitness = mean(cell t) - std(cell t); fewer than 25 design trades -> rejected.
HOLD-OUT (never used for selection): the other 30% of symbols (Jul-Nov) and every entry from 12-05 on.
"""
import argparse
import json
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd
import torch

UNI = [2e7, 1e8, 3e8, 1e9]
HL = [3, 5, 10, 20]
AW = [0.0, 0.5, 1.0]          # FinBERT weight
BW = [0.0, 0.5, 1.0]          # 610 pred_gap weight (contrarian)
QS = [0.02, 0.05, 0.10, 0.20, 0.30, 0.50, 1.01]     # rank threshold; 1.01 = side ignores the score
RUNF = ["run1", "run3", "run5", "run10", "run20", "hi20", "lo20"]
RUNT = [-1.0, 0.0, 0.03, 0.05, 0.10, 0.15, 0.20]    # threshold on |feature| in the side's fade direction; -1 = off
EXTRA = ["none", "earn_today", "earn_recent", "no_earn", "volr_hi", "story_same", "story_opp", "surprise_hi", "po_agree"]
HOLD = [1, 2, 3, 5, 7, 10, 15]
EXIT = ["time", "1.5", "3.0"]
SIDES = ["both", "short", "long"]
GENES = [len(UNI), len(HL), len(AW), len(BW), 2, len(SIDES),
         len(QS), len(RUNF), len(RUNT), len(EXTRA),        # short
         len(QS), len(RUNF), len(RUNT), len(EXTRA),        # long
         len(HOLD), len(EXIT), 2]                          # last: score = decayed (0) or today's pred_gap (1)
NG = len(GENES)


def load(path, dev):
    P = pd.read_parquet(path)
    P = P[P.date <= "2026-12-17"].reset_index(drop=True)
    z = lambda c: P.groupby("date")[c].transform(lambda x: (x - x.mean()) / (x.std() + 1e-12)).fillna(0)
    # score ranks within each universe: index [uni, hl, a, b] plus today's pred_gap per uni
    ranks = np.zeros((len(UNI), len(HL), len(AW), len(BW) + 1, len(P)), np.float32)
    for hi, hl in enumerate(HL):
        zf, zp = z(f"afb{hl}").values, z(f"apg{hl}").values
        for ai, a in enumerate(AW):
            for bi, b in enumerate(BW):
                s = a * zf - b * zp
                for ui, u in enumerate(UNI):
                    m = P.dv.values >= u
                    ranks[ui, hi, ai, bi] = pd.Series(np.where(m, s, np.nan)).groupby(P.date).rank(pct=True).fillna(.5).values
    for ui, u in enumerate(UNI):
        m = P.dv.values >= u
        ranks[ui, 0, 0, len(BW)] = pd.Series(np.where(m, -P.pg_today.fillna(0).values, np.nan)).groupby(P.date).rank(pct=True).fillna(.5).values
    po_rank = P.groupby("date").po_today.rank(pct=True).fillna(.5).values
    feats = np.stack([P[f].fillna(0).values for f in RUNF]).astype(np.float32)
    uni = np.stack([P.dv.values >= u for u in UNI])
    extra_s = np.stack([np.ones(len(P), bool), P.earn_today.values > 0, P.earn_recent.values > 0, (P.earn_today.values + P.earn_recent.values) == 0,
                        P.volr.fillna(0).values > 1.5, P.story5.fillna(0).values > .03, P.story5.fillna(0).values < -.03,
                        P.news_surprise.fillna(0).values > 2, po_rank <= .3])
    extra_l = extra_s.copy()
    extra_l[5], extra_l[6] = P.story5.fillna(0).values < -.03, P.story5.fillna(0).values > .03
    extra_l[8] = po_rank >= .7
    # outcomes [exit, hold, side(0 short,1 long)] in side-return units, 5 bp/side
    out = np.full((len(EXIT), len(HOLD), 2, len(P)), np.nan, np.float32)
    for hi, h in enumerate(HOLD):
        out[0, hi, 0] = -P[f"raw{h}"].values - .001
        out[0, hi, 1] = P[f"raw{h}"].values - .001
        for ei, k in ((1, 1.5), (2, 3.0)):
            out[ei, hi, 0] = P[f"stopS{h}_{k}"].values - .001
            out[ei, hi, 1] = P[f"stopL{h}_{k}"].values - .001
    days = np.sort(P.date.unique())
    day = np.searchsorted(days, P.date.values)
    grp = np.array([zlib.crc32(s.encode()) % 10 for s in P.symbol])
    g = np.where(grp < 3, 2, grp % 2)                 # 2 = held-out symbols, 0/1 = design groups
    month = pd.DatetimeIndex(days).month.values
    design_day = (days >= np.datetime64("2026-07-01")) & (days <= np.datetime64("2026-11-30"))
    new_day = days >= np.datetime64("2026-12-05")
    T = lambda x, dt=torch.float32: torch.tensor(x, dtype=dt, device=dev)
    return dict(P=P, ranks=T(ranks), feats=T(feats), uni=T(uni, torch.bool), xs=T(extra_s, torch.bool), xl=T(extra_l, torch.bool),
                fresh=T(P.fresh.values > 0, torch.bool), out=T(np.nan_to_num(out, nan=0.0)), outok=T(~np.isnan(out), torch.bool),
                day=T(day, torch.long), g=T(g, torch.long), month=T(month, torch.long), design_day=T(design_day, torch.bool),
                new_day=T(new_day, torch.bool), D=len(days), days=days)


def side_mask(K, gen, rk, side):
    """gen: [B, NG] long. side 0 = short (fade up-moves, low score rank), 1 = long."""
    o = 6 if side == 0 else 10
    q = torch.tensor(QS, device=rk.device)[gen[:, o]][:, None]
    m = (rk <= q) if side == 0 else (rk >= 1 - q)
    m = m | (q >= 1.0)
    f = K["feats"][gen[:, o + 1]]                                        # [B, N]
    thr = torch.tensor(RUNT, device=rk.device)[gen[:, o + 2]][:, None]
    rf = gen[:, o + 1][:, None]
    up_dir = torch.where(rf == RUNF.index("lo20"), f, f)                 # lo20 >= 0 always; hi20 <= 0 always
    if side == 0:      # short: the stock ran up (run >= thr) / near its 20d high (hi20 >= -thr) / far above its low (lo20 >= thr)
        pc = torch.where(rf == RUNF.index("hi20"), up_dir >= -thr, up_dir >= thr)
    else:              # long: the stock fell (run <= -thr) / far below its high (hi20 <= -thr) / near its low (lo20 <= thr)
        pc = torch.where(rf == RUNF.index("hi20"), up_dir <= -thr, torch.where(rf == RUNF.index("lo20"), up_dir <= thr, up_dir <= -thr))
    pc = pc | (thr < -0.5)
    x = (K["xs"] if side == 0 else K["xl"])[gen[:, o + 3]]
    return m & pc & x


def evaluate(K, gen):
    """gen [B, NG] -> per (genome, day, group) sum and count of trade returns."""
    B = gen.shape[0]
    ui, hi, ai, bi, fr, sd = (gen[:, i] for i in range(6))
    use_today = gen[:, 16] == 1
    bi_eff = torch.where(use_today, torch.full_like(bi, len(BW)), bi)
    hi_eff = torch.where(use_today, torch.zeros_like(hi), hi)
    ai_eff = torch.where(use_today, torch.zeros_like(ai), ai)
    rk = K["ranks"][ui, hi_eff, ai_eff, bi_eff]                                    # [B, N]
    base = K["uni"][ui] & (K["fresh"][None, :] | (fr[:, None] == 0))
    ms = side_mask(K, gen, rk, 0) & base & (sd[:, None] != 2)
    ml = side_mask(K, gen, rk, 1) & base & (sd[:, None] != 1)
    ex, ho = gen[:, 15], gen[:, 14]
    rs, rl = K["out"][ex, ho, 0], K["out"][ex, ho, 1]
    oks, okl = K["outok"][ex, ho, 0], K["outok"][ex, ho, 1]
    ms, ml = ms & oks, ml & okl
    ret = torch.where(ms, rs, 0.0) + torch.where(ml, rl, 0.0)
    cnt = ms.float() + ml.float()
    idx = (K["day"] * 3 + K["g"])[None, :].expand(B, -1)
    S = torch.zeros(B, K["D"] * 3, device=gen.device).scatter_add_(1, idx, ret)
    N = torch.zeros(B, K["D"] * 3, device=gen.device).scatter_add_(1, idx, cnt)
    return S.view(B, K["D"], 3), N.view(B, K["D"], 3)


def fitness(K, S, N):
    dd = K["design_day"]
    months = torch.unique(K["month"][dd])
    ts = []
    for m in months:
        dm = dd & (K["month"] == m)
        for g in (0, 1):
            s, n = S[:, dm, g], N[:, dm, g]
            has = n > 0
            mean_day = torch.where(has, s / n.clamp(min=1), 0.0)
            k = has.sum(1).float()
            mu = mean_day.sum(1) / k.clamp(min=1)
            var = ((mean_day - mu[:, None]) ** 2 * has).sum(1) / (k - 1).clamp(min=1)
            t = mu / (var.sqrt() + 1e-4) * k.sqrt()
            ts.append(torch.where(k >= 3, t, torch.full_like(t, -2.0)))
    T = torch.stack(ts, 1)
    ntr = N[:, dd, :2].sum((1, 2))
    f = T.mean(1) - T.std(1)
    return torch.where(ntr >= 25, f, torch.full_like(f, -9.0)), T, ntr


def holdout(K, S, N):
    dd, nd = K["design_day"], K["new_day"]
    res = {}
    for nm, (dmask, grps) in {"heldout_syms_JulNov": (dd, [2]), "new_Dec5_17": (nd, [0, 1, 2]), "design": (dd, [0, 1])}.items():
        s = S[:, dmask][:, :, grps].sum(2); n = N[:, dmask][:, :, grps].sum(2)
        res[nm + "_avg"] = (s.sum(1) / n.sum(1).clamp(min=1))
        res[nm + "_n"] = n.sum(1)
        has = n > 0
        md = torch.where(has, s / n.clamp(min=1), 0.0); k = has.sum(1).float()
        mu = md.sum(1) / k.clamp(min=1); var = ((md - mu[:, None]) ** 2 * has).sum(1) / (k - 1).clamp(min=1)
        res[nm + "_t"] = mu / (var.sqrt() + 1e-4) * k.sqrt()
    return res


def random_genomes(B, rng, dev):
    return torch.stack([torch.randint(0, g, (B,), generator=rng, device=dev) for g in GENES], 1)


def mutate(gen, rng, rate):
    B = gen.shape[0]
    m = torch.rand(gen.shape, generator=rng, device=gen.device) < rate
    r = random_genomes(B, rng, gen.device)
    return torch.where(m, r, gen)


def crossover(a, b, rng):
    m = torch.rand(a.shape, generator=rng, device=a.device) < .5
    return torch.where(m, a, b)


def decode(g):
    g = [int(x) for x in g]
    side = lambda o: {"q": QS[g[o]], "run": RUNF[g[o + 1]], "thr": RUNT[g[o + 2]], "extra": EXTRA[g[o + 3]]}
    return {"uni": UNI[g[0]], "hl": HL[g[1]], "a_finbert": AW[g[2]], "b_610": BW[g[3]], "fresh": bool(g[4]), "sides": SIDES[g[5]],
            "short": side(6), "long": side(10), "hold": HOLD[g[14]], "exit": EXIT[g[15]], "score": ["decayed", "today_pg"][g[16]]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", default="panel.parquet"); ap.add_argument("--gens", type=int, default=500)
    ap.add_argument("--pop", type=int, default=8192); ap.add_argument("--chunk", type=int, default=1024)
    ap.add_argument("--seed", type=int, default=1); ap.add_argument("--out", default="results")
    a = ap.parse_args()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    t0 = time.time()
    K = load(a.panel, dev)
    print(f"device {dev} | rows {len(K['P'])} days {K['D']} | load {time.time() - t0:.0f}s", flush=True)
    rng = torch.Generator(device=dev); rng.manual_seed(a.seed)
    pop = random_genomes(a.pop, rng, dev)
    seen = {}
    elite_n = a.pop // 8
    best_hist = []
    stall = 0
    for gen in range(1, a.gens + 1):
        fs = []
        for i in range(0, a.pop, a.chunk):
            S, N = evaluate(K, pop[i:i + a.chunk])
            f, _, _ = fitness(K, S, N)
            fs.append(f)
        f = torch.cat(fs)
        for gg, ff in zip(pop.tolist(), f.tolist()):
            seen[tuple(gg)] = ff
        order = torch.argsort(f, descending=True)
        elite = pop[order[:elite_n]]
        best = float(f[order[0]])
        if best_hist and best <= max(best_hist) + 1e-6:
            stall += 1
        else:
            stall = 0
        best_hist.append(best)
        if gen % 10 == 0 or gen == 1:
            print(f"gen {gen:4d} | unique {len(seen):8d} | best {best:+.3f} | elite median {float(f[order[elite_n // 2]]):+.3f} | {time.time() - t0:.0f}s", flush=True)
        # next generation: elites, crossovers + mutations, immigrants (more when stalled)
        imm = a.pop // 4 if stall >= 15 else a.pop // 16
        if stall >= 15:
            stall = 0
        pa = elite[torch.randint(0, elite_n, (a.pop - elite_n - imm,), generator=rng, device=dev)]
        pb = elite[torch.randint(0, elite_n, (a.pop - elite_n - imm,), generator=rng, device=dev)]
        kids = mutate(crossover(pa, pb, rng), rng, rate=0.08)
        pop = torch.cat([elite, kids, random_genomes(imm, rng, dev)])
    # final: top 500 unique by design fitness -> hold-out
    top = sorted(seen.items(), key=lambda kv: -kv[1])[:500]
    G = torch.tensor([list(k) for k, _ in top], device=dev)
    rows = []
    for i in range(0, len(G), a.chunk):
        S, N = evaluate(K, G[i:i + a.chunk])
        f, T, ntr = fitness(K, S, N)
        h = holdout(K, S, N)
        for j in range(len(f)):
            rows.append({"genome": G[i + j].tolist(), "fitness": float(f[j]), "design_trades": float(ntr[j]),
                         **{k: float(v[j]) for k, v in h.items()}, "cfg": decode(G[i + j].tolist())})
    out = Path(a.out); out.mkdir(exist_ok=True)
    (out / f"top_seed{a.seed}.json").write_text(json.dumps(rows))
    R = pd.DataFrame(rows)
    print(f"\nunique genomes evaluated {len(seen)} | top-500 rank corr fitness vs held-out-symbol t {R.fitness.corr(R.heldout_syms_JulNov_t, method='spearman'):+.2f} "
          f"vs Dec5-17 t {R.fitness.corr(R.new_Dec5_17_t, method='spearman'):+.2f}")
    for k in (10, 50, 500):
        r = R.head(k)
        print(f"top {k:3d}: held-out symbols avg/trade median {r.heldout_syms_JulNov_avg.median() * 100:+.2f}% (positive {(r.heldout_syms_JulNov_avg > 0).mean() * 100:.0f}%) | "
              f"Dec5-17 avg median {r.new_Dec5_17_avg.median() * 100:+.2f}% (positive {(r.new_Dec5_17_avg > 0).mean() * 100:.0f}%)")
    for r in rows[:5]:
        print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if k != "genome"}))


if __name__ == "__main__":
    main()
