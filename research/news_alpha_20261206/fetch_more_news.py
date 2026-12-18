#!/usr/bin/env python3
"""Extend the overnight-news file (prev close 16:00 -> 09:25 ET, per session) to 2025-01..2026-04 and 2026-12-05..today.
Same layout and cache folder as fetch.py news; already-cached sessions are skipped."""
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pandas as pd

import fetch

fetch.FIRST, fetch.LAST = "2025-01-02", date.today().isoformat()
client = fetch.Client(per_minute=190)
days = fetch.sessions(client)
pairs = [(days[i - 1], days[i]) for i in range(1, len(days)) if days[i].isoformat() >= fetch.FIRST and days[i] <= date.today()]
part = fetch.OUT / "news_parts"
todo = [p for p in pairs if not (part / f"{p[1].isoformat()}.parquet").exists()]
print(f"{len(pairs) - len(todo)} cached, {len(todo)} to fetch", flush=True)


def one(p):
    rows = fetch.fetch_window(client, *p)
    pd.DataFrame(rows).to_parquet(part / f"{p[1].isoformat()}.parquet", index=False)
    return len(rows)


with ThreadPoolExecutor(4) as pool:
    for i, n in enumerate(pool.map(one, todo), 1):
        if i % 20 == 0:
            print(f"{i}/{len(todo)} sessions", flush=True)
df = pd.concat([pd.read_parquet(f) for f in sorted(part.glob("*.parquet"))], ignore_index=True).drop_duplicates(["session", "id"])
df.to_parquet(fetch.OUT / "news_all.parquet", index=False)
print("news items", len(df), "sessions", df.session.nunique(), df.session.min(), df.session.max())
