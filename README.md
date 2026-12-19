---
title: Quant.ai - Stock Research and Trading
emoji: 📈
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: true
license: mit
short_description: News, order flow and execution research for stocks
tags:
  - finance
  - sentiment-analysis
  - trading
  - market-microstructure
  - machine-learning
---

# Quant.ai

**A stock research and trading platform: it reads the news, studies order flow, tests ideas, and trades them on a
simulated account.**

[Live site](https://ypeng12-quant-ai.hf.space) ·
[Wave Alpha Terminal](https://ypeng12-quant-ai.hf.space/charts/saggese_wave_visual_dashboard.html) ·
[Research paper and notebooks](https://github.com/gpsaggese/gpsaggese.github.io/pull/1180) ·
[Docs](docs)

Quant.ai covers the path from raw market data to a simulated order. It is built with Python, React and C++20.

![Strategy page with simulated capital from June to December 2026](assets/strategy.png)

## What is inside

| Part | What it does | Status |
| --- | --- | --- |
| [News strategy](#news-strategy) | Scores company news with a model trained on price moves, then shorts overheated stocks | Paper trading starts December 21, 2026 |
| [Wave Alpha Terminal](#wave-alpha-terminal) | Shows estimated buying and selling pressure inside a trading day, with long and short markers | Live page, for analysis |
| [Order-flow research](#order-flow-research) | Records real quotes and trades, and tests whether they predict the next move | Research |
| [Models and risk tools](#models-and-risk-tools) | Market regimes, portfolio weights, execution schedules and overfitting checks | Research library |
| [C++ engine](#c-engine) | Order book, matching, risk checks, exchange protocols and replay | Tested, runs on its own |
| [Paper trading and replay](#paper-trading-and-replay) | Places simulated orders at Alpaca and replays every strategy trade | Live |

```mermaid
flowchart LR
  N[Company news] --> M[Text model]
  B[Price bars] --> M
  B --> W[Wave Alpha Terminal]
  Q[Quotes and trades] --> O[Order-flow research]
  M --> S[Strategy rules]
  B --> S
  S --> R[Position limits]
  R --> P[Alpaca Paper account]
  P --> T[Account page and log]
  C[C++ engine] --> X[Simulated exchange and replay]
```

## News strategy

When the news keeps praising a stock and its price jumps, the move often goes too far. Every morning the system measures
that excitement, sells the most overheated stocks short, and buys them back five sessions later. The research uses
220,000 articles about 2,613 US stocks.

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

### How it works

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

## Wave Alpha Terminal

![Wave Alpha Terminal for TSLA with five-minute candles, wave markers and order-flow estimates](assets/wave_alpha_terminal.png)

The [LOB order-flow terminal](https://ypeng12-quant-ai.hf.space/charts/saggese_wave_visual_dashboard.html) breaks
one trading day into waves. Pick a stock and a date to see:

| Panel | What it shows |
| --- | --- |
| Candles and wave markers | Five-minute candles with EMA 9, EMA 21, VWAP and markers where the score turns long or short |
| Order flow imbalance and microprice drift | Whether buyers or sellers were pushing the price, and how far it leaned |
| Queue imbalance and sweep velocity | Pressure inside each candle, and bursts of price and volume |
| Composite Alpha | All factors combined into one score from −100 to +100 |

The terminal estimates these values from price and volume bars, not from a recorded order book. Its scores help to read a
day and do not place orders. Measured quotes are studied separately, as described below.

Code: [`lob_microstructure_ml.py`](backend/app/ml/lob_microstructure_ml.py) ·
[`lob_wave_realtime.py`](backend/app/ml/lob_wave_realtime.py) ·
[`classic_dashboard.py`](backend/app/ml/classic_dashboard.py)

## Order-flow research

A collector records the best bid, best ask and trades from the IEX exchange, and checks them for gaps, reconnects and
clock errors. The research code turns these records into order flow imbalance, quote imbalance, microprice and spread.

The first comparison used one day of historical IEX data, September 11, 2026: 1,681,251 quotes and 51,685 trades in SNDK,
TSLA, PLTR and NVDA. Models were fitted on the morning and tested on the afternoon, from 1 second to 5 minutes ahead.
Adding order-flow features to a simple price model reduced the error in 5 of 20 cases and increased it in 15. One day is
too short for a conclusion, so no order-flow model is used for trading.

Code: [`alpaca_l1_capture.py`](backend/app/market_data/alpaca_l1_capture.py) ·
[`real_l1_alpha.py`](backend/app/alpha/real_l1_alpha.py) ·
[`l1_tradeoff.py`](backend/app/research/l1_tradeoff.py) ·
[full results](reports/l1_tradeoff_20260914/REPORT.md)

## Models and risk tools

| Question | Tool |
| --- | --- |
| Is the market rising, sideways or stressed? | [Hidden Markov model with three regimes](backend/app/ml/market_regime_hmm.py) |
| How much of each stock? | [Hierarchical risk parity with covariance shrinkage](backend/app/ml/hierarchical_risk_parity.py) |
| How should a large order be split? | [Almgren-Chriss execution schedule](backend/app/ml/almgren_chriss_execution.py) |
| How bad could losses get? | [Monte Carlo simulation with VaR and CVaR](backend/app/ml/monte_carlo_engine.py) |
| Is a good backtest just luck? | [Purged cross-validation and deflated Sharpe ratio](backend/app/ml/rigorous_evaluator.py) |
| Which model ranks stocks best? | [Ridge, LightGBM and LambdaMART](backend/app/ml/ml_model_zoo.py) |
| Can formulas or agents find signals? | [Symbolic alpha search](backend/app/ml/symbolic_alpha_miner.py) and [reinforcement learning](backend/app/ml/rl_trading_agent.py) |

These tools support experiments, and the news strategy does not depend on them. Notes on the papers behind them are in
[`docs/papers`](docs/papers).

## C++ engine

[`cpp_engine`](cpp_engine) is a small exchange and trading engine in C++20:

- Limit order book and matching engine with price-time priority
- Lock-free queues and memory pools
- Nasdaq ITCH 5.0 (four message types) and OUCH message formats, with an exchange simulator
- TCP order gateway, UDP market data with gap recovery, and pre-trade risk checks
- Deterministic replay, and Python bindings for the order book, matching and trading engines

In a benchmark of 100,000 alternating buy and sell orders, the matching engine handled 1.4 to 2.8 million orders per
second, with a 99th percentile of 0.4 to 1.1 microseconds per order. That is the range over several runs on one thread of
a laptop (Intel i7-9750H), without network time. All 22 engine tests pass. The Paper account does not use this engine,
because its orders go through Alpaca.

## Paper trading and replay

The app connects to an Alpaca Paper account, where the money is simulated. It has placed about 9,800 orders so far, with
earlier strategies. It limits position sizes and records its decisions and the broker's fills. Trade Replay plays the news
strategy's historical trades day by day.

![Trade Replay with a calendar of trades, daily candles and the news of the selected day](assets/trade_replay.png)

## Pages

| Page | What it shows |
| --- | --- |
| [Strategy](https://ypeng12-quant-ai.hf.space/?tab=strategy) | Results, every trade on a price chart, and the Paper account right now |
| [News Now](https://ypeng12-quant-ai.hf.space/?tab=news) | Company news scored as it arrives, and the stocks closest to the next trade |
| [Trade Replay](https://ypeng12-quant-ai.hf.space/?tab=replay) | Any trade played day by day, with its news and the state of each rule |
| [Account & Trading](https://ypeng12-quant-ai.hf.space/?tab=broker) | Balance, positions and orders of the Paper account |
| [Financial Sentiment](https://ypeng12-quant-ai.hf.space/?tab=financial_sentiment) | The news research: data, labels, models, what worked and what did not |
| [Wave Alpha Terminal](https://ypeng12-quant-ai.hf.space/charts/saggese_wave_visual_dashboard.html) | Order-flow view of a trading day. In the app: **More → L1 Data Status** |

The **More** menu also has the backtest dashboard, walk-forward validation and experiment comparison.

![News Now with the stocks closest to the next trade](assets/news_now.png)

## Code map

| Folder | Contents |
| --- | --- |
| [`backend/app/broker`](backend/app/broker) | Paper trading, position sizes, decision log, and the live news strategy (`s610_*.py`) |
| [`backend/app/research`](backend/app/research) | News events, strategy rules, order-flow tests and policy research |
| [`backend/app/ml`](backend/app/ml) | Wave Alpha Terminal, models and risk tools |
| [`backend/app/market_data`](backend/app/market_data) | Price history and quote capture |
| [`cpp_engine`](cpp_engine) | C++ engine, tests and benchmark |
| [`frontend`](frontend) | React web app |
| [`research`](research) | News strategy search, [robustness tests](research/s610_search_20261218/robustness.py) and [simulation](research/s610_search_20261218/replay_shadow.py) |
| [`reports`](reports) | Saved results of past experiments |

The simulation of the news strategy imports the same decision functions that the Paper account uses, so both follow the
same rules.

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

Run the strategy and order-flow tests:

```bash
PYTHONPATH=backend:. .venv/bin/python -m pytest backend/tests/test_s610_*.py backend/tests/test_real_l1_alpha.py backend/tests/test_l1_tradeoff.py
```

Build the C++ engine, then run its tests and benchmark. This needs CMake and a C++20 compiler:

```bash
cmake -S cpp_engine -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
(cd build && ctest)
./build/benchmark_engine
```

News articles and most market data are licensed, so the repository contains the code and results but not the raw data.
The [course package](https://github.com/gpsaggese/gpsaggese.github.io/pull/1180) includes derived data that recomputes the
main numbers of the news research.

## Disclaimer

This project is for research and education. It trades a simulated account. Short selling can lose more than the amount
invested, and past or simulated results do not predict future returns.
