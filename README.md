---
title: Quant.ai - Trading the Overreaction to News
emoji: 📉
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: true
license: mit
short_description: A news sentiment model that learns from prices
tags:
  - finance
  - sentiment-analysis
  - trading
  - machine-learning
---

# Quant.ai

**A sentiment model that learns from stock prices, and a trading strategy built on it.**

[Live site](https://ypeng12-quant-ai.hf.space) ·
[Paper, blog and notebooks](https://github.com/gpsaggese/gpsaggese.github.io/pull/1180) ·
[Research code](research/s610_search_20261218)

When the news keeps praising a stock and its price jumps, the move often goes too far. Quant.ai measures that excitement
every morning, sells the most overheated stocks short, and buys them back five sessions later.

![Strategy page with simulated capital from June to December 2026](assets/strategy.png)

## Results

Historical simulation from June 1 to December 17, 2026, starting with $100,000. Each trade costs 0.10%.

| Version | Return | Largest drop | Trades | Profitable |
| --- | ---: | ---: | ---: | ---: |
| Price rules only | +67% | −20.9% | 127 | 59% |
| + news that morning | +123% | −11.0% | 95 | 71% |
| **+ accumulated sentiment (the strategy)** | **+206%** | **−8.3%** | **78** | **86%** |
| SPY, bought and held | −4.6% | | | |

How well does it hold up?

- **Stricter test:** Repeating the whole rule search each month on past data only, then trading the next month, gained
  21.7% from September to December. All four months were positive. The rule above was designed on July to November data,
  so this is the safer estimate.
- **Random stocks:** We replaced the chosen stocks with random ones that had jumped just as much on the same mornings.
  Only 6 of 1,000 such runs reached +206%; the middle one gained 128%.
- **Why only short:** The mirror image, buying stocks that fell 10% with low sentiment, gained 8% with a largest drop of
  24%, and 45% of its trades were profitable.
- **Market direction:** Signals averaged 8.3% when SPY fell during the trade and 3.5% when it rose. The news archive
  starts in April 2026, so the full rule is untested in a long bull market. The price conditions alone, tested back to
  2017, lost money in strong years such as 2019 and 2023.
- **Costs:** With a cost of 1% per trade, the simulation still gains 168%.

These are simulations. They assume that every stock can be borrowed, and the main result leaves out borrow fees. The
Paper account starts trading the strategy on December 21, 2026, which is the first test on new data.

## How it works

```mermaid
flowchart LR
  A[Overnight news<br/>16:00 to 09:25 ET] --> B[MiniLM<br/>text to 384 numbers]
  B --> C[Ridge regression<br/>expected opening move vs SPY]
  C --> D[Accumulated sentiment<br/>half-life 10 sessions]
  D --> E{Five rules}
  P[Daily prices<br/>and earnings dates] --> E
  E --> F[Sell short at the open<br/>buy back after 5 sessions]
```

1. **Labels come from prices, not people.** The label of a story is the stock's opening move minus SPY's opening move.
2. **The model only sees the past.** In the simulation it is refit every morning on earlier news.
3. **One morning of news is already in the opening price.** Two weeks of praise is different: the most praised fifth of
   large stocks then trails SPY by 0.66% over five sessions, and the least praised fifth beats it by 0.53%.
4. **A stock is sold short only if all five rules pass:**

| Rule | Condition |
| --- | --- |
| Price jump | Beat SPY by at least 10% in three sessions |
| Sentiment | Accumulated sentiment in the top half of liquid stocks |
| News | Company news since the last close |
| Room below the high | Last close at least 7% below the 60-session high |
| Earnings | No earnings release in the last five sessions |

Stocks must trade at least $300 million a day and cost at least $5. Each trade uses 20% of the capital, and all trades
together use at most 100%.

## See it live

| Page | What it shows |
| --- | --- |
| [Strategy](https://ypeng12-quant-ai.hf.space/?tab=strategy) | Results, every trade on a price chart, and the Paper account right now |
| [News Now](https://ypeng12-quant-ai.hf.space/?tab=news) | Company news scored as it arrives, and the stocks closest to the next trade |
| [Trade Replay](https://ypeng12-quant-ai.hf.space/?tab=replay) | Any trade played day by day, with its news and the state of each rule |
| [Financial Sentiment](https://ypeng12-quant-ai.hf.space/?tab=financial_sentiment) | The research: data, labels, models, what worked and what did not |

![Trade Replay with a calendar of trades, daily candles and the news of the selected day](assets/trade_replay.png)

![News Now with the stocks closest to the next trade](assets/news_now.png)

## Where to find the code

| Step | File |
| --- | --- |
| Build one event per stock and morning | [`build_events.py`](backend/app/research/build_events.py) |
| Rules of the strategy | [`s610_shadow.py`](backend/app/research/s610_shadow.py) |
| Score news and compute signals inside the app | [`s610_live.py`](backend/app/broker/s610_live.py) |
| News Now and the next candidates | [`s610_watch.py`](backend/app/broker/s610_watch.py) |
| Position size, entries and exits | [`s610_strategy.py`](backend/app/broker/s610_strategy.py) |
| Day-by-day simulation, using the live rules | [`replay_shadow.py`](research/s610_search_20261218/replay_shadow.py) |
| Random-stock, cost and market tests | [`robustness.py`](research/s610_search_20261218/robustness.py) |
| The price conditions alone, 2017 to 2026 | [`long_history.py`](research/s610_search_20261218/long_history.py) |
| The same rule in reverse, buying instead of selling | [`long_side.py`](research/s610_search_20261218/long_side.py) |
| Website | [`frontend/src/components`](frontend/src/components) |

The simulation imports the same decision functions that the Paper account uses, so both follow the same rules.

## Run it

You need Python 3.11 and Node 20.

```bash
git clone https://github.com/ypeng12/Quant.ai.git
cd Quant.ai
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
(cd frontend && npm ci && npm run build)
PYTHONPATH=backend:. .venv/bin/python -m uvicorn backend.main_api:app --port 8000
```

Open `http://127.0.0.1:8000`. The research pages work without an account. News Now and the Paper account need an
[Alpaca](https://alpaca.markets) key. [Paper account operations](docs/PAPER_OPERATIONS.md) lists the settings.

Run the strategy tests:

```bash
PYTHONPATH=backend:. .venv/bin/python -m pytest backend/tests/test_s610_shadow.py backend/tests/test_s610_strategy.py backend/tests/test_s610_watch.py
```

The news articles and prices are licensed, so the repository contains the code and the results but not the raw data. The
[course package](https://github.com/gpsaggese/gpsaggese.github.io/pull/1180) includes derived data that recomputes the main
numbers of the paper.

## Other research in this repository

Earlier work on order-book data, execution and a C++ engine is in [`cpp_engine`](cpp_engine), [`docs`](docs) and
[`reports`](reports). The current strategy does not use it.

## Disclaimer

This project is for research and education. It trades a simulated account. Short selling can lose more than the amount
invested, and past or simulated results do not predict future returns.
