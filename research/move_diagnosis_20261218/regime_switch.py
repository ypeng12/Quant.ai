#!/usr/bin/env python3
"""Follow or fade? Story momentum and story shocks flip sign between 2025 (trend) and the recent half (chop).
Switch: trade the base strategy times the sign of its own trailing P&L (last N rebalances), known before each trade.
Base strategies (rebalance every 5 sessions): story momentum look 5 / 20 / 60 (long 3 strongest, short 3 weakest).
Also: the switch driven by the 20-day story momentum's trailing P&L applied to every base (one shared regime gauge).
"""
import numpy as np
import pandas as pd
from pathlib import Path
import sector_patterns_core as K

H, S0 = K.H, K.S0
base = {look: K.portfolio(lambda i, l=look: K.w_mom(i, 3, l), 5) for look in (5, 20, 60)}


def stats(s, w):
    z = s[(s.index >= (H if w == "test" else S0)) & ((s.index < H) if w == "first" else True)]
    if len(z) < 8:
        return "n/a"
    e = (1 + z).prod() - 1
    return f"days {len(z):3d} total {e * 100:+6.1f}% t {z.mean() / (z.std() + 1e-12) * np.sqrt(len(z)):+.1f}"


print("base strategies:")
for look, s in base.items():
    print(f"  momentum look {look:2d}: first {stats(s, 'first')} | test {stats(s, 'test')}")
print("\nswitch on own trailing P&L (sign of the sum of the last N rebalances):")
for look, s in base.items():
    for N in (3, 6, 12):
        sig = np.sign(s.rolling(N).sum().shift(1))
        sw = (s * sig).dropna()
        print(f"  look {look:2d} N {N:2d}: first {stats(sw, 'first')} | test {stats(sw, 'test')}")
print("\nshared gauge (20-day momentum's trailing P&L) applied to each base:")
for N in (3, 6, 12):
    g = np.sign(base[20].rolling(N).sum().shift(1))
    for look, s in base.items():
        sw = (s * g.reindex(s.index)).dropna()
        print(f"  gauge N {N:2d} -> look {look:2d}: first {stats(sw, 'first')} | test {stats(sw, 'test')}")
