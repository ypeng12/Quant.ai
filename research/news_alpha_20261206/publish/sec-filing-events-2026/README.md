---
license: cc0-1.0
language:
- en
tags:
- finance
- sec
- edgar
- event-study
- point-in-time
pretty_name: SEC Filing Events 2026 with Market Reactions
size_categories:
- 10K<n<100K
---

# SEC Filing Events 2026 — point-in-time, with market reactions

36,692 SEC filings (8-K, 8-K/A, 10-Q, 10-K, 6-K) filed in 2026 by 2,062 liquid US-listed companies,
each with its **EDGAR acceptance timestamp to the second** and the stock's market reaction.

Free news datasets often have unreliable clocks. For example, one popular dataset's timestamps are
mostly date-only for 2017–2019 and several hours off elsewhere, so backtests built on them can
silently use information before it was public. Here, every timestamp comes from EDGAR itself, and
reaction windows start at the first price that could have reacted.

## Universe

Companies whose 2026 average daily dollar volume is at least $20M and median price is at least $5.
Coverage: 2025-12-31 to 2026-12-04.

## Columns

| column | meaning |
|---|---|
| `ticker`, `cik`, `company` | issuer |
| `form` | 8-K, 8-K/A, 10-Q, 10-K, 10-K/A, 10-Q/A, 6-K |
| `items` | raw 8-K item codes, e.g. `2.02,9.01` |
| `event_types` | readable labels, e.g. `earnings_results`, `officer_director_change`, `delisting_notice` |
| `accepted_at_utc`, `accepted_at_et` | EDGAR acceptance time |
| `timing` | `pre_market` (before 09:30 ET on a session), `intraday`, `after_close` (or non-session day) |
| `reaction_session` | first session whose open comes after acceptance; for intraday filings, the next session |
| `base_close` | close before the reaction session |
| `gap_ret`, `day_ret`, `ret_1d`, `ret_5d` | reaction-session open, reaction-session close, +1 session and +5 sessions vs `base_close` |
| `abn_*` | the same, minus SPY over the same window |
| `url` | the filing's primary document on sec.gov |

Prices are split- and dividend-adjusted daily bars (SIP). Intraday filings are measured from that
day's close, so their intraday reaction is excluded, which keeps the window conservative.

## What the reactions look like (2026)

| event type | n | mean \|abnormal day move\| | median | mean abnormal 5-day drift |
|---|---|---|---|---|
| earnings_results | 7,489 | 6.73% | 4.49% | +0.51% |
| control_change | 29 | 6.67% | 3.33% | −0.62% |
| restructuring_costs | 111 | 5.50% | 3.29% | −0.37% |
| delisting_notice | 45 | 5.09% | 2.75% | −3.53% |
| unregistered_equity_sale | 482 | 5.07% | 3.16% | 0.00% |
| quarterly_report | 5,390 | 4.73% | 2.66% | −0.24% |
| acquisition_completed | 298 | 4.32% | 2.30% | +2.55% |
| material_agreement | 2,482 | 3.82% | 1.96% | +0.24% |

These are descriptive averages over overlapping events, not trading signals. Small groups such as
`delisting_notice` (n=45) are noisy.

## Files

- `sec_filing_events_2026.parquet` / `.csv`: the events
- `event_type_reactions.csv`: the table above for all event types with at least 20 events

## Source and license

Filing metadata come from the SEC EDGAR submissions API (U.S. government work, public domain), and
this compilation is released under CC0. Prices are used to compute returns; raw price data are not
redistributed. This is not investment advice.

Built by [Quant.ai](https://github.com/ypeng12/Quant.ai), `research/news_alpha_20261206/edgar.py`.
