"""Pool the 8 GPU searches. Pre-committed choice (made before looking): the ENSEMBLE of each seed's best rule by DESIGN fitness.
Trades of the ensemble = union of the 8 rules' trades (same stock, day and side counted once).
Capital: 20% per trade, at most 5 open at once (scaled down when more), P&L booked at exit. % of capital."""
import json
import collections
import numpy as np
import pandas as pd
import torch
from pathlib import Path
import s610_gpu as G

R = Path.home() / "QuantLocal/s610_search/results"
K = G.load(Path.home() / "QuantLocal/s610_search/panel.parquet", "cpu")
P = K["P"]
seeds = []
for f in sorted(R.glob("top_seed*.json")):
    rows = json.loads(f.read_text())
    seeds.append((f.stem, rows))
print("per seed best (by design fitness):")
for nm, rows in seeds:
    b = rows[0]; c = b["cfg"]
    print(f"  {nm}: fit {b['fitness']:+.2f} | design {b['design_avg'] * 100:+.2f}%/trade n{b['design_n']:.0f} | held-out syms {b['heldout_syms_JulNov_avg'] * 100:+.2f}% n{b['heldout_syms_JulNov_n']:.0f} "
          f"| Dec5-17 {b['new_Dec5_17_avg'] * 100:+.2f}% n{b['new_Dec5_17_n']:.0f} | uni {c['uni']:.0e} b610 {c['b_610']} aFB {c['a_finbert']} fresh {c['fresh']} {c['sides']} "
          f"S[q{c['short']['q']} {c['short']['run']}>{c['short']['thr']} {c['short']['extra']}] L[q{c['long']['q']} {c['long']['run']} {c['long']['thr']} {c['long']['extra']}] hold {c['hold']} {c['exit']} {c['score']}")
cnt = collections.Counter()
for nm, rows in seeds:
    for r in rows[:50]:
        c = r["cfg"]
        cnt.update([f"uni={c['uni']:.0e}", f"b610={c['b_610']}", f"aFB={c['a_finbert']}", f"fresh={c['fresh']}", f"sides={c['sides']}", f"hold={c['hold']}",
                    f"S.run={c['short']['run']}", f"L.run={c['long']['run']}", f"score={c['score']}"])
print("\nmost common choices among each seed's top 50 (400 rules):")
print("  " + ", ".join(f"{k} {v}" for k, v in cnt.most_common(22)))


def trades_of(genome):
    g = torch.tensor([genome])
    ui, hi, ai, bi, fr, sd = (g[:, i] for i in range(6))
    use_today = g[:, 16] == 1
    bi_e = torch.where(use_today, torch.full_like(bi, len(G.BW)), bi)
    rk = K["ranks"][ui, torch.where(use_today, 0 * hi, hi), torch.where(use_today, 0 * ai, ai), bi_e]
    base = K["uni"][ui] & (K["fresh"][None, :] | (fr[:, None] == 0))
    ms = (G.side_mask(K, g, rk, 0) & base & (sd[:, None] != 2) & K["outok"][g[:, 15], g[:, 14], 0])[0].numpy()
    ml = (G.side_mask(K, g, rk, 1) & base & (sd[:, None] != 1) & K["outok"][g[:, 15], g[:, 14], 1])[0].numpy()
    h = G.HOLD[genome[14]]
    out = []
    for m, side, s in ((ms, -1, 0), (ml, 1, 1)):
        rets = K["out"][genome[15], genome[14], s].numpy()
        ix = np.where(m)[0]
        out.append(pd.DataFrame({"row": ix, "side": side, "ret": rets[ix], "hold": h}))
    return pd.concat(out)


T = pd.concat([trades_of(rows[0]["genome"]) for _, rows in seeds]).drop_duplicates(["row", "side"])
T["date"] = P.date.values[T.row]; T["symbol"] = P.symbol.values[T.row]
T["held_sym"] = K["g"].numpy()[T.row] == 2
days = np.sort(P.date.unique()); dix = {d: i for i, d in enumerate(days)}
T["exit_date"] = days[np.minimum(np.searchsorted(days, T.date.values) + T.hold.values - 1, len(days) - 1)]
T.to_parquet(R / "ensemble_trades.parquet")


def capital(t, start, end):
    t = t[(t.date >= np.datetime64(start)) & (t.date <= np.datetime64(end))].sort_values("date")
    if t.empty:
        return None
    open_at = t.groupby("date").size()
    live = pd.Series(0.0, index=days)
    for r in t.itertuples():
        live[(days >= r.date) & (days <= r.exit_date)] += 1
    scale = np.minimum(1, 5 / live.reindex(t.date).values)
    pnl = pd.Series(0.2 * t.ret.values * scale, index=t.exit_date.values).groupby(level=0).sum().reindex(days).fillna(0)
    pnl = pnl[(pnl.index >= np.datetime64(start))]
    e = (1 + pnl).cumprod()
    mon = (1 + pnl).groupby(pd.DatetimeIndex(pnl.index).to_period("M")).prod() - 1
    return e.iloc[-1] - 1, (e / e.cummax() - 1).min(), mon, len(t), (t.ret > 0).mean(), t.ret.mean()


print(f"\nENSEMBLE of the 8 seed-best rules: {len(T)} trades")
for nm, sub, a, b in (("design symbols, Jul-Nov", T[~T.held_sym], "2026-07-01", "2026-11-30"),
                      ("HELD-OUT symbols, Jul-Nov", T[T.held_sym], "2026-07-01", "2026-11-30"),
                      ("all symbols, Jul-Nov", T, "2026-07-01", "2026-11-30"),
                      ("NEW Dec 5-17 entries (exits by 12/17)", T, "2026-12-05", "2026-12-17")):
    r = capital(sub, a, b)
    if r is None:
        print(f"  {nm}: no trades"); continue
    tot, dd, mon, n, win, avg = r
    print(f"  {nm:38s} trades {n:4d} win {win * 100:3.0f}% avg {avg * 100:+.2f}% | capital {tot * 100:+6.1f}% maxDD {dd * 100:5.1f}% | months " + " ".join(f"{v * 100:+.1f}" for v in mon.values))
print("\nNEW Dec 5-17 trades:")
print(T[T.date >= np.datetime64("2026-12-05")].assign(ret=lambda x: (x.ret * 100).round(2))[["date", "symbol", "side", "hold", "exit_date", "ret"]].sort_values("date").to_string(index=False))
