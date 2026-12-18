#!/usr/bin/env python3
"""Events for 2025-01..now from news_all.parquet + adjusted SIP daily bars (long_daily), same make_events as the 610 study."""
import pandas as pd
from pathlib import Path
from build_events import make_events, DATA

bars = pd.read_parquet(Path.home() / "QuantLocal/long_daily/daily.parquet")
bars = bars[bars.date >= "2024-09-01"]
news = pd.read_parquet(DATA / "news_all.parquet")
df = make_events(news, bars, require_label=False)
df = df[df.session >= "2025-01-02"].reset_index(drop=True)
df.to_parquet(DATA / "events_all.parquet", index=False)
df[["text"]].assign(head=df.text.str.split(" \\| ").str[-1].str.split(". ").str[0].str[:200]).to_parquet(DATA / "events_all_text.parquet", index=False)
print("events", len(df), "sessions", df.session.nunique(), df.session.min(), df.session.max(), "labels", int(df.y.notna().sum()))
