---
license: cc-by-4.0
language:
- en
tags:
- finance
- stocks
- volatility
- news
- forecasting
pretty_name: US In-Play Stocks — Daily Pre-Open Forecast and Scorecard
---

# US In-Play Stocks: daily pre-open forecast with a public scorecard

Every US trading day at about 09:26 ET, we rank the liquid US stocks that had company-specific news
overnight by how **abnormally large** their move today is likely to be. After the close, we score the
forecast against what happened. Every forecast is kept, so the track record cannot be cherry-picked.

**What it predicts:** the size of today's open-to-close move relative to the stock's own recent
volatility, `|close/open − 1| / σ20`.
**What it does not predict:** direction. In our tests, neither the news text nor price features
predicted up versus down better than chance.

## Track record

Walk-forward out of sample, 2026-07-01 to 2026-12-04, 110 sessions. Each month's model was fit only
on earlier data.

| | Top 20 picks | All news stocks (~400/day) |
|---|---|---|
| mean \|open-to-close\| | **2.80%** | 1.95% |
| mean abnormal move (÷ σ20) | **1.23** | 0.74 |

- Mean daily Spearman IC between the score and the abnormal move: **0.161 (t = 17.4)**.
- The top 20 beat the universe average on **91.8%** of days.
- Adding the news-text embedding to the price-only model raised the top 20's abnormal move from 0.99
  to 1.23.

## Method

- **Universe:** stocks with news between the prior 16:00 ET close and 09:25 ET, at most two tickers
  per item, price ≥ $5, 20-day average dollar volume ≥ $20M.
- **Features (all known by 09:25):** 1/5/20-day returns, 20-day volatility, liquidity, prior-day
  relative volume, news count, sources and abnormal news flow, SPY's prior-day return, and a 384-d
  `all-MiniLM-L6-v2` embedding of the headlines and summaries.
- **Model:** ridge regression on all labeled history before the forecast day.

## Files

- `forecasts/YYYY-MM-DD.json`: top 20 for the day (symbol, rank, score, prior 20-day volatility,
  news item count)
- `scorecard.csv`: one row per session (universe size, top 20 vs universe moves, IC, hit rate)

The news text itself is licensed from a third party and is **not** redistributed. Only symbols and
scores are published.

## Uses

Choosing which stocks to watch for intraday strategies, volatility and options research, and
benchmarking attention or news models. This is not investment advice, and a larger expected move
also means larger risk.

Built by [Quant.ai](https://github.com/ypeng12/Quant.ai), `research/news_alpha_20261206/daily_inplay.py`.
